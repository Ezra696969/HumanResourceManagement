"""Mengisi data demo HRM PT Panata Jaya Mandiri lewat API lokal (bukan langsung ke database).

Nama dan kode karyawan EMP-001..EMP-008 mengikuti dokumen kelompok (Grand Design & Laporan Akhir),
ditambah 4 operator lini produksi/gudang agar jalur Direct Labor dan Shift 1-3 terlihat.

Data yang bergantung pada mitra (komisi CRM, lembur SCM, persetujuan & pembayaran Keuangan)
tidak dipalsukan: muncul sendiri setelah server mitra online dan tombol sinkronisasi ditekan.

Pakai (server HRM harus sudah jalan dan database masih kosong):
    .venv/bin/python scripts/isi_data_demo.py [--base http://127.0.0.1:5000]
"""
import argparse
import os
import sys
from datetime import date, timedelta

import requests

PERIOD = "2026-11"

# (kode, nama, email, hp, dept, jabatan, tipe, role, gabung, gaji, tunjangan, tarif_lembur, bank, rekening, catatan)
EMPLOYEES = [
    ("EMP-001", "Hendra Gunawan", "hendra.gunawan@panatajayamandiri.co.id", "081240002001", "HRD", "HR & Industrial Relations Manager", "TETAP", "INTERNAL", "2022-04-01", 11500000, 2000000, 70000, "BCA", "5310011221", "Pengelola hubungan industrial & payroll pabrik"),
    ("EMP-002", "Budi Santoso", "budi.santoso@panatajayamandiri.co.id", "081240002002", "PRD", "Supervisor Lini Produksi Otomotif", "TETAP", "SCM_OPS", "2022-08-12", 9500000, 1800000, 65000, "BRI", "0038122331", "Pengawas target output OEM & shift operator mesin (CC-200)"),
    ("EMP-003", "Slamet Riyadi", "slamet.riyadi@panatajayamandiri.co.id", "081240002003", "PRD", "Operator Mesin Stamping & CNC Senior", "TETAP", "SCM_OPS", "2023-03-01", 6800000, 1200000, 50000, "BRI", "0038199442", "Buruh pabrik lini otomotif + tunjangan shift (CC-200)"),
    ("EMP-004", "Agus Setiawan", "agus.setiawan@panatajayamandiri.co.id", "081240002004", "SCM", "Kepala Gudang Bahan Baku & Receiving", "TETAP", "SCM_OPS", "2023-01-20", 8200000, 1500000, 55000, "Mandiri", "1410088123", "Penanggung jawab stok gudang & Goods Receipt (GR) SCM (CC-300)"),
    ("EMP-005", "Rina Marlina", "rina.marlina@panatajayamandiri.co.id", "081240002005", "SLS", "OEM Key Account Sales Lead", "TETAP", "CRM_SALES", "2023-07-01", 8800000, 1500000, 55000, "BCA", "5310044112", "Penjualan kontrak komponen ke customer OEM (komisi CRM)"),
    ("EMP-006", "Doni Saputra", "doni.saputra@panatajayamandiri.co.id", "081240002006", "SLS", "OEM & Distributor Account Executive", "KONTRAK", "CRM_SALES", "2024-05-10", 7200000, 1200000, 48000, "BNI", "0441234561", "Akuisisi distributor & pemantauan termin OEM area Jawa (komisi CRM)"),
    ("EMP-007", "Taufik Hidayat", "taufik.h@panatajayamandiri.co.id", "081240002007", "PRD", "Quality Control (IATF/ISO) Inspector", "TETAP", "INTERNAL", "2024-02-01", 7500000, 1300000, 52000, "BCA", "5310099812", "Inspeksi standar mutu komponen otomotif"),
    ("EMP-008", "Maya Sari", "maya.sari@panatajayamandiri.co.id", "081240002008", "FIN", "Payroll & Cost Center Accounting Staff", "TETAP", "FINANCE", "2023-10-15", 8000000, 1200000, 50000, "Mandiri", "1410055612", "Rekonsiliasi upah buruh per cost center & dukungan 3-way match Keuangan"),
    ("EMP-009", "Joko Susilo", "joko.susilo@panatajayamandiri.co.id", "081240002009", "PRD", "Operator Mesin Press Stamping", "TETAP", "SCM_OPS", "2023-09-04", 5600000, 900000, 45000, "BRI", "0038211457", "Operator press stamping bracket & panel bodi (CC-200)"),
    ("EMP-010", "Dedi Kurniawan", "dedi.kurniawan@panatajayamandiri.co.id", "081240002010", "PRD", "Operator CNC Machining", "KONTRAK", "SCM_OPS", "2024-08-19", 5400000, 850000, 45000, "BCA", "5310102233", "Operator CNC poros & flange komponen OEM (CC-200)"),
    ("EMP-011", "Wahyuni Lestari", "wahyuni.lestari@panatajayamandiri.co.id", "081240002011", "PRD", "Operator Assembling Komponen", "TETAP", "SCM_OPS", "2024-01-08", 5200000, 850000, 42000, "Mandiri", "1410133890", "Perakitan sub-assembly komponen otomotif (CC-200)"),
    ("EMP-012", "Rudi Hartono", "rudi.hartono@panatajayamandiri.co.id", "081240002012", "SCM", "Operator Forklift & Helper Gudang", "KONTRAK", "SCM_OPS", "2025-02-03", 5000000, 800000, 40000, "BRI", "0038255610", "Bongkar muat bahan baku & penyimpanan gudang (CC-300)"),
]

