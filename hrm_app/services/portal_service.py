"""Layanan baca/tulis lokal untuk Portal Mandiri Karyawan (/portal).

Seluruh data berasal dari SQLite internal HRM dan tidak melakukan panggilan API keluar ke divisi lain.
"""
from datetime import date
from typing import Any

from hrm_app.config import DEFAULT_PERIOD
from hrm_app.database import db_session
from hrm_app.services.bonus_service import (
    ATTENDANCE_BONUS_AMOUNT,
    KPI_MIN_SCORE,
    attendance_bonus_amount,
    kpi_grade_and_rate,
    ops_target_bonus,
)
from hrm_app.services.workdays import count_working_days, parse_date, period_bounds

BONUS_STATUS_LABELS = {
    "APPLIED_TO_PAYROLL": "Sudah dimasukkan ke perhitungan gaji (Payroll)",
    "VERIFIED_FINANCE": "Disetujui Keuangan — akan dibayarkan saat gaji periode ini",
    "PENDING_FINANCE_APPROVAL": "Menunggu persetujuan anggaran dari Keuangan",
    "BUDGET_INSUFFICIENT": "Menunggu revisi anggaran Keuangan (belum disetujui)",
    "DRAFT": "Dihitung HR — belum diajukan ke Keuangan",
}


def resolve_employee_for_user(user: dict[str, Any]) -> dict[str, Any] | None:
    """Menentukan data karyawan berdasarkan employee_code pada sesi pengguna."""
    emp_code = str(user.get("employee_code") or "").strip()
    base_sql = """
        SELECT e.*, d.code AS department_code, d.name AS department_name, d.cost_center
        FROM employees e
        JOIN departments d ON d.id = e.department_id
    """
    with db_session() as conn:
        row = None
        if emp_code:
            row = conn.execute(
                base_sql + " WHERE UPPER(e.employee_code) = UPPER(?)",
                (emp_code,),
            ).fetchone()
        if not row:
            row = conn.execute(
                base_sql + " WHERE e.status != 'NONAKTIF' ORDER BY e.id LIMIT 1"
            ).fetchone()
        if not row:
            row = conn.execute(base_sql + " ORDER BY e.id LIMIT 1").fetchone()
    return dict(row) if row else None


def _bonus_track(emp: dict[str, Any]) -> str:
    labor = str(emp.get("labor_category") or "INDIRECT_LABOR").upper()
    role = str(emp.get("integration_role") or "INTERNAL").upper()
    if labor == "COMMERCIAL_SALES" or role == "CRM_SALES":
        return "sales"
    if labor == "DIRECT_LABOR" or role == "SCM_OPS":
        return "ops"
    return "office"


def _attendance_bonus_note(alpha_days: int, leave_days: int, present_days: int) -> str:
    if alpha_days > 0:
        return f"Hangus karena tercatat Alpha {alpha_days} hari pada periode ini"
    if leave_days > 0:
        return f"Tidak berlaku karena terdapat {leave_days} hari cuti/sakit/izin"
    if present_days <= 0:
        return "Belum memenuhi syarat (belum ada catatan kehadiran)"
    return f"Memenuhi syarat kehadiran penuh ({present_days} hari hadir, 0 Alpha)"


def _collect_available_periods(conn, employee_id: int, requested_period: str) -> list[str]:
    periods = {requested_period, DEFAULT_PERIOD}
    for sql, params in (
        ("SELECT DISTINCT substr(work_date, 1, 7) AS p FROM attendance_logs WHERE employee_id = ?", (employee_id,)),
        ("SELECT DISTINCT period AS p FROM bonus_runs", ()),
        ("SELECT DISTINCT period AS p FROM payroll_runs", ()),
    ):
        for r in conn.execute(sql, params).fetchall():
            val = str(r["p"] or "").strip()
            if len(val) == 7 and "-" in val:
                periods.add(val)
    return sorted(periods, reverse=True)


