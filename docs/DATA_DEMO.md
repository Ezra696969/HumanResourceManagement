# Data Demo HRM — PT Panata Jaya Mandiri

Dokumen ini menjelaskan cara mengisi data contoh ke HRM dan isi datanya. Data dimasukkan
lewat skrip [`scripts/isi_data_demo.py`](../scripts/isi_data_demo.py).

## Kenapa lewat skrip, bukan langsung ke database

Skrip memanggil **API HRM yang sama dengan yang dipakai halaman web** (login → `POST /api/v1/...`).
Jadi semua aturan bisnis tetap jalan: kode karyawan divalidasi, kuota cuti berkurang saat cuti
disetujui, bonus dan payroll dihitung oleh mesin HRM sendiri. Tidak ada angka yang ditulis
manual ke tabel.

Data yang berasal dari sistem mitra **tidak dipalsukan**:

| Data | Asal | Muncul kapan |
| :--- | :--- | :--- |
| Komisi & jumlah deal sales | CRM (Kel. 7) | Setelah server CRM online dan tombol sinkron ditekan |
| Lembur operasional | SCM (Kel. 8) | Setelah tombol **Tarik Lembur SCM** ditekan |
| Persetujuan anggaran & status bayar gaji | Keuangan (Kel. 2) | Setelah diajukan dari halaman Rekrutmen / Bonus / Payroll |

## Cara menjalankan

1. Pastikan database **masih kosong** (belum ada karyawan). Skrip menolak jalan kalau sudah ada
   karyawan, jadi data lama tidak akan tertimpa.

   Untuk mulai dari kosong, cadangkan dulu database lama lalu hapus:

   ```bash
   mv data/hrm_kel12.db data/hrm_kel12.backup.db
   ```

2. Jalankan server HRM (contoh port 5000):

   ```bash
   .venv/bin/python -m uvicorn hrm_app.main:app --port 5000
   ```

3. Di terminal lain, jalankan skrip:

   ```bash
   .venv/bin/python scripts/isi_data_demo.py
   ```

   Opsi:
   - `--base http://127.0.0.1:5000` bila HRM jalan di alamat lain (mis. URL ngrok).
   - Login memakai `HRM_UI_USERNAME` / `HRM_UI_PASSWORD` dari environment, default `admin` / `hrm12345`.

4. Output yang benar kira-kira seperti ini:

   ```text
   Karyawan: 12
   Pengajuan cuti: 6
   Catatan kehadiran 2026-11: 252
   Permintaan SDM: 3, pelamar: 6
   Batch bonus 2026-11: 12 karyawan
   Payroll 2026-11: dibuat
   Selesai.
   ```

Data HRM tersimpan di `data/hrm_kel12.db`, data simulator di `data/simulator_*.json`, jadi keduanya tetap ada setelah
server dinyalakan ulang. Untuk mengembalikan simulator ke data awal, matikan simulator, hapus `data/simulator_*.json`,
lalu nyalakan lagi.

Urutan pengisian di skrip: karyawan → cuti → absensi November → permintaan SDM & pelamar →
hitung bonus + isi nilai KPI → hitung payroll.

## Isi data

Periode utama: **November 2026** (21 hari kerja, Senin–Jumat).

### 1. Karyawan (12 orang)

EMP-001 s/d EMP-008 mengikuti nama di Grand Design & Laporan Akhir kelompok. EMP-009 s/d EMP-012
ditambahkan supaya jalur Direct Labor dan Shift 1–3 terlihat.

