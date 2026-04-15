import sys
import time
import threading
import logging
import argparse
import requests
from flask import Flask, request as flask_request, jsonify

#koneksi ke backend simulator dan server callback untuk menerima update status robot
URL_BACKEND   = "http://localhost:5000"
HOST_CALLBACK = "localhost"
PORT_CALLBACK = 3000
PATH_CALLBACK = "/amr/callback"
URL_CALLBACK  = f"http://{HOST_CALLBACK}:{PORT_CALLBACK}{PATH_CALLBACK}"

#batas percobaan ulang, jeda antar percobaan, dan batas waktu tunggu robot
MAKS_PERCOBAAN = 3
JEDA_RETRY     = 2.0
BATAS_TUNGGU   = 90.0

#logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)
logging.getLogger("werkzeug").setLevel(logging.ERROR)

#menyimpan event dan hasil per task_id agar thread utama bisa menunggu callback
_event_tugas: dict = {}
_hasil_tugas: dict = {}

app_callback = Flask("amr_callback")


@app_callback.route(PATH_CALLBACK, methods=["POST"])
def terima_callback():
    #backend mengirim POST setiap kali status robot berubah
    payload    = flask_request.get_json(silent=True) or {}
    task_id    = payload.get("task_id", "unknown")
    status     = payload.get("status",  "unknown")
    info_robot = payload.get("robot",   {})
    rincian    = payload.get("detail",  {})

    logger.info(
        f"[CALLBACK] task={task_id} | status={status} "
        f"| robot={info_robot.get('state', '?')} "
        f"| {rincian.get('message', '')}"
    )

    _hasil_tugas[task_id] = payload

    if status == "completed":
        sinyal = _event_tugas.get(task_id)
        if sinyal:
            sinyal.set()

    return jsonify({"ok": True}), 200


def jalankan_server_callback():
    def _mulai():
        app_callback.run(
            host=HOST_CALLBACK,
            port=PORT_CALLBACK,
            use_reloader=False,
            threaded=True,
        )

    utas = threading.Thread(target=_mulai, daemon=True, name="callback-server")
    utas.start()
    time.sleep(0.8)
    logger.info(f"Server callback berjalan di http://{HOST_CALLBACK}:{PORT_CALLBACK}")


