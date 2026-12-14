# Sistem HRM Terintegrasi — PT Panata Jaya Mandiri (Kelompok 12)

Aplikasi **Human Resource Management (HRM — Kelompok 12)** untuk perusahaan manufaktur komponen otomotif & OEM **PT Panata Jaya Mandiri**, dengan antarmuka **Pangong Admin UI** (*Light/Dark Mode Toggle Switch*), inisialisasi awal yang bersih **tanpa data sintetis** (hanya akun operator dan struktur dasar 5 departemen), serta integrasi REST API kanonik 4 divisi bersama **Kelompok 2 (Keuangan)**, **Kelompok 7 (CRM)**, dan **Kelompok 8 (SCM)** melalui `ngrok` atau *hosting* HTTPS.

- **GitHub Organisasi (Grup Manufaktur):** https://github.com/Integrasi-Aplikasi-Korporasi-Manufaktur/HRM-Manufaktur
- **GitHub Personal Mirror:** https://github.com/Ezra696969/HumanResourceManagement

---

## Konfigurasi Environment (`.env`)

URL mitra dan kredensial OAuth tidak ditanam di kode sumber (*hardcoded*), melainkan dibaca dari variabel *environment* atau berkas `.env` lokal saat server dijalankan:

1. Salin berkas templat `.env.example` menjadi `.env` (`.env` otomatis diabaikan oleh `.gitignore` dan tidak ikut ter-*commit*).
2. Isi variabel berikut pada `.env` sesuai konfigurasi divisi Anda:
   - `KEUANGAN_BASE_URL`, `KEUANGAN_CLIENT_ID`, `KEUANGAN_CLIENT_SECRET`, `KEUANGAN_API_KEY`
   - `CRM_BASE_URL`, `CRM_CLIENT_ID`, `CRM_CLIENT_SECRET`, `CRM_API_KEY`
   - `SCM_BASE_URL`, `SCM_CLIENT_ID`, `SCM_CLIENT_SECRET`, `SCM_API_KEY`
   - `HRM_INBOUND_KEUANGAN_SECRET`, `HRM_INBOUND_CRM_SECRET`, `HRM_INBOUND_SCM_SECRET` (kredensial saat divisi mitra memanggil `POST /oauth/token` di HRM)

---

## Cara Menjalankan Lokal

1. Pastikan Python 3.10+ terpasang, lalu instal dependensi:
   ```bash
   pip install -r requirements.txt
   ```
2. Salin `.env.example` menjadi `.env` dan sesuaikan URL `ngrok` serta *secret* masing-masing mitra.
3. Jalankan server aplikasi HRM:
   ```bash
   python -m uvicorn hrm_app.main:app --host 0.0.0.0 --port 5000
   ```
4. Buka di browser:
   - **Dashboard UI HRM:** http://127.0.0.1:5000
   - **Swagger / OpenAPI Docs:** http://127.0.0.1:5000/docs
5. Untuk menghubungkan API dengan laptop divisi lain, ekspos port `5000` dengan `ngrok`:
   ```bash
   ngrok http 5000
   ```

---

## Login Operator

Seluruh halaman UI dan API internal (`/api/v1/*`, termasuk Integration Hub) memerlukan sesi operator. Tanpa sesi, halaman diarahkan ke `/login` dan API menjawab `401 UNAUTHORIZED`. Endpoint mitra (`/api/v1/external/*`, `/oauth/token`) dan `/health` tetap terbuka karena mitra memakai *Bearer token*.

Akun awal dibuat saat *seed* dari *environment*:

| Variabel | Default | Keterangan |
| :--- | :--- | :--- |
| `HRM_UI_USERNAME` / `HRM_UI_PASSWORD` | `admin` / `hrm12345` | Akun **HR Manager** (akses penuh, approval cuti, bonus, payroll, integration) |
| `HRM_STAFF_USERNAME` / `HRM_STAFF_PASSWORD` | `hrstaff` / `hrstaff123` | Akun **HR Admin** (operasional karyawan, absensi, ajuan cuti & rekrutmen) |
| `HRM_EMPLOYEE_USERNAME` / `HRM_EMPLOYEE_PASSWORD` | `karyawan` / `karyawan123` | Akun **Karyawan / ESS** (portal pribadi: ajuan cuti & slip gaji sendiri) |

