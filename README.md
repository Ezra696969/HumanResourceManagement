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
| `HRM_UI_USERNAME` | `admin` | Username operator UI |
| `HRM_UI_PASSWORD` | `hrm12345` | Password (disimpan sebagai hash `scrypt` di tabel `users`) |

Ganti keduanya pada `.env` sebelum dijalankan di luar lokal. Sesi disimpan dengan cookie `HttpOnly` + `SameSite=Lax` dan berlaku 8 jam.

---

## Fitur Utama HRM (Versi Final Pangong UI)

1. **Dashboard Eksekutif & Klasifikasi Tenaga Kerja 3-Jalur Manufaktur:** Memantau *headcount* per jalur **Direct Labor**, **Indirect Labor**, dan **Commercial Sales** pada setiap *cost center* (`CC-100`..`CC-500`), ringkasan kehadiran/shift, status rekrutmen, dan status payroll periode aktif.
2. **Master Karyawan (Input Manual Penuh):** Pengelolaan data karyawan secara manual (kode karyawan, departemen, `integration_role`, `labor_category`, gaji pokok, tunjangan tetap, dan tarif lembur).
3. **Absensi, Shift Pabrik & Cuti:** Pencatatan kehadiran harian beserta kode shift pabrik (**Shift 1** Rp 0, **Shift 2** Rp 35.000/hari, **Shift 3** Rp 60.000/hari), lembur internal, **Tarik Lembur dari SCM**, serta persetujuan cuti dengan pemotongan kuota otomatis.
4. **Rekrutmen, Cek Anggaran Keuangan & Auto-Onboarding:** Mengelola *Manpower Request* (internal maupun dari API SCM/CRM), memeriksa **Sisa Anggaran** (`GET /v1/budgets/{cost_center}/remaining`), mengajukan **Reservasi Budget** ke Keuangan (`POST /v1/budget-reservations` dengan `Idempotency-Key` dan guard `422`), hingga konversi otomatis kandidat berstatus `HIRED` menjadi karyawan aktif.
5. **Sistem Bonus 3-Jalur dengan Verifikasi Keuangan (`/bonus`):**
   - **Opsi 1 — Bonus Kinerja / KPI:** Perhitungan otomatis berdasarkan *grade* dan skor KPI karyawan.
   - **Opsi 2 — Bonus Target CRM & SCM:** Sinkronisasi capaian komisi/deal CRM untuk jalur `COMMERCIAL_SALES` dan capaian jam lembur/output SCM untuk jalur `DIRECT_LABOR`.
   - **Opsi 3 — Bonus Kehadiran (0-Alpha):** Penghargaan disiplin hadir penuh tanpa `ALPHA` dalam periode aktif.
   - **Verifikasi Keuangan:** Memvalidasi total usulan bonus per *cost center* terhadap sisa anggaran Keuangan sebelum diterapkan ke *payroll*.
6. **Payroll Engine & Slip Gaji Terproteksi:** Menghitung gaji pokok + tunjangan tetap + tunjangan shift (khusus non-sales) + lembur (Internal & SCM) + bonus − potongan (PPh21/BPJS/Alpha), mengirim `PayrollAccrual` per *cost center* ke Keuangan (`POST /v1/payroll-accruals` dengan `Idempotency-Key` deterministik), menerima callback persetujuan/penolakan & `PaymentStatus` (`UNPAID`/`PAID`/`FAILED`), serta mengunci cetak **Slip Gaji Digital** hingga pembayaran berstatus `PAID` (`422 PAYSLIP_NOT_PAID` sebelum lunas).
7. **Integration Hub & Audit Log (`/integration`):** Memperbarui URL `ngrok` mitra melalui dialog **Ubah URL Ngrok**, melihat pratinjau langsung data Keuangan, mengelola `client_id` inbound (disimpan sebagai hash `scrypt` dengan pembatasan *scope*), serta memantau *audit log* Inbound/Outbound lengkap dengan `X-Request-ID`.

---

## Ringkasan Kontrak API

Dokumentasi kontrak lengkap tersedia di `docs/KONTRAK_API_HRM.md` dan `docs/Panduan_Fitur_dan_Integrasi_HRM_Kelompok12.pdf`. Endpoint eksternal memakai *Bearer token* dari `POST /oauth/token`.

### Inbound (Disediakan HRM untuk Mitra)

| Pemanggil | Endpoint | Fungsi |
| :--- | :--- | :--- |
| CRM, SCM | `GET /api/v1/external/employees?role=&status=&k3_valid=` | Daftar staf aktif + `cost_center` + `labor_category` + `k3_valid` |
| CRM, SCM | `GET /api/v1/external/employees/{employee_code}` | Profil satu karyawan |
| CRM, SCM | `POST`, `GET /api/v1/external/manpower-requests` | Pengajuan dan pemantauan status permintaan SDM |
| Keuangan | `POST /api/v1/external/approvals/{approval_id}` | Callback keputusan approval/penolakan beserta alasan dari Keuangan |
| Keuangan | `POST /api/v1/external/payroll/{batch_code}/payment-callback` | Pembaruan `PaymentStatus` (`UNPAID`/`PAID`/`FAILED`/`REJECTED`, khusus `kel2_keuangan`) |
| per mitra | `GET /api/v1/external/logs/summary`, `GET /health` | Ringkasan log integrasi milik pemanggil & cek kesehatan layanan |

> **Catatan Kompatibilitas Kontrak:** Fitur UI sertifikasi K3 sudah dihapus dari tampilan HRM, namun atribut `k3_valid` pada endpoint eksternal tetap dipertahankan demi menjaga kompatibilitas kontrak API dengan SCM/CRM.

### Outbound (Dipanggil HRM ke Mitra)

- **Keuangan:** `GET /v1/budgets/{cost_center}/remaining`, `POST /v1/budget-reservations`, `POST /v1/payroll-accruals`, `GET /v1/payroll-accruals/{run_id}`
- **CRM:** `GET /v1/sales/komisi`
- **SCM:** `GET /v1/operasional/lembur`

---

## Automated Tests

Jalankan seluruh pengujian otomatis (`pytest`) untuk memverifikasi alur UI, OAuth, idempotensi, bonus 3-jalur, shift pabrik, serta integrasi lintas divisi:

```bash
pytest -v
```