| Kode | Nama | Dept | Jabatan | Status | Role integrasi | Gaji pokok | Tunjangan | Tarif lembur/jam |
| :--- | :--- | :--- | :--- | :--- | :--- | ---: | ---: | ---: |
| EMP-001 | Hendra Gunawan | HRD | HR & Industrial Relations Manager | Tetap | INTERNAL | 11.500.000 | 2.000.000 | 70.000 |
| EMP-002 | Budi Santoso | PRD | Supervisor Lini Produksi Otomotif | Tetap | SCM_OPS | 9.500.000 | 1.800.000 | 65.000 |
| EMP-003 | Slamet Riyadi | PRD | Operator Mesin Stamping & CNC Senior | Tetap | SCM_OPS | 6.800.000 | 1.200.000 | 50.000 |
| EMP-004 | Agus Setiawan | SCM | Kepala Gudang Bahan Baku & Receiving | Tetap | SCM_OPS | 8.200.000 | 1.500.000 | 55.000 |
| EMP-005 | Rina Marlina | SLS | OEM Key Account Sales Lead | Tetap | CRM_SALES | 8.800.000 | 1.500.000 | 55.000 |
| EMP-006 | Doni Saputra | SLS | OEM & Distributor Account Executive | Kontrak | CRM_SALES | 7.200.000 | 1.200.000 | 48.000 |
| EMP-007 | Taufik Hidayat | PRD | Quality Control (IATF/ISO) Inspector | Tetap | INTERNAL | 7.500.000 | 1.300.000 | 52.000 |
| EMP-008 | Maya Sari | FIN | Payroll & Cost Center Accounting Staff | Tetap | FINANCE | 8.000.000 | 1.200.000 | 50.000 |
| EMP-009 | Joko Susilo | PRD | Operator Mesin Press Stamping | Tetap | SCM_OPS | 5.600.000 | 900.000 | 45.000 |
| EMP-010 | Dedi Kurniawan | PRD | Operator CNC Machining | Kontrak | SCM_OPS | 5.400.000 | 850.000 | 45.000 |
| EMP-011 | Wahyuni Lestari | PRD | Operator Assembling Komponen | Tetap | SCM_OPS | 5.200.000 | 850.000 | 42.000 |
| EMP-012 | Rudi Hartono | SCM | Operator Forklift & Helper Gudang | Kontrak | SCM_OPS | 5.000.000 | 800.000 | 40.000 |

Kategori tenaga kerja (`labor_category`) diisi otomatis oleh HRM dari jabatan & role:
operator/helper → **Direct Labor**, CRM_SALES → **Commercial Sales**, sisanya **Indirect Labor**.

### 2. Absensi November 2026 (252 baris = 12 orang × 21 hari)

Default setiap hari kerja: **HADIR**, 8 jam, Shift 1. Pengecualiannya:

**Rotasi shift per pekan** (pekan 1–5):

| Karyawan | Pekan 1 | Pekan 2 | Pekan 3 | Pekan 4 | Pekan 5 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| EMP-003 | Shift 1 | Shift 2 | Shift 3 | Shift 1 | Shift 2 |
| EMP-009 | Shift 2 | Shift 3 | Shift 1 | Shift 2 | Shift 3 |
| EMP-010 | Shift 3 | Shift 1 | Shift 2 | Shift 3 | Shift 1 |
| EMP-011 | Shift 1 | Shift 1 | Shift 2 | Shift 2 | Shift 1 |
| EMP-012 | Shift 1 | Shift 2 | Shift 1 | Shift 2 | Shift 1 |

**Hari khusus:**

| Karyawan | Tanggal | Status | Keterangan |
| :--- | :--- | :--- | :--- |
| EMP-002 | 3 & 17 Nov | Terlambat | 20 menit (macet jalur Waru), 15 menit |
| EMP-003 | 24 Nov | **Alpha** | Tidak masuk tanpa keterangan |
| EMP-005 | 10 Nov | Izin | Kunjungan customer OEM di Cikarang |
| EMP-006 | 9 & 25 Nov | Terlambat | 30 menit, 10 menit |
| EMP-007 | 12–13 Nov | Cuti | Cuti tahunan disetujui |
| EMP-009 | 5–6 Nov | Sakit | Demam, surat dokter |
| EMP-010 | 19 Nov | Terlambat | 25 menit, pergantian shift |
| EMP-010 | 27 Nov | **Alpha** | Tidak masuk tanpa keterangan |
| EMP-012 | 16 Nov | Izin | Mengurus SIO forklift ke Disnaker |

**Lembur internal (dicatat HR):**

| Karyawan | Tanggal (jam) | Total |
| :--- | :--- | ---: |
| EMP-002 | 20 (2), 27 (2) | 4 jam |
| EMP-003 | 4 (2), 11 (3), 18 (2), 25 (3) | 10 jam |
| EMP-004 | 13 (2), 30 (3) | 5 jam |
| EMP-009 | 10 (2), 12 (2), 19 (3), 26 (2), 30 (2) | 11 jam |
| EMP-010 | 4 (2), 11 (2) | 4 jam |
| EMP-011 | 18 (1), 25 (2) | 3 jam |
| EMP-012 | 13 (3), 20 (2), 30 (3) | 8 jam |

Hari dengan status Izin/Sakit/Cuti/Alpha otomatis 0 jam kerja dan 0 jam lembur.

### 3. Pengajuan cuti (6)

