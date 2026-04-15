# AMR System Integration — Hasil Pengerjaan
# Nama kandidat : Basuki Rahmat Firmansyah 

## Cara Menjalankan

```bash
# 1. Jalankan backend terlebih dahulu
python app.py

# 2. Jalankan client (mode batch default)
python client.py

# 3. Atau jalankan per operasi
python client.py inbound WS-01
python client.py outbound S-01 WS-03
python client.py batch
```

---

## Per Task

### Task 1 — Warehouse Discovery

**Requirement:** Query backend untuk mendapatkan semua lokasi storage dan workstation, tampilkan secara terstruktur.

**Implementasi:** Fungsi `ambil_info_warehouse()` memanggil `GET /api/warehouse/info`, hasilnya ditampilkan oleh `tampilkan_info_warehouse()` saat startup.

**Output saat dijalankan:**
```
------------------------------------------------
Warehouse  50m x 30m  |  toleransi 1.0m
------------------------------------------------
  Storage:
  ID       Posisi           Muatan     Status
  S-01     (  5.0,   5.0)   3/10       [tersedia]
  S-02     (  5.0,  10.0)   7/10       [tersedia]
  S-03     (  5.0,  15.0)   8/8        [PENUH]
  S-04     (  5.0,  20.0)   0/12       [tersedia]
  S-05     ( 10.0,   5.0)   5/10       [tersedia]
  S-06     ( 10.0,  10.0)   9/10       [tersedia]

  Workstation:
  ID       Posisi           Nama
  WS-01    ( 40.0,   5.0)   Assembly Line A
  WS-02    ( 40.0,  12.0)   Assembly Line B
  WS-03    ( 40.0,  19.0)   Quality Control
  WS-04    ( 45.0,   5.0)   Packaging Station
  WS-05    ( 45.0,  15.0)   Receiving Dock

  Restricted zones:
  Pillar Block A    x:20-25  y:10-20
  Electrical Panel  x:30-32  y:0-8
------------------------------------------------
```

---

### Task 2 — Callback Receiver

**Requirement:** Buat HTTP server yang menerima POST dari backend, parse payload (task_id, status, robot state, detail), log setiap update, dan daftarkan ke backend.

**Implementasi:**
- Flask app `app_callback` berjalan di port `3000` pada route `/amr/callback`
- Dijalankan di background thread agar tidak memblokir program utama
- Didaftarkan ke backend via `POST /api/callback/register` sebelum operasi apapun dimulai
- Setiap callback di-log dan disimpan ke `_hasil_tugas`, lalu `_event_tugas` disetel jika status `completed`

**Output contoh per callback:**
```
04:05:48 [INFO] [CALLBACK] task=9b5875e5 | status=moving_to_source  | robot=moving   | Robot is moving to WS-01 at (40.0, 5.0).
04:05:51 [INFO] [CALLBACK] task=9b5875e5 | status=arrived_at_source | robot=idle     | Robot arrived at WS-01.
04:05:53 [INFO] [CALLBACK] task=9b5875e5 | status=lifting            | robot=lifting  | Robot is lifting item ITEM-0001 at WS-01.
04:05:57 [INFO] [CALLBACK] task=9b5875e5 | status=item_lifted        | robot=carrying | Item ITEM-0001 lifted successfully.
04:05:59 [INFO] [CALLBACK] task=9b5875e5 | status=moving_to_destination | robot=moving | Robot is moving to S-01 at (5.0, 5.0).
04:06:03 [INFO] [CALLBACK] task=9b5875e5 | status=arrived_at_destination | robot=moving | Robot arrived at S-01.
04:06:05 [INFO] [CALLBACK] task=9b5875e5 | status=lowering           | robot=lowering | Robot is lowering item ITEM-0001 at S-01.
04:06:08 [INFO] [CALLBACK] task=9b5875e5 | status=item_placed        | robot=lowering | Item ITEM-0001 placed at S-01.
04:06:11 [INFO] [CALLBACK] task=9b5875e5 | status=completed          | robot=idle     | Transport complete (inbound). Item ITEM-0001 moved from WS-01 to S-01.
```

Semua 9 fase callback diterima dan di-log dengan benar.

---

### Task 3 — Inbound Operations

**Requirement:** Terima input workstation ID, pilih storage otomatis yang tidak penuh, kirim perintah transport, tunggu callback `completed`, laporkan hasil.

**Implementasi:** Metode `inbound(ws_id)` pada class `AMRClient`.

**Output contoh (`INBOUND WS-01`):**
```
04:05:35 [INFO] >> INBOUND WS-01
04:05:37 [INFO] WS-01 -> S-01 (muatan: 3/10)
04:05:41 [WARNING] Error sementara (percobaan 1/3): Transient sensor error...  ← 503, retry otomatis
04:05:45 [INFO] Task diterima: [9b5875e5] Transport accepted (inbound)...
                ... (9 fase callback diterima) ...
04:06:11 [INFO] [BERHASIL] Transport complete (inbound). Item ITEM-0001 moved from WS-01 to S-01.
```