# Operator lini produksi bergilir shift per pekan; gudang bergantian Shift 1/2.
SHIFT_ROTATION = {
    "EMP-003": ["SHIFT_1", "SHIFT_2", "SHIFT_3", "SHIFT_1", "SHIFT_2"],
    "EMP-009": ["SHIFT_2", "SHIFT_3", "SHIFT_1", "SHIFT_2", "SHIFT_3"],
    "EMP-010": ["SHIFT_3", "SHIFT_1", "SHIFT_2", "SHIFT_3", "SHIFT_1"],
    "EMP-011": ["SHIFT_1", "SHIFT_1", "SHIFT_2", "SHIFT_2", "SHIFT_1"],
    "EMP-012": ["SHIFT_1", "SHIFT_2", "SHIFT_1", "SHIFT_2", "SHIFT_1"],
}

# Hari khusus per karyawan: tanggal -> (status, catatan)
SPECIAL_DAYS = {
    "EMP-002": {"2026-11-03": ("TERLAMBAT", "Terlambat 20 menit, macet jalur Waru"), "2026-11-17": ("TERLAMBAT", "Terlambat 15 menit")},
    "EMP-003": {"2026-11-24": ("ALPHA", "Tidak masuk tanpa keterangan")},
    "EMP-005": {"2026-11-10": ("IZIN", "Kunjungan customer OEM di Cikarang (izin luar kantor)")},
    "EMP-006": {"2026-11-09": ("TERLAMBAT", "Terlambat 30 menit"), "2026-11-25": ("TERLAMBAT", "Terlambat 10 menit")},
    "EMP-007": {"2026-11-12": ("CUTI", "Cuti tahunan disetujui"), "2026-11-13": ("CUTI", "Cuti tahunan disetujui")},
    "EMP-009": {"2026-11-05": ("SAKIT", "Sakit demam, surat dokter"), "2026-11-06": ("SAKIT", "Sakit demam, surat dokter")},
    "EMP-010": {"2026-11-19": ("TERLAMBAT", "Terlambat 25 menit, pergantian shift"), "2026-11-27": ("ALPHA", "Tidak masuk tanpa keterangan")},
    "EMP-012": {"2026-11-16": ("IZIN", "Izin mengurus SIO forklift ke Disnaker")},
}

# Lembur internal (jam) per tanggal
OVERTIME = {
    "EMP-002": {"2026-11-20": 2, "2026-11-27": 2},
    "EMP-003": {"2026-11-04": 2, "2026-11-11": 3, "2026-11-18": 2, "2026-11-25": 3},
    "EMP-004": {"2026-11-13": 2, "2026-11-30": 3},
    "EMP-009": {"2026-11-10": 2, "2026-11-12": 2, "2026-11-19": 3, "2026-11-26": 2, "2026-11-30": 2},
    "EMP-010": {"2026-11-04": 2, "2026-11-11": 2},
    "EMP-011": {"2026-11-18": 1, "2026-11-25": 2},
    "EMP-012": {"2026-11-13": 3, "2026-11-20": 2, "2026-11-30": 3},
}