Di komputer yang menjalankan HRM (`localhost`), halaman login menampilkan tombol **Masuk sekali klik** per peran tanpa mengetik sandi. Lewat ngrok atau cloud tombol itu tidak muncul dan permintaannya ditolak (`403`), jadi tetap wajib sandi.

Ganti kredensial pada `.env` sebelum dijalankan di luar lokal. Semua password di-hash dengan `scrypt` di tabel `users`, dan setiap role dibatasi secara ketat lewat RBAC (`403 FORBIDDEN`). Sesi disimpan dengan cookie `HttpOnly` + `SameSite=Lax` dan berlaku 8 jam.

---

## Fitur Utama HRM (Versi Final Pangong UI)

1. **Dashboard Eksekutif & Klasifikasi Tenaga Kerja 3-Jalur Manufaktur:** Memantau *headcount* per jalur **Direct Labor**, **Indirect Labor**, dan **Commercial Sales** pada setiap *cost center* (`CC-100`..`CC-500`), ringkasan kehadiran/shift, status rekrutmen, dan status payroll periode aktif.
2. **Master Karyawan (Input Manual Penuh):** Pengelolaan data karyawan secara manual (kode karyawan, departemen, `integration_role`, `labor_category`, gaji pokok, tunjangan tetap, dan tarif lembur). Klik nama karyawan (di halaman Karyawan atau Bonus) untuk membuka **Laporan Kinerja Bulanan**: absensi, hasil kerja sesuai peran, catatan harian, dan langkah disipliner, siap dicetak atau disimpan sebagai PDF. Hasil kerja yang belum ada datanya di sistem dicetak sebagai baris kosong untuk diisi atasan.
3. **Absensi, Shift Pabrik & Cuti:** Pencatatan kehadiran harian beserta kode shift pabrik (**Shift 1** Rp 0, **Shift 2** Rp 35.000/hari, **Shift 3** Rp 60.000/hari), lembur internal, **Tarik Lembur dari SCM** (disimpan per tanggal bila SCM mengirim rincian harian), serta persetujuan cuti dengan pemotongan kuota otomatis. Cuti yang disetujui langsung tercatat sebagai `CUTI`/`SAKIT` di tabel absensi; jumlah hari dihitung dari hari kerja Senin–Jumat dan pengajuan yang tanggalnya bertabrakan ditolak (`409`). Tab **Kalender** menampilkan absensi bulanan per karyawan: hijau = masuk, kuning = cuti/sakit/izin, merah = alpha; arahkan kursor ke tanggal untuk keterangannya.
4. **Rekrutmen, Cek Anggaran Keuangan & Auto-Onboarding:** Mengelola *Manpower Request* (internal maupun dari API SCM/CRM), memeriksa **Sisa Anggaran** (`GET /v1/budgets/{cost_center}/remaining`), mengajukan **Reservasi Budget** ke Keuangan (`POST /v1/budget-reservations` dengan `Idempotency-Key` dan guard `422`), hingga konversi kandidat `HIRED` menjadi karyawan aktif. `HIRED` ditolak bila anggaran belum `APPROVED` Keuangan (`409 BUDGET_NOT_APPROVED`) atau kuota *headcount* sudah penuh (`409 HEADCOUNT_FULL`), dan karyawan tidak diaktifkan sebelum data offering lengkap: gaji aktual, tanggal mulai kerja, bank, nomor rekening, NPWP, dan BPJS (`422 ONBOARDING_DATA_INCOMPLETE`).
5. **Sistem Bonus 3-Jalur dengan Verifikasi Keuangan (`/bonus`):**
   - **Opsi 1 — Bonus Kinerja / KPI:** Perhitungan berdasarkan *grade* dan skor KPI. Karyawan yang belum dinilai bernilai `0` (tidak dapat bonus KPI). KPI di bawah **70** wajib diberi catatan tindak lanjut (mis. coaching, pelatihan ulang, SP1) sebelum bonus bisa diajukan ke Keuangan.
   - **Opsi 2 — Bonus Target CRM & SCM:** Sinkronisasi capaian komisi/deal CRM untuk jalur `COMMERCIAL_SALES` dan capaian jam lembur/output SCM untuk jalur `DIRECT_LABOR`.
   - **Opsi 3 — Bonus Kehadiran (0-Alpha):** Rp 500.000 bila ada catatan hadir, 0 `ALPHA`, dan tidak sedang cuti/sakit/izin pada periode itu.
   - **Persetujuan Keuangan:** HRM mengajukan `BudgetReservation` bonus per *cost center* (`POST /v1/budget-reservations`, kode `BON-YYYY-MM-<CC>`). Keuangan mengunci dana lalu memutuskan; keputusan yang masih `PENDING_APPROVAL` dikirim belakangan lewat callback `POST /api/v1/external/approvals/{id}` (`kind=BONUS_RESERVATION`). Bonus baru ikut *payroll* setelah semua *cost center* disetujui.