---

### Task 4 — Outbound Operations

**Requirement:** Terima storage ID dan workstation ID, validasi storage tidak kosong, kirim transport, tunggu `completed`.

**Implementasi:** Metode `outbound(storage_id, ws_id)` pada class `AMRClient`.

**Output contoh (`OUTBOUND S-01 WS-03`):**
```
04:06:43 [INFO] >> OUTBOUND S-01 -> WS-03
04:06:45 [INFO] Mengambil dari S-01 (muatan: 5/10) -> WS-03 (Quality Control)
04:06:49 [INFO] Task diterima: [aa2405dc] Transport accepted (outbound)...
                ... (9 fase callback diterima) ...
04:07:15 [INFO] [BERHASIL] Transport complete (outbound). Item ITEM-0003 moved from S-01 to WS-03.
```

---

### Task 5 — Error Handling

**Requirement:** Tangani storage penuh, storage kosong, error 503 transient, koordinat out-of-bounds, robot busy 409.

**Implementasi:** Tersebar di `_kirim_transport_dengan_retry()`, `_tunggu_robot_idle()`, dan validasi di awal setiap metode.

| Skenario Error | Penanganan | Bukti di Log |
|---|---|---|
| **503 transient error** | Retry otomatis hingga 3x, jeda 2 detik | `Error sementara (percobaan 1/3)` → lanjut percobaan berikutnya |
| **409 robot busy** | Tunggu idle via polling, lalu retry | `Robot sedang sibuk, menunggu...` |
| **Storage penuh** | Loop coba storage lain otomatis | `Storage penuh — mencoba storage lain...` |
| **Storage kosong** | Tolak sebelum kirim, log error | `Storage X kosong — tidak ada item untuk diambil` |
| **Koordinat tidak valid** | Backend menolak, RuntimeError ditangkap | `Transport gagal [400]: ...` |

**Output bukti 503 retry pada run nyata:**
```
04:05:41 [WARNING] Error sementara (percobaan 1/3): Transient sensor error detected during navigation. Please retry.
04:05:45 [INFO]    Task diterima: [9b5875e5] Transport accepted (inbound)...   ← berhasil di percobaan ke-2
```

---

### Task 6 — Batch Operations (Bonus)

**Requirement:** Proses list perintah INBOUND/OUTBOUND secara sequential. Setiap perintah tunggu `completed` sebelum lanjut.

**Implementasi:** Metode `jalankan_batch(daftar_perintah)` memproses list satu per satu menggunakan mekanisme event yang sama.

**Input skenario:**
```
INBOUND  WS-01
INBOUND  WS-02
OUTBOUND S-01 WS-03
INBOUND  WS-04
OUTBOUND S-05 WS-01
```

**Output hasil run lengkap:**
```
04:05:35 [INFO] >> Batch: 5 perintah

[Batch 1/5] INBOUND WS-01   → BERHASIL  (ITEM-0001 ke S-01)
[Batch 2/5] INBOUND WS-02   → BERHASIL  (ITEM-0002 ke S-01)
[Batch 3/5] OUTBOUND S-01 WS-03 → BERHASIL  (ITEM-0003 ke WS-03)
[Batch 4/5] INBOUND WS-04   → BERHASIL  (ITEM-0004 ke S-01)
[Batch 5/5] OUTBOUND S-05 WS-01 → BERHASIL  (ITEM-0005 ke WS-01)

04:08:18 [INFO] >> Batch selesai — 5 berhasil, 0 gagal
```

**Total: 6/6 task selesai — semua requirement terpenuhi.**

---

## Struktur Kode `client.py`

```
client.py
│
├── Konfigurasi & konstanta
├── Setup logging
├── _event_tugas / _hasil_tugas     ← shared state antara callback server dan client
│
├── app_callback (Flask)
│   └── terima_callback()           ← endpoint POST /amr/callback
│
├── jalankan_server_callback()      ← jalankan Flask di background thread
│
└── class AMRClient
    ├── ambil_info_warehouse()      ← GET /api/warehouse/info
    ├── ambil_status_robot()        ← GET /api/robot/status
    ├── daftarkan_callback()        ← POST /api/callback/register
    ├── hapus_callback()            ← POST /api/callback/unregister
    ├── cari_workstation()          ← helper cari WS by ID
    ├── cari_storage()              ← helper cari storage by ID
    ├── cari_storage_tersedia()     ← helper cari storage yang belum penuh
    ├── _kirim_transport()          ← POST /api/robot/transport
    ├── _kirim_transport_dengan_retry() ← retry logic (503/409)
    ├── _tunggu_robot_idle()        ← polling sampai robot idle
    ├── _tunggu_tugas_selesai()     ← tunggu event 'completed'
    ├── inbound()                   ← Task 3
    ├── outbound()                  ← Task 4
    └── jalankan_batch()            ← Task 6 (Bonus)
```