# (kode, jenis, mulai, selesai, hari, alasan, keputusan)  keputusan: APPROVED / REJECTED / None = menunggu
LEAVES = [
    ("EMP-007", "TAHUNAN", "2026-11-12", "2026-11-13", 2, "Acara pernikahan saudara di Malang", "APPROVED"),
    ("EMP-009", "SAKIT", "2026-11-05", "2026-11-06", 2, "Demam tinggi, surat keterangan dokter terlampir", "APPROVED"),
    ("EMP-011", "TAHUNAN", "2026-11-26", "2026-11-26", 1, "Keperluan keluarga", "REJECTED"),
    ("EMP-005", "TAHUNAN", "2026-12-17", "2026-12-18", 2, "Liburan keluarga akhir tahun"),
    ("EMP-006", "KHUSUS", "2026-12-21", "2026-12-21", 1, "Wisuda adik di Surabaya"),
    ("EMP-008", "TAHUNAN", "2026-12-28", "2026-12-30", 3, "Pulang kampung akhir tahun"),
]

# (sistem, dept, jabatan, jumlah, gaji_estimasi, alasan)
MANPOWER = [
    ("SCM", "SCM", "Operator Gudang & Receiving Material Otomotif", 2, 6500000, "Lonjakan batch komponen otomotif OEM & proses Goods Receipt gudang"),
    ("INTERNAL", "PRD", "Operator Mesin Stamping Shift 3", 2, 5500000, "Penambahan kapasitas shift malam untuk order bracket OEM Q1 2027"),
    ("CRM", "SLS", "OEM Account Executive Jawa Timur", 1, 7500000, "Pengembangan akun distributor & OEM baru wilayah Jawa Timur"),
]

# (indeks MR, nama, email, hp, keahlian, tahap)
APPLICANTS = [
    (0, "Wahyu Prasetyo", "wahyu.p@mail.id", "081377889900", "Manajemen Gudang, Forklift SIO, Goods Receipt & Stock Opname", "INTERVIEW"),
    (0, "Fitri Handayani", "fitri.handayani@mail.id", "081355201144", "Administrasi gudang, WMS, Goods Receipt", "OFFERED"),
    (1, "Andi Pratama", "andi.pratama@mail.id", "081233450987", "Operator press stamping 2 tahun, K3 dasar", "SCREENING"),
    (1, "Lukman Hakim", "lukman.hakim@mail.id", "085645127733", "Lulusan SMK Teknik Pemesinan, CNC dasar", "APPLIED"),
    (1, "Bayu Aji Nugroho", "bayu.aji@mail.id", "082139904512", "Operator gerinda, belum pengalaman stamping", "REJECTED"),
    (2, "Sinta Dewi Anggraini", "sinta.dewi@mail.id", "081298761234", "B2B sales otomotif 3 tahun, negosiasi kontrak OEM", "INTERVIEW"),
]

# Skor KPI periode (bonus Opsi 1): A >= 90, B >= 80, C >= 70, D < 70
KPI_SCORES = {
    "EMP-001": 88, "EMP-002": 91, "EMP-003": 84, "EMP-004": 86, "EMP-005": 93, "EMP-006": 78,
    "EMP-007": 90, "EMP-008": 82, "EMP-009": 87, "EMP-010": 68, "EMP-011": 81, "EMP-012": 75,
}
# KPI di bawah 70 wajib punya rencana tindak lanjut sebelum bonus diajukan ke Keuangan
KPI_FOLLOWUP = {
    "EMP-010": "Coaching mingguan dengan supervisor produksi + pelatihan ulang SOP CNC",
}


