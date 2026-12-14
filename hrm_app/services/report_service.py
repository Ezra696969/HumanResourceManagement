"""Laporan kinerja bulanan per karyawan. Hanya membaca data HRM; tidak memanggil API mitra."""
from datetime import date
from typing import Any

from hrm_app.database import db_session
from hrm_app.services.bonus_service import kpi_needs_followup
from hrm_app.services.workdays import count_working_days, parse_date, period_bounds

MONTHS = ("Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli",
          "Agustus", "September", "Oktober", "November", "Desember")
DAYS = ("Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min")
SHIFT_NAMES = {"SHIFT_1": "Shift 1", "SHIFT_2": "Shift 2", "SHIFT_3": "Shift 3"}
STATUS_LABELS = {
    "TERLAMBAT": "Terlambat",
    "SAKIT": "Sakit",
    "IZIN": "Izin",
    "CUTI": "Cuti",
    "ALPHA": "Alpha",
}

# Hasil kerja yang belum ada datanya di HRM: dicetak sebagai baris kosong untuk diisi atasan.
MANUAL_RESULTS = {
    "production": ["Output produksi dibanding target", "Produk cacat (reject)"],
    "warehouse": ["Ketepatan penerimaan barang (GR)", "Selisih stok opname"],
    "quality": ["Jumlah inspeksi", "Temuan ketidaksesuaian"],
    "sales": ["Kunjungan dan tindak lanjut customer"],
    "hr": ["Rekrutmen yang diselesaikan"],
    "finance": ["Ketepatan waktu tutup payroll"],
    "general": ["Hasil pekerjaan utama"],
}


def period_label(period: str) -> str:
    year, month = period.split("-")
    return f"{MONTHS[int(month) - 1]} {year}"


def date_label(value: date) -> str:
    return f"{value.day} {MONTHS[value.month - 1]} {value.year}"


def _num(value: float) -> str:
    return f"{value:g}".replace(".", ",")


def _rupiah(value: int) -> str:
    return "Rp " + f"{int(value):,}".replace(",", ".")


def report_track(emp: dict[str, Any]) -> str:
    """Menentukan jenis hasil kerja yang ditampilkan menurut peran karyawan."""
    role = str(emp["integration_role"] or "")
    labor = str(emp["labor_category"] or "")
    dept = str(emp["department_code"] or "")
    position = str(emp["position_title"] or "").lower()
    if role == "CRM_SALES" or labor == "COMMERCIAL_SALES":
        return "sales"
    if dept == "HRD":
        return "hr"
    if role == "FINANCE" or dept == "FIN":
        return "finance"
    if "quality" in position or "qc" in position.split():
        return "quality"
    if dept == "SCM":
        return "warehouse"
    if dept == "PRD" or role == "SCM_OPS" or labor == "DIRECT_LABOR":
        return "production"
    return "general"