6. **Payroll Engine, PPh 21 TER, BPJS Lengkap & Slip Gaji Terproteksi:** Menghitung gaji pokok + tunjangan tetap + tunjangan shift (khusus non-sales) + lembur + bonus − potongan (**PPh 21 TER PP 58/2023 & PMK 168/2023** kategori A/B/C per status `PTKP`, serta **BPJS Kesehatan 1%/4%**, **JHT 2%/3,7%**, **JP 1%/2%**, **JKK 0,89%/0,24%**, dan **JKM 0,30%** dengan pemisahan potongan karyawan vs tanggungan perusahaan) − potongan Alpha. Gaji pokok & tunjangan diprorata menurut hari kerja untuk karyawan yang masuk atau keluar di tengah bulan (karyawan nonaktif tetap dibayar sampai `resign_date`). Bila SCM mengirim lembur seorang karyawan, lembur manual (`INTERNAL`) karyawan itu diabaikan agar tidak terhitung ganda. Sistem ini juga mengirim `PayrollAccrual` per *cost center* ke Keuangan (`POST /v1/payroll-accruals` dengan `Idempotency-Key` deterministik), menerima callback persetujuan/penolakan & `PaymentStatus` (`UNPAID`/`PAID`/`FAILED`), serta mencatat status bayar **per karyawan**: callback boleh membawa `lines` [{`employee_code`, `payment_status`}] sehingga satu rekening yang gagal transfer hanya menahan karyawan itu (batch menjadi `PARTIAL_PAID`). **Slip Gaji Digital** terbit per karyawan setelah barisnya `PAID` (`422 PAYSLIP_NOT_PAID` sebelum lunas).
7. **Integration Hub & Audit Log (`/integration`):** Memperbarui URL `ngrok` mitra melalui dialog **Ubah URL Ngrok**, melihat pratinjau langsung data Keuangan, mengelola `client_id` inbound (disimpan sebagai hash `scrypt` dengan pembatasan *scope*), serta memantau *audit log* Inbound/Outbound lengkap dengan `X-Request-ID`.
8. **RBAC 3 Peran & Portal Karyawan (`/ess`):** Pemisahan wewenang (*Segregation of Duties*) antara `HR_MANAGER`, `HR_ADMIN`, dan `EMPLOYEE` (Self-Service untuk pengajuan cuti pribadi dan cetak slip gaji pribadi).

---

## Keterbatasan Mockup (disengaja)

Hal-hal berikut sengaja disederhanakan karena sistem ini purwarupa untuk tugas kuliah, bukan sistem produksi:

