"""Layanan perhitungan dan pengelolaan penggajian (Payroll Engine) HRM Kelompok 12."""
from datetime import datetime
from typing import Any

from hrm_app.database import db_session
from hrm_app.services.integration_service import fetch_crm_commissions, fetch_scm_overtime
from hrm_app.services.tax_bpjs import calculate_tax_and_bpjs
from hrm_app.services.workdays import count_working_days, parse_date, period_bounds

# Batch yang sudah dikirim ke Keuangan / dibayar tidak boleh dihitung ulang.
LOCKED_PAYROLL_STATUSES = ("SENT_TO_FINANCE", "PARTIAL_PAID", "PAID")

SHIFT_ALLOWANCE_RATES = {
    "SHIFT_1": 0,
    "SHIFT_2": 35_000,
    "SHIFT_3": 60_000,
}


def generate_payroll(period: str, sync_external: bool = True) -> dict[str, Any]:
    """Menyusun atau menghitung ulang batch payroll periode YYYY-MM beserta sinkronisasi CRM & SCM."""
    sync_summary: dict[str, Any] = {"crm": None, "scm": None}
    crm_comm_map: dict[str, dict[str, int]] = {}

    if sync_external:
        crm_res = fetch_crm_commissions(period)
        sync_summary["crm"] = crm_res
        if crm_res.get("success"):
            crm_comm_map = crm_res.get("commissions", {})

        scm_res = fetch_scm_overtime(period)
        sync_summary["scm"] = scm_res

    batch_code = f"PAY-{period}"
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    period_like = f"{period}-%"

    with db_session() as conn:
        existing_run = conn.execute(
            "SELECT * FROM payroll_runs WHERE period = ?", (period,),
        ).fetchone()
        if existing_run and existing_run["status"] in LOCKED_PAYROLL_STATUSES:
            raise ValueError(
                f"Payroll periode {period} sudah berstatus {existing_run['status']} dan terkunci."
            )

        verified_bonus = conn.execute(
            "SELECT * FROM bonus_runs WHERE period = ? AND status IN ('VERIFIED_FINANCE', 'APPLIED_TO_PAYROLL')",
            (period,),
        ).fetchone()
        bonus_map: dict[int, dict[str, Any]] = {}
        if verified_bonus:
            for b_row in conn.execute(
                "SELECT * FROM bonus_items WHERE bonus_run_id = ?",
                (verified_bonus["id"],),
            ).fetchall():
                bonus_map[int(b_row["employee_id"])] = dict(b_row)

        period_start, period_end = period_bounds(period)
        month_workdays = count_working_days(period_start, period_end)
        # Karyawan aktif + karyawan yang keluar di tengah periode ini (dibayar prorata).
        # Karyawan dengan tanggal masuk setelah periode berakhir belum ikut payroll.
        employees = conn.execute(
            """
            SELECT e.*, d.name AS department_name
            FROM employees e
            JOIN departments d ON d.id = e.department_id
            WHERE (e.status != 'NONAKTIF' OR (COALESCE(e.resign_date, '') != '' AND e.resign_date >= ?))
              AND e.join_date <= ?
            ORDER BY e.employee_code
            """,
            (period_start.isoformat(), period_end.isoformat()),
        ).fetchall()

        if existing_run:
            run_id = existing_run["id"]
            conn.execute("DELETE FROM payroll_items WHERE payroll_run_id = ?", (run_id,))
        else:
            cur = conn.execute(
                """
                INSERT INTO payroll_runs (batch_code, period, total_employees, total_gross, total_deductions, total_net, status, created_at, updated_at)
                VALUES (?, ?, 0, 0, 0, 0, 'DRAFT', ?, ?)
                """,
                (batch_code, period, now, now),
            )
            run_id = int(cur.lastrowid)

        counted_employees = 0
        total_gross = 0
        total_deductions = 0
        total_net = 0

        for emp in employees:
            # Prorata: masuk / keluar di tengah bulan dibayar sesuai hari kerja aktif.
            full_base = int(emp["base_salary"])
            full_allowance = int(emp["fixed_allowance"])
            active_start = max(period_start, parse_date(emp["join_date"]))
            active_end = period_end
            resign_raw = str(emp["resign_date"] or "").strip()
            if resign_raw:
                active_end = min(period_end, parse_date(resign_raw))
            active_days = count_working_days(active_start, active_end)
            if active_days <= 0:
                continue

            att = conn.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN source = 'INTERNAL' THEN overtime_hours ELSE 0 END), 0) AS internal_ot,
                    COALESCE(SUM(CASE WHEN source = 'SCM_SYNC' THEN overtime_hours ELSE 0 END), 0) AS scm_ot,
                    COALESCE(SUM(CASE WHEN source = 'INTERNAL' AND status = 'ALPHA' THEN 1 ELSE 0 END), 0) AS alpha_days,
                    COALESCE(SUM(CASE WHEN source = 'INTERNAL' AND status IN ('HADIR', 'TERLAMBAT') AND shift_code = 'SHIFT_2' THEN 1 ELSE 0 END), 0) AS shift2_days,
                    COALESCE(SUM(CASE WHEN source = 'INTERNAL' AND status IN ('HADIR', 'TERLAMBAT') AND shift_code = 'SHIFT_3' THEN 1 ELSE 0 END), 0) AS shift3_days
                FROM attendance_logs
                WHERE employee_id = ? AND work_date LIKE ?
                """,
                (emp["id"], period_like),
            ).fetchone()

            internal_ot_hours = float(att["internal_ot"] or 0.0)
            scm_ot_hours = float(att["scm_ot"] or 0.0)
            # Cegah lembur terhitung ganda: bila SCM mengirim data lembur untuk karyawan ini,
            # data SCM yang dipakai dan catatan lembur manual (INTERNAL) diabaikan.
            ot_hours = scm_ot_hours if scm_ot_hours > 0 else internal_ot_hours
            alpha_days = int(att["alpha_days"] or 0)
            shift2_days = int(att["shift2_days"] or 0)
            shift3_days = int(att["shift3_days"] or 0)

            prorate = 1.0 if active_days >= month_workdays else (active_days / month_workdays if month_workdays else 0.0)
            base_sal = round(full_base * prorate)
            allowance = round(full_allowance * prorate)
            labor_cat = str(emp["labor_category"] or "INDIRECT_LABOR")
            shift_allowance = (
                0
                if labor_cat == "COMMERCIAL_SALES"
                else (
                    shift2_days * SHIFT_ALLOWANCE_RATES["SHIFT_2"]
                    + shift3_days * SHIFT_ALLOWANCE_RATES["SHIFT_3"]
                )
            )
            ot_pay = round(ot_hours * int(emp["overtime_rate"]))

            if emp["integration_role"] == "CRM_SALES":
                crm_info = crm_comm_map.get(emp["employee_code"], {"commission": 0, "deals_count": 0})
            else:
                crm_info = {"commission": 0, "deals_count": 0}
            crm_comm = int(crm_info["commission"])
            crm_deals = int(crm_info["deals_count"])

            bonus_row = bonus_map.get(int(emp["id"]))
            if (
                bonus_row
                and (labor_cat == "COMMERCIAL_SALES" or emp["integration_role"] == "CRM_SALES")
                and int(bonus_row.get("target_bonus") or 0) > 0
            ):
                if crm_comm <= 0:
                    crm_comm = int(bonus_row["target_bonus"])
                    crm_deals = max(crm_deals, int(bonus_row.get("crm_deals_count") or 0))
                other_bonus = max(0, int(bonus_row["total_bonus"]) - int(bonus_row["target_bonus"]))
            else:
                other_bonus = int(bonus_row["total_bonus"]) if bonus_row else 0

            absent_ded = alpha_days * round(full_base / 22)
            gross = base_sal + allowance + shift_allowance + ot_pay + crm_comm + other_bonus
            emp_ptkp = str(emp["ptkp_status"] or "TK/0") if "ptkp_status" in emp.keys() else "TK/0"
            tb = calculate_tax_and_bpjs(
                bpjs_wage_base=base_sal + allowance,
                cash_gross=gross,
                ptkp_status=emp_ptkp,
                labor_category=labor_cat,
            )
            tax = tb["tax_pph21"]
            bpjs = tb["bpjs_deduction"]
            total_ded = tax + bpjs + absent_ded
            net = max(0, gross - total_ded)

            notes = []
            if prorate < 1.0:
                reason_parts = []
                if active_start > period_start:
                    reason_parts.append(f"masuk {active_start.isoformat()}")
                if resign_raw and active_end < period_end:
                    reason_parts.append(f"keluar {active_end.isoformat()}")
                notes.append(f"Prorata {active_days}/{month_workdays} hari kerja ({', '.join(reason_parts)})")
            if scm_ot_hours > 0 and internal_ot_hours > 0:
                notes.append(f"Lembur internal {internal_ot_hours:g} jam diabaikan (pakai data SCM)")
            if crm_comm > 0:
                notes.append(f"Komisi CRM ({crm_deals} deal)")
            if scm_ot_hours > 0:
                notes.append(f"Lembur SCM {scm_ot_hours:g} jam")
            if shift_allowance > 0:
                s_parts = []
                if shift2_days > 0:
                    s_parts.append(f"S2: {shift2_days} hr")
                if shift3_days > 0:
                    s_parts.append(f"S3: {shift3_days} hr")
                notes.append(f"Tunjangan Shift ({', '.join(s_parts)})")
            if other_bonus > 0 and bonus_row:
                notes.append(f"Bonus Terverifikasi (KPI {bonus_row['kpi_grade']}/Target/Hadir)")
            if alpha_days > 0:
                notes.append(f"Potongan Alpha {alpha_days} hari")
            notes.append(f"PPh21 TER {tb['ter_category']} ({tb['ter_rate_pct']:g}%)")

            conn.execute(
                """
                INSERT INTO payroll_items (
                    payroll_run_id, employee_id, base_salary, fixed_allowance, shift_allowance,
                    overtime_hours, overtime_pay, crm_commission, crm_deals_count,
                    other_bonus, tax_pph21, bpjs_deduction, absent_deduction,
                    gross_salary, net_salary,
                    ptkp_status, ter_category, ter_rate_pct, taxable_gross,
                    bpjs_kes_emp, bpjs_jht_emp, bpjs_jp_emp,
                    bpjs_kes_comp, bpjs_jht_comp, bpjs_jp_comp, bpjs_jkk_comp, bpjs_jkm_comp, bpjs_company_total,
                    prorate_factor, payment_status, payment_note, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'UNPAID', '', ?)
                """,
                (
                    run_id, emp["id"], base_sal, allowance, shift_allowance, ot_hours, ot_pay,
                    crm_comm, crm_deals, other_bonus, tax, bpjs, absent_ded, gross, net,
                    tb["ptkp_status"], tb["ter_category"], tb["ter_rate_pct"], tb["taxable_gross"],
                    tb["bpjs_kes_emp"], tb["bpjs_jht_emp"], tb["bpjs_jp_emp"],
                    tb["bpjs_kes_comp"], tb["bpjs_jht_comp"], tb["bpjs_jp_comp"],
                    tb["bpjs_jkk_comp"], tb["bpjs_jkm_comp"], tb["bpjs_company_total"],
                    round(prorate, 4), ", ".join(notes),
                ),
            )

            counted_employees += 1
            total_gross += gross
            total_deductions += total_ded
            total_net += net

        conn.execute(
            """
            UPDATE payroll_runs
            SET total_employees = ?, total_gross = ?, total_deductions = ?, total_net = ?, status = 'FINAL', updated_at = ?
            WHERE id = ?
            """,
            (counted_employees, total_gross, total_deductions, total_net, now, run_id),
        )
        if verified_bonus:
            conn.execute(
                "UPDATE bonus_runs SET status = 'APPLIED_TO_PAYROLL', updated_at = ? WHERE id = ?",
                (now, verified_bonus["id"]),
            )

    return {
        "payroll_run": get_payroll_run(period),
        "sync_summary": sync_summary,
    }


def get_payroll_run(period: str) -> dict[str, Any] | None:
    """Mengambil header batch payroll beserta daftar rincian item per karyawan."""
    with db_session() as conn:
        run = conn.execute(
            "SELECT * FROM payroll_runs WHERE period = ? OR batch_code = ?",
            (period, period),
        ).fetchone()
        if not run:
            return None
        items = conn.execute(
            """
            SELECT pi.*, e.employee_code, e.full_name, e.position_title,
                   e.bank_name, e.bank_account, e.integration_role, e.labor_category,
                   e.npwp, e.bpjs_number,
                   d.code AS department_code, d.name AS department_name, d.cost_center
            FROM payroll_items pi
            JOIN employees e ON e.id = pi.employee_id
            JOIN departments d ON d.id = e.department_id
            WHERE pi.payroll_run_id = ?
            ORDER BY e.employee_code
            """,
            (run["id"],),
        ).fetchall()
    result = dict(run)
    result["items"] = [dict(r) for r in items]
    return result


def list_payroll_runs() -> list[dict[str, Any]]:
    """Menampilkan daftar seluruh batch payroll yang pernah dibuat."""
    with db_session() as conn:
        rows = conn.execute("SELECT * FROM payroll_runs ORDER BY period DESC").fetchall()
    return [dict(r) for r in rows]


def get_payslip_item(item_id: int) -> dict[str, Any] | None:
    """Mengambil data slip gaji tunggal per item payroll."""
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT pi.*, pr.batch_code, pr.period, pr.status AS batch_status, pr.finance_batch_ref,
                   e.employee_code, e.full_name, e.email, e.position_title, e.employment_type, e.labor_category,
                   e.npwp, e.bpjs_number,
                   e.bank_name, e.bank_account, d.code AS department_code, d.name AS department_name, d.cost_center
            FROM payroll_items pi
            JOIN payroll_runs pr ON pr.id = pi.payroll_run_id
            JOIN employees e ON e.id = pi.employee_id
            JOIN departments d ON d.id = e.department_id
            WHERE pi.id = ?
            """,
            (item_id,),
        ).fetchone()
    return dict(row) if row else None