def build_employee_report(employee_id: int, period: str) -> dict[str, Any] | None:
    """Merangkum absensi, lembur, dan hasil kerja satu karyawan untuk satu bulan."""
    start, end = period_bounds(period)
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT e.*, d.code AS department_code, d.name AS department_name, d.cost_center
            FROM employees e JOIN departments d ON d.id = e.department_id
            WHERE e.id = ?
            """,
            (employee_id,),
        ).fetchone()
        if not row:
            return None
        emp = dict(row)
        logs = [dict(r) for r in conn.execute(
            "SELECT * FROM attendance_logs WHERE employee_id = ? AND work_date LIKE ? ORDER BY work_date",
            (employee_id, f"{period}-%"),
        ).fetchall()]
        bonus = conn.execute(
            """
            SELECT b.* FROM bonus_items b JOIN bonus_runs r ON r.id = b.bonus_run_id
            WHERE b.employee_id = ? AND r.period = ?
            """,
            (employee_id, period),
        ).fetchone()
        pay = conn.execute(
            """
            SELECT p.crm_deals_count, p.crm_commission FROM payroll_items p
            JOIN payroll_runs r ON r.id = p.payroll_run_id
            WHERE p.employee_id = ? AND r.period = ?
            """,
            (employee_id, period),
        ).fetchone()
        payroll_run = conn.execute(
            "SELECT total_employees FROM payroll_runs WHERE period = ?", (period,)
        ).fetchone()
        # Keputusan cuti dicatat atas nama akun HR Manager (data lama: "HR Manager"), bukan nama karyawan.
        is_hr_manager = emp["department_code"] == "HRD" and "manager" in emp["position_title"].lower()
        leaves_decided = conn.execute(
            """
            SELECT COUNT(*) FROM leave_requests
            WHERE status IN ('APPROVED', 'REJECTED') AND start_date LIKE ?
              AND (reviewed_by = ? OR (? AND (reviewed_by = 'HR Manager' OR reviewed_by IN (
                    SELECT display_name FROM users WHERE role = 'HR_MANAGER'))))
            """,
            (f"{period}-%", emp["full_name"], is_hr_manager),
        ).fetchone()[0]

    # Baris SCM_SYNC hanya membawa jam lembur; kehadiran dihitung dari catatan INTERNAL.
    internal = [r for r in logs if r["source"] == "INTERNAL"]
    counts = {key: 0 for key in ("HADIR", *STATUS_LABELS)}
    shifts: dict[str, int] = {}
    for r in internal:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
        if r["status"] in ("HADIR", "TERLAMBAT"):
            shifts[r["shift_code"]] = shifts.get(r["shift_code"], 0) + 1

    active_start = max(start, parse_date(emp["join_date"]))
    active_end = min(end, date.today())
    if str(emp["resign_date"] or "").strip():
        active_end = min(active_end, parse_date(emp["resign_date"]))
    workdays = count_working_days(active_start, active_end)
    recorded = sum(1 for r in internal if parse_date(r["work_date"]).weekday() < 5)

    # Sama dengan payroll & bonus: lembur dari SCM menggantikan lembur manual (cegah hitung ganda).
    scm_rows = [r for r in logs if r["source"] == "SCM_SYNC" and float(r["overtime_hours"] or 0) > 0]
    manual_rows = [r for r in internal if float(r["overtime_hours"] or 0) > 0]
    overtime_rows = scm_rows or manual_rows
    overtime_hours = sum(float(r["overtime_hours"]) for r in overtime_rows)

    results: list[dict[str, Any]] = []
    track = report_track(emp)
    if track == "sales":
        source = pay if pay and int(pay["crm_deals_count"] or 0) else None
        deals = int(source["crm_deals_count"]) if source else int(bonus["crm_deals_count"] or 0) if bonus else 0
        commission = (
            int(source["crm_commission"] or 0) if source else int(bonus["crm_commission_ref"] or 0) if bonus else 0
        )
        results.append({"label": "Jumlah deal", "value": f"{deals} deal", "source": "CRM"})
        results.append({"label": "Komisi penjualan", "value": _rupiah(commission), "source": "CRM"})
    elif track == "hr":
        results.append({"label": "Pengajuan cuti yang diputuskan", "value": f"{leaves_decided} pengajuan", "source": "HRM"})
    elif track == "finance":
        value = f"{payroll_run['total_employees']} karyawan" if payroll_run else "Belum dibuat"
        results.append({"label": "Payroll yang disiapkan (satu departemen)", "value": value, "source": "HRM"})
    if track in ("production", "warehouse", "quality") and shifts:
        value = ", ".join(f"{SHIFT_NAMES.get(code, code)}: {n} hari" for code, n in sorted(shifts.items()))
        results.append({"label": "Pembagian shift", "value": value, "source": "Absensi"})
    if track in ("production", "warehouse") or overtime_hours:
        results.append({
            "label": "Jam lembur",
            "value": f"{_num(overtime_hours)} jam",
            "source": "SCM" if scm_rows else "Absensi",
        })
    results.extend({"label": label, "value": None, "source": "Diisi atasan"} for label in MANUAL_RESULTS[track])

    daily = [
        {"date": r["work_date"], "kind": STATUS_LABELS[r["status"]], "note": r["note"] or "-"}
        for r in internal if r["status"] in STATUS_LABELS
    ] + [
        {"date": r["work_date"], "kind": f"Lembur {_num(float(r['overtime_hours']))} jam", "note": r["note"] or "-"}
        for r in overtime_rows
    ]
    daily.sort(key=lambda item: item["date"])
    for item in daily:
        d = parse_date(item["date"])
        item["date"] = f"{DAYS[d.weekday()]}, {d.day} {MONTHS[d.month - 1][:3]}"

    followup = None
    if bonus and kpi_needs_followup(bonus["kpi_score"]):
        followup = str(bonus["kpi_followup_note"] or "").strip() or "Belum diisi"

    return {
        "employee": emp,
        "period": period,
        "period_label": period_label(period),
        "track": track,
        "workdays": workdays,
        "present_days": counts["HADIR"] + counts["TERLAMBAT"],
        "counts": counts,
        "unrecorded_days": max(0, workdays - recorded),
        "overtime_hours": overtime_hours,
        "results": results,
        "daily": daily,
        "followup": followup,
        "has_data": bool(logs),
        "printed_at": date_label(date.today()),
    }