- **Upah lembur sederhana:** jam lembur × tarif per jam karyawan, belum memakai pengali 1,5×/2× PP 35/2021 dan batas jam lembur legal.
- **Absensi diinput manual:** belum ada mesin fingerprint/RFID atau fitur *clock-in/clock-out*, jadi jam masuk-pulang aktual dan keterlambatan dicatat HR secara manual.
- **Hari libur nasional belum dihitung:** hari kerja = Senin–Jumat (dipakai untuk prorata gaji dan jumlah hari cuti).
- **Lembur SCM tanpa rincian harian:** bila SCM hanya mengirim total bulanan, total itu disimpan di hari kerja terakhir periode dengan catatan "rekap bulanan".
- **Bonus target produksi memakai jam lembur:** disepakati tetap, mengikuti data yang tersedia dari SCM/CRM (belum memakai output produksi, OEE, atau *defect rate*).
- **Penilai KPI oleh HR Manager:** belum ada login terpisah bagi manajer tiap departemen (Produksi/CRM/Keuangan); penilai KPI di sistem dilakukan oleh peran `HR_MANAGER`.
- **Token OAuth & sesi di memori:** hilang saat server restart. Untuk demo akhir HRM dijalankan lokal dengan SQLite sesuai arahan mata kuliah dan diekspos lewat **ngrok**.

---

## Ringkasan Kontrak API

Dokumentasi kontrak lengkap tersedia di `docs/KONTRAK_API_HRM.md` dan `docs/Panduan_Fitur_dan_Integrasi_HRM_Kelompok12.pdf`. Endpoint eksternal memakai *Bearer token* dari `POST /oauth/token`.

### Inbound (Disediakan HRM untuk Mitra)

| Pemanggil | Endpoint | Fungsi |
| :--- | :--- | :--- |
| CRM, SCM | `GET /api/v1/external/employees?role=&status=&k3_valid=` | Daftar staf aktif + `cost_center` + `labor_category` + `k3_valid` |
| CRM, SCM | `GET /api/v1/external/employees/{employee_code}` | Profil satu karyawan |
| CRM, SCM | `POST`, `GET /api/v1/external/manpower-requests` | Pengajuan dan pemantauan status permintaan SDM |
| Keuangan | `POST /api/v1/external/approvals/{approval_id}` | Callback keputusan approval/penolakan beserta alasan (`kind`: `PAYROLL_ACCRUAL`, `BUDGET_RESERVATION`, `BONUS_RESERVATION`) |
| Keuangan | `POST /api/v1/external/payroll/{batch_code}/payment-callback` | Pembaruan `PaymentStatus` (`UNPAID`/`PAID`/`FAILED`/`REJECTED`, khusus `kel2_keuangan`), opsional `lines` per karyawan |
| per mitra | `GET /api/v1/external/logs/summary`, `GET /health` | Ringkasan log integrasi milik pemanggil & cek kesehatan layanan |

> **Catatan Kompatibilitas Kontrak:** Fitur UI sertifikasi K3 sudah dihapus dari tampilan HRM, namun atribut `k3_valid` pada endpoint eksternal tetap dipertahankan demi menjaga kompatibilitas kontrak API dengan SCM/CRM.

### Outbound (Dipanggil HRM ke Mitra)

- **Keuangan:** `GET /v1/budgets/{cost_center}/remaining`, `POST /v1/budget-reservations`, `POST /v1/payroll-accruals`, `GET /v1/payroll-accruals/{run_id}`
- **CRM:** `GET /v1/sales/komisi`
- **SCM:** `GET /v1/operasional/lembur` (opsional `rincian`: [{`tanggal`, `jam`}] per karyawan)

---

## Automated Tests

Jalankan seluruh pengujian otomatis (`pytest`) untuk memverifikasi alur UI, OAuth, idempotensi, bonus 3-jalur, shift pabrik, serta integrasi lintas divisi:

```bash
pytest -v
```