class AMRClient:
    def __init__(self, url_backend: str = URL_BACKEND):
        self.base = url_backend.rstrip("/")
        self._info_warehouse = None

    def ambil_info_warehouse(self):
        #mengambil daftar storage, workstation, dan zona terlarang dari backend
        respons = requests.get(f"{self.base}/api/warehouse/info", timeout=5)
        respons.raise_for_status()
        self._info_warehouse = respons.json()
        return self._info_warehouse

    def ambil_status_robot(self):
        respons = requests.get(f"{self.base}/api/robot/status", timeout=5)
        respons.raise_for_status()
        return respons.json()

    def daftarkan_callback(self, url: str):
        respons = requests.post(
            f"{self.base}/api/callback/register",
            json={"url": url},
            timeout=5,
        )
        respons.raise_for_status()
        return respons.json()

    def hapus_callback(self):
        respons = requests.post(f"{self.base}/api/callback/unregister", timeout=5)
        respons.raise_for_status()
        return respons.json()

    def ambil_log_tugas(self):
        respons = requests.get(f"{self.base}/api/robot/task-log", timeout=5)
        respons.raise_for_status()
        return respons.json()

    def reset_simulator(self):
        respons = requests.post(f"{self.base}/api/reset", timeout=5)
        respons.raise_for_status()
        return respons.json()

    def _pastikan_info_warehouse(self):
        if self._info_warehouse is None:
            self.ambil_info_warehouse()

    def cari_workstation(self, ws_id: str):
        self._pastikan_info_warehouse()
        for ws in self._info_warehouse["workstation_locations"]:
            if ws["id"] == ws_id:
                return ws
        return None

    def cari_storage(self, storage_id: str):
        self._pastikan_info_warehouse()
        for s in self._info_warehouse["storage_locations"]:
            if s["id"] == storage_id:
                return s
        return None

    def cari_storage_tersedia(self, dikecualikan: set = None):
        #kembalikan storage pertama yang belum penuh dan belum pernah dicoba
        self._pastikan_info_warehouse()
        dikecualikan = dikecualikan or set()
        for s in self._info_warehouse["storage_locations"]:
            if s["id"] not in dikecualikan and s["current_load"] < s["capacity"]:
                return s
        return None

    def _kirim_transport(self, source: dict, destination: dict):
        respons = requests.post(
            f"{self.base}/api/robot/transport",
            json={"source": source, "destination": destination},
            timeout=5,
        )
        return respons.status_code, respons.json()

    def _kirim_transport_dengan_retry(self, source: dict, destination: dict, maks: int = MAKS_PERCOBAAN):
        #kirim perintah transport, ulangi otomatis jika terjadi error sementara (503) atau robot sibuk (409)
        for percobaan in range(1, maks + 1):
            kode_status, data = self._kirim_transport(source, destination)

            if kode_status == 200 and data.get("success"):
                return data

            pesan = data.get("message", "Error tidak diketahui")

            if kode_status == 503:
                logger.warning(f"Error sementara (percobaan {percobaan}/{maks}): {pesan}")
                if percobaan < maks:
                    time.sleep(JEDA_RETRY)
                    continue
                raise RuntimeError(f"Transport gagal setelah {maks} percobaan: {pesan}")

            if kode_status == 409:
                if "robot is currently" in pesan.lower():
                    logger.info(f"Robot sedang sibuk (percobaan {percobaan}/{maks}): {pesan}")
                    self._tunggu_robot_idle()
                    if percobaan < maks:
                        continue
                raise RuntimeError(pesan)

            raise RuntimeError(f"Transport gagal [{kode_status}]: {pesan}")

        raise RuntimeError(f"Transport gagal setelah {maks} percobaan.")

    def _tunggu_robot_idle(self, batas: float = BATAS_TUNGGU):
        #polling status robot setiap 1 detik sampai statusnya kembali idle
        batas_waktu = time.time() + batas
        while time.time() < batas_waktu:
            try:
                status = self.ambil_status_robot()
                if status["robot"]["state"] == "idle":
                    return
            except requests.RequestException:
                pass
            time.sleep(1.0)
        raise TimeoutError("Waktu tunggu habis — robot tidak kunjung idle.")

    def _tunggu_tugas_selesai(self, task_id: str, batas: float = BATAS_TUNGGU):
        #blokir thread sampai callback 'completed' tiba, fallback ke polling jika tidak ada
        sinyal = threading.Event()
        _event_tugas[task_id] = sinyal

        if _hasil_tugas.get(task_id, {}).get("status") == "completed":
            return _hasil_tugas[task_id]

        selesai = sinyal.wait(timeout=batas)

        if not selesai:
            logger.warning(
                f"Callback 'completed' untuk task {task_id} tidak diterima "
                f"dalam {batas}s. Beralih ke polling..."
            )
            self._tunggu_robot_idle(batas=15.0)

        return _hasil_tugas.get(task_id, {})

    def inbound(self, ws_id: str) -> bool:
        #ambil item dari workstation, simpan ke storage yang tersedia
        logger.info(f">> INBOUND {ws_id}")

        stasiun = self.cari_workstation(ws_id)
        if stasiun is None:
            logger.error(f"Workstation '{ws_id}' tidak ditemukan.")
            return False

        gudang_dicoba: set = set()

        while True:
            self.ambil_info_warehouse()

            gudang = self.cari_storage_tersedia(dikecualikan=gudang_dicoba)
            if gudang is None:
                logger.error(
                    f"Tidak ada storage tersedia "
                    f"(sudah dicoba: {gudang_dicoba or 'belum ada'})."
                )
                return False

            gudang_dicoba.add(gudang["id"])
            source      = {"x": stasiun["x"], "y": stasiun["y"]}
            destination = {"x": gudang["x"],  "y": gudang["y"]}

            logger.info(
                f"{ws_id} -> {gudang['id']} "
            )

            status_robot = self.ambil_status_robot()
            if status_robot["robot"]["state"] != "idle":
                logger.info("Robot sedang sibuk, menunggu...")
                self._tunggu_robot_idle()

            try:
                hasil = self._kirim_transport_dengan_retry(source, destination)
            except RuntimeError as e:
                pesan = str(e)
                if "full" in pesan.lower():
                    logger.warning(f"Storage penuh: {pesan} — mencoba storage lain...")
                    continue
                logger.error(f"Inbound gagal: {pesan}")
                return False

            task_id = hasil["task_id"]
            logger.info(f"Task diterima: [{task_id}] {hasil['message']}")

            try:
                terakhir = self._tunggu_tugas_selesai(task_id)
                rincian  = terakhir.get("detail", {})
                logger.info(f"[BERHASIL] {rincian.get('message', 'Inbound selesai.')}")
                return True
            except TimeoutError as e:
                logger.error(f"Inbound timeout: {e}")
                return False

    def outbound(self, storage_id: str, ws_id: str) -> bool:
        #ambil item dari storage, kirim ke workstation tujuan
        logger.info(f">> OUTBOUND {storage_id} -> {ws_id}")

        self.ambil_info_warehouse()

        gudang = self.cari_storage(storage_id)
        if gudang is None:
            logger.error(f"Storage '{storage_id}' tidak ditemukan.")
            return False

        if gudang["current_load"] <= 0:
            logger.error(
                f"Storage {storage_id} kosong "
                f"(0/{gudang['capacity']}) — tidak ada item untuk diambil."
            )
            return False

        stasiun = self.cari_workstation(ws_id)
        if stasiun is None:
            logger.error(f"Workstation '{ws_id}' tidak ditemukan.")
            return False

        source      = {"x": gudang["x"],  "y": gudang["y"]}
        destination = {"x": stasiun["x"], "y": stasiun["y"]}

        logger.info(
            f"Mengambil dari {storage_id} "
            f"(muatan: {gudang['current_load']}/{gudang['capacity']}) "
            f"-> {ws_id} ({stasiun['name']})"
        )

        status_robot = self.ambil_status_robot()
        if status_robot["robot"]["state"] != "idle":
            logger.info("Robot sedang sibuk, menunggu...")
            self._tunggu_robot_idle()

        try:
            hasil = self._kirim_transport_dengan_retry(source, destination)
        except RuntimeError as e:
            logger.error(f"Outbound gagal: {e}")
            return False

        task_id = hasil["task_id"]
        logger.info(f"Task diterima: [{task_id}] {hasil['message']}")

        try:
            terakhir = self._tunggu_tugas_selesai(task_id)
            rincian  = terakhir.get("detail", {})
            logger.info(f"[BERHASIL] {rincian.get('message', 'Outbound selesai.')}")
            return True
        except TimeoutError as e:
            logger.error(f"Outbound timeout: {e}")
            return False

    def jalankan_batch(self, daftar_perintah: list):
        #proses daftar perintah satu per satu, tunggu selesai sebelum lanjut
        perintah_valid = [
            p for p in daftar_perintah
            if p.strip() and not p.strip().startswith("#")
        ]

        logger.info(f">> Batch: {len(perintah_valid)} perintah")

        berhasil = 0
        gagal    = 0

        for i, perintah in enumerate(perintah_valid, 1):
            bagian  = perintah.strip().split()
            operasi = bagian[0].upper()

            logger.info(f"\n[Batch {i}/{len(perintah_valid)}] {perintah.strip()}")

            if operasi == "INBOUND":
                if len(bagian) < 2:
                    logger.error(f"Format salah: '{perintah.strip()}' — harusnya: INBOUND <WS-ID>")
                    gagal += 1
                    continue
                sukses = self.inbound(bagian[1])

            elif operasi == "OUTBOUND":
                if len(bagian) < 3:
                    logger.error(f"Format salah: '{perintah.strip()}' — harusnya: OUTBOUND <STORAGE-ID> <WS-ID>")
                    gagal += 1
                    continue
                sukses = self.outbound(bagian[1], bagian[2])

            else:
                logger.error(f"Operasi '{operasi}' tidak dikenal. Gunakan: INBOUND atau OUTBOUND.")
                gagal += 1
                continue

            if sukses:
                berhasil += 1
            else:
                gagal += 1
                logger.warning(f"Perintah '{perintah.strip()}' gagal, lanjut ke berikutnya...")

        logger.info(
            f">> Batch selesai — {berhasil} berhasil, {gagal} gagal"
        )