def working_days(period: str) -> list[date]:
    y, m = map(int, period.split("-"))
    d = date(y, m, 1)
    days = []
    while d.month == m:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    return days


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:5000")
    args = ap.parse_args()
    base = args.base.rstrip("/")

    s = requests.Session()
    r = s.post(f"{base}/login", data={
        "username": os.environ.get("HRM_UI_USERNAME", "admin"),
        "password": os.environ.get("HRM_UI_PASSWORD", "hrm12345"),
        "next": "/",
    }, allow_redirects=False, timeout=10)
    if "hrm_session" not in s.cookies:
        sys.exit(f"Login gagal (HTTP {r.status_code}). Periksa HRM_UI_USERNAME / HRM_UI_PASSWORD.")

    def call(method: str, path: str, **kw):
        resp = s.request(method, f"{base}{path}", timeout=30, **kw)
        if resp.status_code >= 400:
            sys.exit(f"{method} {path} gagal: HTTP {resp.status_code} {resp.text[:300]}")
        return resp.json()

    if call("GET", "/api/v1/employees"):
        sys.exit("Database sudah berisi karyawan. Skrip ini hanya untuk database kosong; tidak ada yang diubah.")

    dept = {d["code"]: d["id"] for d in call("GET", "/api/v1/departments")}

    emp_id: dict[str, int] = {}
    for (code, name, email, phone, dcode, title, etype, role, join, sal, allow, otr, bank, acct, notes) in EMPLOYEES:
        row = call("POST", "/api/v1/employees", json={
            "employee_code": code, "full_name": name, "email": email, "phone": phone,
            "department_id": dept[dcode], "position_title": title, "employment_type": etype,
            "integration_role": role, "join_date": join, "base_salary": sal, "fixed_allowance": allow,
            "overtime_rate": otr, "bank_name": bank, "bank_account": acct, "notes": notes,
        })
        emp_id[code] = int(row.get("id") or row.get("employee", {}).get("id"))
    print(f"Karyawan: {len(emp_id)}")

    for item in LEAVES:
        code, ltype, start, end, days, reason = item[:6]
        decision = item[6] if len(item) > 6 else None
        lv = call("POST", "/api/v1/leaves", json={
            "employee_id": emp_id[code], "leave_type": ltype, "start_date": start,
            "end_date": end, "days_count": days, "reason": reason,
        })
        if decision:
            lv_id = lv.get("id") or lv.get("leave", {}).get("id")
            call("PATCH", f"/api/v1/leaves/{lv_id}", json={"status": decision, "reviewed_by": "Hendra Gunawan"})
    print(f"Pengajuan cuti: {len(LEAVES)}")

    n_att = 0
    for wi, day in enumerate(working_days(PERIOD)):
        iso = day.isoformat()
        week = (day.day - 1) // 7
        for code in emp_id:
            status, note = SPECIAL_DAYS.get(code, {}).get(iso, ("HADIR", ""))
            away = status in ("IZIN", "SAKIT", "CUTI", "ALPHA")
            shift = SHIFT_ROTATION.get(code, ["SHIFT_1"] * 5)[min(week, 4)]
            ot = 0 if away else OVERTIME.get(code, {}).get(iso, 0)
            if ot and not note:
                note = "Lembur kejar target order OEM" if code.startswith("EMP-0") else ""
            call("POST", "/api/v1/attendance", json={
                "employee_id": emp_id[code], "work_date": iso, "status": status, "shift_code": shift,
                "regular_hours": 0 if away else 8, "overtime_hours": ot, "note": note,
            })
            n_att += 1
    print(f"Catatan kehadiran {PERIOD}: {n_att}")

    mr_ids = []
    for system, dcode, title, hc, sal, reason in MANPOWER:
        mr = call("POST", "/api/v1/manpower-requests", json={
            "requester_system": system, "department_id": dept[dcode], "position_title": title,
            "headcount": hc, "estimated_salary": sal, "period": "2026-12", "reason": reason,
        })
        mr_ids.append(int(mr.get("id") or mr.get("manpower_request", {}).get("id")))
    for mr_idx, name, email, phone, skills, stage in APPLICANTS:
        ap_row = call("POST", "/api/v1/applicants", json={
            "manpower_request_id": mr_ids[mr_idx], "full_name": name, "email": email,
            "phone": phone, "skills": skills,
        })
        if stage != "APPLIED":
            call("PATCH", f"/api/v1/applicants/{ap_row['id']}/stage", json={"stage": stage})
    print(f"Permintaan SDM: {len(mr_ids)}, pelamar: {len(APPLICANTS)}")

    run = call("POST", "/api/v1/bonus/generate", json={"period": PERIOD, "sync_external": False})
    items = run.get("items") or call("GET", f"/api/v1/bonus/{PERIOD}").get("items", [])
    for it in items:
        score = KPI_SCORES.get(it.get("employee_code"))
        if score is not None:
            body = {"kpi_score": score}
            if it.get("employee_code") in KPI_FOLLOWUP:
                body["followup_note"] = KPI_FOLLOWUP[it["employee_code"]]
            call("PATCH", f"/api/v1/bonus/{PERIOD}/items/{it['id']}/kpi", json=body)
    print(f"Batch bonus {PERIOD}: {len(items)} karyawan")

    pay = call("POST", "/api/v1/payroll/generate", json={"period": PERIOD, "sync_external": False})
    print(f"Payroll {PERIOD}: {pay.get('batch_code') or pay.get('run', {}).get('batch_code', 'dibuat')}")
    print("Selesai.")


if __name__ == "__main__":
    main()