def build_employee_portal_data(employee_id: int, period: str = DEFAULT_PERIOD) -> dict[str, Any] | None:
    """Menyusun seluruh data portal karyawan untuk satu periode hanya dari SQLite internal."""
    period_start, period_end = period_bounds(period)
    period_like = f"{period}-%"

    with db_session() as conn:
        emp_row = conn.execute(
            """
            SELECT e.*, d.code AS department_code, d.name AS department_name, d.cost_center
            FROM employees e
            JOIN departments d ON d.id = e.department_id
            WHERE e.id = ?
            """,
            (employee_id,),
        ).fetchone()
        if not emp_row:
            return None
        emp = dict(emp_row)

        available_periods = _collect_available_periods(conn, employee_id, period)

        att_logs = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM attendance_logs
                WHERE employee_id = ? AND work_date LIKE ?
                ORDER BY work_date DESC, CASE source WHEN 'INTERNAL' THEN 0 ELSE 1 END, id DESC
                """,
                (employee_id, period_like),
            ).fetchall()
        ]

        leave_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM leave_requests
                WHERE employee_id = ?
                ORDER BY CASE status WHEN 'PENDING' THEN 0 ELSE 1 END, id DESC
                """,
                (employee_id,),
            ).fetchall()
        ]

        bonus_cur_row = conn.execute(
            """
            SELECT bi.*, br.batch_code, br.period, br.status AS run_status,
                   br.finance_check_status, br.finance_note, br.verified_at
            FROM bonus_items bi
            JOIN bonus_runs br ON br.id = bi.bonus_run_id
            WHERE bi.employee_id = ? AND br.period = ?
            """,
            (employee_id, period),
        ).fetchone()

        bonus_history = [
            dict(r)
            for r in conn.execute(
                """
                SELECT bi.*, br.batch_code, br.period, br.status AS run_status,
                       br.finance_check_status, br.finance_note
                FROM bonus_items bi
                JOIN bonus_runs br ON br.id = bi.bonus_run_id
                WHERE bi.employee_id = ?
                ORDER BY br.period DESC
                """,
                (employee_id,),
            ).fetchall()
        ]

        payroll_history_rows = conn.execute(
            """
            SELECT pi.*, pr.batch_code, pr.period, pr.status AS batch_status,
                   pr.finance_batch_ref, pr.finance_note
            FROM payroll_items pi
            JOIN payroll_runs pr ON pr.id = pi.payroll_run_id
            WHERE pi.employee_id = ?
            ORDER BY pr.period DESC
            """,
            (employee_id,),
        ).fetchall()

        formal_warnings = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM warning_letters
                WHERE employee_id = ?
                ORDER BY issued_date DESC, id DESC
                """,
                (employee_id,),
            ).fetchall()
        ]

        kpi_warnings = [
            dict(r)
            for r in conn.execute(
                """
                SELECT br.period, br.batch_code, bi.kpi_score, bi.kpi_grade, bi.kpi_followup_note
                FROM bonus_items bi
                JOIN bonus_runs br ON br.id = bi.bonus_run_id
                WHERE bi.employee_id = ?
                  AND (COALESCE(bi.kpi_followup_note, '') != '' OR (bi.kpi_score > 0 AND bi.kpi_score < ?))
                ORDER BY br.period DESC
                """,
                (employee_id, KPI_MIN_SCORE),
            ).fetchall()
        ]

    # 1. Profil ringkas karyawan
    base_salary = int(emp["base_salary"] or 0)
    fixed_allowance = int(emp["fixed_allowance"] or 0)
    profile = {
        "id": emp["id"],
        "employee_code": emp["employee_code"],
        "full_name": emp["full_name"],
        "email": emp["email"],
        "phone": emp["phone"] or "-",
        "department_code": emp["department_code"],
        "department_name": emp["department_name"],
        "cost_center": emp["cost_center"],
        "position_title": emp["position_title"],
        "employment_type": emp["employment_type"],
        "labor_category": emp["labor_category"],
        "integration_role": emp["integration_role"],
        "status": emp["status"],
        "join_date": emp["join_date"],
        "base_salary": base_salary,
        "fixed_allowance": fixed_allowance,
        "total_fixed_salary": base_salary + fixed_allowance,
        "overtime_rate": int(emp["overtime_rate"] or 0),
        "ptkp_status": emp.get("ptkp_status") or "TK/0",
        "npwp": emp.get("npwp") or "-",
        "bpjs_number": emp.get("bpjs_number") or "-",
        "bank_name": emp.get("bank_name") or "-",
        "bank_account": emp.get("bank_account") or "-",
        "leave_quota": int(emp.get("leave_quota") or 0),
    }

    # 2. Ringkasan absensi & lembur (sama seperti logika payroll/report: SCM mengganti manual)
    internal_logs = [r for r in att_logs if r["source"] == "INTERNAL"]
    scm_logs = [r for r in att_logs if r["source"] == "SCM_SYNC" and float(r["overtime_hours"] or 0) > 0]
    manual_ot_logs = [r for r in internal_logs if float(r["overtime_hours"] or 0) > 0]
    counts = {k: 0 for k in ("HADIR", "TERLAMBAT", "IZIN", "SAKIT", "CUTI", "ALPHA")}
    shifts: dict[str, int] = {}
    for r in internal_logs:
        st = str(r["status"] or "HADIR").upper()
        counts[st] = counts.get(st, 0) + 1
        if st in ("HADIR", "TERLAMBAT"):
            sc = str(r.get("shift_code") or "SHIFT_1")
            shifts[sc] = shifts.get(sc, 0) + 1

    active_start = max(period_start, parse_date(emp["join_date"]))
    active_end = min(period_end, date.today())
    if str(emp.get("resign_date") or "").strip():
        active_end = min(active_end, parse_date(emp["resign_date"]))
    workdays = count_working_days(active_start, active_end)
    overtime_rows = scm_logs or manual_ot_logs
    overtime_hours = round(sum(float(r["overtime_hours"] or 0.0) for r in overtime_rows), 2)

    attendance_data = {
        "summary": {
            "workdays": workdays,
            "present_days": counts["HADIR"] + counts["TERLAMBAT"],
            "counts": counts,
            "overtime_hours": overtime_hours,
            "overtime_source": "SCM" if scm_logs else "Absensi",
            "shifts": shifts,
        },
        "logs": att_logs,
    }

    # 3. Cuti & sisa kuota
    used_annual = sum(
        int(lv["days_count"] or 0)
        for lv in leave_rows
        if lv["leave_type"] == "TAHUNAN" and lv["status"] == "APPROVED"
    )
    pending_leaves = sum(1 for lv in leave_rows if lv["status"] == "PENDING")
    leaves_data = {
        "quota_remaining": int(emp.get("leave_quota") or 0),
        "used_annual_days": used_annual,
        "pending_count": pending_leaves,
        "items": leave_rows,
    }

    # 4. Bonus & proyeksi saat gajian
    track = _bonus_track(emp)
    kpi_tiers = [
        {"grade": "A", "range": "90 - 100", "rate_pct": 20.0, "amount": round(base_salary * 0.20), "note": "Kinerja sangat baik"},
        {"grade": "B", "range": "80 - 89", "rate_pct": 10.0, "amount": round(base_salary * 0.10), "note": "Kinerja baik"},
        {"grade": "C", "range": "70 - 79", "rate_pct": 5.0, "amount": round(base_salary * 0.05), "note": "Memenuhi standar"},
        {"grade": "D", "range": f"< {KPI_MIN_SCORE}", "rate_pct": 0.0, "amount": 0, "note": "Wajib tindak lanjut / SP"},
    ]

    if bonus_cur_row:
        b = dict(bonus_cur_row)
        run_status = str(b.get("run_status") or "DRAFT")
        b["is_estimate"] = False
        b["status_label"] = BONUS_STATUS_LABELS.get(run_status, run_status)
        b["attendance_reason"] = _attendance_bonus_note(
            int(b.get("alpha_days") or 0),
            int(b.get("leave_days") or 0),
            int(b.get("present_days") or 0),
        )
        b["payroll_included"] = run_status == "APPLIED_TO_PAYROLL"
        bonus_current = b
    else:
        approved_leave_days = 0
        for lv in leave_rows:
            if lv["status"] != "APPROVED":
                continue
            lv_start = parse_date(lv["start_date"])
            lv_end = parse_date(lv["end_date"])
            if lv_start <= period_end and lv_end >= period_start:
                approved_leave_days += count_working_days(max(period_start, lv_start), min(period_end, lv_end))

        alpha_days = counts["ALPHA"]
        present_days = counts["HADIR"] + counts["TERLAMBAT"]
        leave_days = max(counts["CUTI"] + counts["SAKIT"] + counts["IZIN"], approved_leave_days)
        est_att_bonus = attendance_bonus_amount(alpha_days, leave_days, present_days)
        est_target = ops_target_bonus(overtime_hours) if track == "ops" else 0
        kpi_score = 0
        kpi_grade, kpi_rate = kpi_grade_and_rate(kpi_score)
        bonus_current = {
            "period": period,
            "batch_code": f"EST-{period}",
            "run_status": "ESTIMATE",
            "finance_check_status": "BELUM_CEK",
            "finance_note": "",
            "is_estimate": True,
            "payroll_included": False,
            "kpi_score": kpi_score,
            "kpi_grade": kpi_grade,
            "kpi_rate_pct": kpi_rate,
            "kpi_bonus": 0,
            "kpi_followup_note": "",
            "crm_deals_count": 0,
            "crm_commission_ref": 0,
            "scm_overtime_hours": overtime_hours if track == "ops" else 0.0,
            "target_bonus": est_target,
            "alpha_days": alpha_days,
            "present_days": present_days,
            "leave_days": leave_days,
            "attendance_bonus": est_att_bonus,
            "total_bonus": est_target + est_att_bonus,
            "attendance_reason": _attendance_bonus_note(alpha_days, leave_days, present_days),
            "status_label": "Estimasi lokal — menunggu HR menghitung batch bonus periode ini",
            "note": (
                "Untuk jalur Sales, komisi 1% closing CRM dihitung saat HR menarik data CRM."
                if track == "sales"
                else "Dihitung sementara dari catatan absensi & lembur lokal."
            ),
        }

    for hist in bonus_history:
        hist["status_label"] = BONUS_STATUS_LABELS.get(str(hist.get("run_status") or "DRAFT"), hist.get("run_status"))

    bonus_data = {
        "track": track,
        "kpi_min_score": KPI_MIN_SCORE,
        "attendance_bonus_max": ATTENDANCE_BONUS_AMOUNT,
        "kpi_tiers": kpi_tiers,
        "current": bonus_current,
        "history": bonus_history,
    }

    # 5. Gaji & riwayat slip gaji
    payroll_history = []
    payroll_current = None
    for pr_row in payroll_history_rows:
        item = dict(pr_row)
        item["payslip_available"] = str(item.get("payment_status") or "UNPAID").upper() == "PAID"
        item["total_deductions"] = (
            int(item.get("tax_pph21") or 0)
            + int(item.get("bpjs_deduction") or 0)
            + int(item.get("absent_deduction") or 0)
        )
        payroll_history.append(item)
        if item["period"] == period:
            payroll_current = item

    payroll_data = {
        "fixed_structure": {
            "base_salary": base_salary,
            "fixed_allowance": fixed_allowance,
            "total_fixed": base_salary + fixed_allowance,
            "overtime_rate": int(emp.get("overtime_rate") or 0),
            "ptkp_status": emp.get("ptkp_status") or "TK/0",
            "bank_name": emp.get("bank_name") or "-",
            "bank_account": emp.get("bank_account") or "-",
        },
        "current": payroll_current,
        "history": payroll_history,
    }

    # 6. Surat peringatan & tindak lanjut disipliner
    active_formal = sum(1 for w in formal_warnings if str(w.get("status") or "").upper() == "AKTIF")
    warnings_data = {
        "formal_letters": formal_warnings,
        "kpi_disciplinary_notes": kpi_warnings,
        "active_count": active_formal + len(kpi_warnings),
    }

    return {
        "period": period,
        "available_periods": available_periods,
        "profile": profile,
        "attendance": attendance_data,
        "leaves": leaves_data,
        "bonus": bonus_data,
        "payroll": payroll_data,
        "warnings": warnings_data,
    }