def tampilkan_info_warehouse(data_gudang: dict):
    #dashboard layout warehouse ke konsol saat startup
    ukuran = data_gudang["warehouse"]
    logger.info("-" * 48)
    logger.info(f"Warehouse  {ukuran['width']}m x {ukuran['height']}m  |  toleransi {data_gudang['docking_tolerance']}m")
    logger.info("-" * 48)
    logger.info("\n  Storage:")
    logger.info(f"  {'ID':<8} {'Posisi':<16} {'Muatan':<10} Status")
    for s in data_gudang["storage_locations"]:
        keterangan = "PENUH" if s["current_load"] >= s["capacity"] else "tersedia"
        logger.info(
            f"  {s['id']:<8} "
            f"({s['x']:5.1f}, {s['y']:5.1f})       "
            f"{s['current_load']}/{s['capacity']:<7}  [{keterangan}]"
        )

    logger.info("\n  Workstation:")
    logger.info(f"  {'ID':<8} {'Posisi':<16} Nama")
    for ws in data_gudang["workstation_locations"]:
        logger.info(
            f"  {ws['id']:<8} "
            f"({ws['x']:5.1f}, {ws['y']:5.1f})       "
            f"{ws['name']}"
        )

    logger.info("\n  Restricted zones:")
    for z in data_gudang["restricted_zones"]:
        logger.info(f"  {z['label']}  x:{z['x_min']}-{z['x_max']}  y:{z['y_min']}-{z['y_max']}")
    logger.info("-" * 48)