| Karyawan | Jenis | Tanggal | Hari | Alasan | Status |
| :--- | :--- | :--- | ---: | :--- | :--- |
| EMP-007 | Tahunan | 12–13 Nov 2026 | 2 | Pernikahan saudara di Malang | Disetujui |
| EMP-009 | Sakit | 5–6 Nov 2026 | 2 | Demam tinggi, surat dokter | Disetujui |
| EMP-011 | Tahunan | 26 Nov 2026 | 1 | Keperluan keluarga | Ditolak |
| EMP-005 | Tahunan | 17–18 Des 2026 | 2 | Liburan keluarga akhir tahun | Menunggu |
| EMP-006 | Khusus | 21 Des 2026 | 1 | Wisuda adik di Surabaya | Menunggu |
| EMP-008 | Tahunan | 28–30 Des 2026 | 3 | Pulang kampung akhir tahun | Menunggu |

Keputusan diisi atas nama Hendra Gunawan (HR Manager). Kuota cuti tahunan EMP-007 berkurang 2 hari.

### 4. Permintaan SDM / Manpower Request (3, periode 2026-11)

| No | Pengaju | Dept | Posisi | Jumlah | Estimasi gaji | Alasan |
| :--- | :--- | :--- | :--- | ---: | ---: | :--- |
| 1 | SCM | SCM | Operator Gudang & Receiving Material Otomotif | 2 | 6.500.000 | Lonjakan batch komponen OEM & Goods Receipt |
| 2 | INTERNAL | PRD | Operator Mesin Stamping Shift 3 | 2 | 5.500.000 | Tambah kapasitas shift malam order bracket Q1 2027 |
| 3 | CRM | SLS | OEM Account Executive Jawa Timur | 1 | 7.500.000 | Pengembangan akun distributor & OEM baru Jatim |

Status anggaran awalnya `BELUM_CEK`; tekan **Reservasi Budget** di halaman Rekrutmen untuk mengajukan ke Keuangan.

### 5. Pelamar (6)

| Lowongan | Nama | Keahlian | Tahap |
| :--- | :--- | :--- | :--- |
| 1 | Wahyu Prasetyo | Manajemen gudang, forklift SIO, Goods Receipt & stock opname | Interview |
| 1 | Fitri Handayani | Administrasi gudang, WMS, Goods Receipt | Offered |
| 2 | Andi Pratama | Operator press stamping 2 tahun, K3 dasar | Screening |
| 2 | Lukman Hakim | SMK Teknik Pemesinan, CNC dasar | Applied |
| 2 | Bayu Aji Nugroho | Operator gerinda, belum pengalaman stamping | Rejected |
| 3 | Sinta Dewi Anggraini | B2B sales otomotif 3 tahun, negosiasi kontrak OEM | Interview |

Belum ada pelamar yang di-HIRED supaya alur onboarding bisa didemokan langsung.

### 6. Nilai KPI November 2026

| Kode | Skor | Grade | Kode | Skor | Grade |
| :--- | ---: | :---: | :--- | ---: | :---: |
| EMP-001 | 88 | B | EMP-007 | 90 | A |
| EMP-002 | 91 | A | EMP-008 | 82 | B |
| EMP-003 | 84 | B | EMP-009 | 87 | B |
| EMP-004 | 86 | B | EMP-010 | 68 | D |
| EMP-005 | 93 | A | EMP-011 | 81 | B |
| EMP-006 | 78 | C | EMP-012 | 75 | C |

Grade: A ≥ 90 (20% gaji pokok), B ≥ 80 (10%), C ≥ 70 (5%), D < 70 (0%).
EMP-010 diberi catatan tindak lanjut: *"Coaching mingguan dengan supervisor produksi + pelatihan ulang SOP CNC"*
(dipakai bila versi HRM sudah mewajibkan tindak lanjut untuk KPI di bawah 70; versi lama mengabaikan field ini).

### 7. Bonus & Payroll

Skrip hanya menekan **Hitung** untuk bonus dan payroll November 2026 tanpa sinkron mitra
(`sync_external: false`). Hasilnya:

- Bonus berstatus **Draft** dan belum diajukan ke Keuangan.
- Payroll berstatus **Sudah dihitung (FINAL)** dan belum dikirim ke Keuangan.

Langkah lanjutan (sinkron CRM/SCM, ajukan bonus, kirim payroll) dilakukan dari halaman web saat demo.

## Mengubah data

Semua data ada di bagian atas `scripts/isi_data_demo.py` dalam bentuk daftar Python
(`EMPLOYEES`, `SHIFT_ROTATION`, `SPECIAL_DAYS`, `OVERTIME`, `LEAVES`, `MANPOWER`, `APPLICANTS`,
`KPI_SCORES`, `KPI_FOLLOWUP`). Ubah daftarnya, kosongkan database, lalu jalankan skrip lagi.