def persiapan(client: AMRClient):
    jalankan_server_callback()
    hasil_daftar = client.daftarkan_callback(URL_CALLBACK)
    logger.info(f"Callback: {hasil_daftar['callback_url']}")
    tampilkan_info_warehouse(client.ambil_info_warehouse())


def main():
    argparser    = argparse.ArgumentParser(description="Client aplikasi AMR warehouse")
    sub_perintah = argparser.add_subparsers(dest="command")

    sub_inbound = sub_perintah.add_parser("inbound", help="Ambil item dari workstation ke storage")
    sub_inbound.add_argument("ws_id", help="contoh: WS-01")

    sub_outbound = sub_perintah.add_parser("outbound", help="Kirim item dari storage ke workstation")
    sub_outbound.add_argument("storage_id", help="contoh: S-01")
    sub_outbound.add_argument("ws_id", help="contoh: WS-03")

    sub_perintah.add_parser("batch", help="Jalankan antrian perintah secara berurutan")

    args   = argparser.parse_args()
    client = AMRClient()
    persiapan(client)

    try:
        if args.command == "inbound":
            sukses = client.inbound(args.ws_id)
            sys.exit(0 if sukses else 1)

        elif args.command == "outbound":
            sukses = client.outbound(args.storage_id, args.ws_id)
            sys.exit(0 if sukses else 1)

        else:
            # skenario pengujian
            skenario = [
                "INBOUND WS-01",
                "INBOUND WS-02",
                "OUTBOUND S-01 WS-03",
                "INBOUND WS-04",
                "OUTBOUND S-05 WS-01",
            ]
            client.jalankan_batch(skenario)

    finally:
        try:
            client.hapus_callback()
            logger.info("Callback dihapus. Program selesai.")
        except Exception:
            pass


if __name__ == "__main__":
    main()
