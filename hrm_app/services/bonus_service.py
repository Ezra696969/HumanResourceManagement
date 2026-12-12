"""Layanan perhitungan Sistem Bonus (Opsi 1-3) dan verifikasi anggaran Keuangan HRM Kelompok 12."""
import json
from datetime import datetime
from typing import Any

from hrm_app.database import db_session
from hrm_app.services.integration_service import (
    _get_partner,
    _map_cost_center,
    _request_partner_url,
    check_budget_remaining_from_finance,
    fetch_crm_commissions,
    fetch_scm_overtime,
)

ATTENDANCE_BONUS_AMOUNT = 500_000


def kpi_grade_and_rate(score: int) -> tuple[str, float]:
    """Menentukan grade KPI (A/B/C/D) dan persentase bonus terhadap gaji pokok (Opsi 1)."""
    if score >= 90:
        return "A", 20.0
    if score >= 80:
        return "B", 10.0
    if score >= 70:
        return "C", 5.0
    return "D", 0.0


def sales_target_bonus(deals: int) -> int:
    """Menghitung bonus target penjualan berdasarkan jumlah deal dari CRM (Opsi 2)."""
    if deals >= 10:
        return 2_500_000
    if deals >= 5:
        return 1_500_000
    if deals >= 1:
        return 750_000
    return 0


def ops_target_bonus(ot_hours: float) -> int:
    """Menghitung insentif produktivitas operasional berdasarkan jam lembur SCM/produksi (Opsi 2)."""
    if ot_hours >= 10:
        return 1_500_000
    if ot_hours >= 5:
        return 1_000_000
    if ot_hours > 0:
        return 500_000
    return 0


def attendance_bonus_amount(alpha_days: int) -> int:
    """Menghitung bonus kehadiran/kerajinan pabrik jika 0 Alpha (Opsi 3)."""
    return ATTENDANCE_BONUS_AMOUNT if alpha_days == 0 else 0


def _build_bonus_note(
    kpi_grade: str,
    kpi_rate_pct: float,
    integration_role: str,
    labor_category: str,
    crm_deals: int,
    ot_hours: float,
    target_bonus: int,
    alpha_days: int,
    ot_from_scm: bool = True,
) -> str:
    """Menyusun catatan ringkas komponen bonus per karyawan sesuai 3 jalur manufaktur."""
    parts = [f"KPI {kpi_grade} ({kpi_rate_pct:g}%)"]
    if target_bonus > 0:
        if labor_category == "COMMERCIAL_SALES" or integration_role == "CRM_SALES":
            parts.append(f"Target Sales CRM ({crm_deals} deal)")
        elif labor_category == "DIRECT_LABOR" or integration_role == "SCM_OPS":
            prefix = "Target Ops SCM" if ot_from_scm else "Produktivitas Lembur"
            parts.append(f"{prefix} ({ot_hours:g} jam)")
    if alpha_days == 0:
        parts.append("Kehadiran Penuh")
    else:
        parts.append(f"Alpha {alpha_days} hari (Bonus Hadir Hangus)")
    return ", ".join(parts)


def _check_bonus_locked(conn, period: str) -> None:
    """Mencegah perubahan bonus jika sudah diterapkan ke batch payroll yang terkirim/lunas."""
    existing_bonus = conn.execute(
        "SELECT status FROM bonus_runs WHERE period = ?", (period,),
    ).fetchone()
    existing_payroll = conn.execute(
        "SELECT status FROM payroll_runs WHERE period = ?", (period,),
    ).fetchone()
    if (
        existing_bonus
        and existing_bonus["status"] == "APPLIED_TO_PAYROLL"
        and existing_payroll
        and existing_payroll["status"] in ("SENT_TO_FINANCE", "PAID")
    ):
        raise ValueError(
            f"Bonus periode {period} sudah diterapkan ke payroll berstatus {existing_payroll['status']} dan terkunci."
        )


def get_bonus_run(period: str) -> dict[str, Any] | None:
    """Mengambil header batch bonus beserta rincian per karyawan dan detail verifikasi Keuangan."""
    with db_session() as conn:
        run = conn.execute(
            "SELECT * FROM bonus_runs WHERE period = ? OR batch_code = ?",
            (period, period),
        ).fetchone()
        if not run:
            return None
        items = conn.execute(
            """
            SELECT bi.*, e.employee_code, e.full_name, e.position_title,
                   e.base_salary, e.integration_role, e.labor_category,
                   d.code AS department_code, d.name AS department_name, d.cost_center
            FROM bonus_items bi
            JOIN employees e ON e.id = bi.employee_id
            JOIN departments d ON d.id = e.department_id
            WHERE bi.bonus_run_id = ?
            ORDER BY e.employee_code
            """,
            (run["id"],),
        ).fetchall()
    result = dict(run)
    try:
        result["finance_check_detail"] = json.loads(result.get("finance_check_detail_json") or "{}")
    except ValueError:
        result["finance_check_detail"] = {}
    item_dicts = [dict(r) for r in items]
    cat_totals = {
        cat: {"labor_category": cat, "employee_count": 0, "total_bonus": 0}
        for cat in ("DIRECT_LABOR", "INDIRECT_LABOR", "COMMERCIAL_SALES")
    }
    for it in item_dicts:
        cat = str(it.get("labor_category") or "INDIRECT_LABOR")
        bucket = cat_totals.setdefault(cat, {"labor_category": cat, "employee_count": 0, "total_bonus": 0})
        bucket["employee_count"] += 1
        bucket["total_bonus"] += int(it.get("total_bonus") or 0)
    result["labor_category_summary"] = list(cat_totals.values())
    result["items"] = item_dicts
    return result


def list_bonus_runs() -> list[dict[str, Any]]:
    """Menampilkan daftar seluruh batch bonus yang pernah dibuat."""
    with db_session() as conn:
        rows = conn.execute("SELECT * FROM bonus_runs ORDER BY period DESC").fetchall()
    return [dict(r) for r in rows]


def generate_bonus_run(period: str, sync_external: bool = True) -> dict[str, Any]:
    """Menghitung batch bonus (Opsi 1-3) dengan sinkronisasi opsional CRM & SCM."""
    sync_summary: dict[str, Any] = {"crm": None, "scm": None}
    crm_comm_map: dict[str, dict[str, int]] = {}

    if sync_external:
        crm_res = fetch_crm_commissions(period)
        sync_summary["crm"] = crm_res
        if crm_res.get("success"):
            crm_comm_map = crm_res.get("commissions", {})

        scm_res = fetch_scm_overtime(period)
        sync_summary["scm"] = scm_res

    batch_code = f"BON-{period}"
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    period_like = f"{period}-%"

    with db_session() as conn:
        _check_bonus_locked(conn, period)

        existing_run = conn.execute(
            "SELECT * FROM bonus_runs WHERE period = ?", (period,),
        ).fetchone()

        prev_kpi_map: dict[int, int] = {}
        if existing_run:
            for row in conn.execute(
                "SELECT employee_id, kpi_score FROM bonus_items WHERE bonus_run_id = ?",
                (existing_run["id"],),
            ).fetchall():
                prev_kpi_map[int(row["employee_id"])] = int(row["kpi_score"])

        employees = conn.execute(
            """
            SELECT e.*, d.code AS department_code, d.name AS department_name, d.cost_center
            FROM employees e
            JOIN departments d ON d.id = e.department_id
            WHERE e.status != 'NONAKTIF'
            ORDER BY e.employee_code
            """
        ).fetchall()

        if existing_run:
            run_id = int(existing_run["id"])
            conn.execute("DELETE FROM bonus_items WHERE bonus_run_id = ?", (run_id,))
        else:
            cur = conn.execute(
                """
                INSERT INTO bonus_runs (
                    batch_code, period, total_employees, total_kpi_bonus, total_target_bonus,
                    total_attendance_bonus, total_bonus, status, finance_check_status,
                    finance_remaining_total, finance_check_detail_json, finance_note,
                    verified_at, created_at, updated_at
                ) VALUES (?, ?, 0, 0, 0, 0, 0, 'DRAFT', 'BELUM_CEK', 0, '{}', '', '', ?, ?)
                """,
                (batch_code, period, now, now),
            )
            run_id = int(cur.lastrowid)

        tot_kpi = 0
        tot_target = 0
        tot_att = 0
        tot_all = 0

        for emp in employees:
            emp_id = int(emp["id"])
            att = conn.execute(
                """
                SELECT
                    COALESCE(SUM(overtime_hours), 0) AS total_ot,
                    COALESCE(SUM(CASE WHEN source = 'SCM_SYNC' THEN overtime_hours ELSE 0 END), 0) AS scm_ot,
                    COALESCE(SUM(CASE WHEN status = 'ALPHA' THEN 1 ELSE 0 END), 0) AS alpha_days,
                    COALESCE(SUM(CASE WHEN status IN ('HADIR', 'TERLAMBAT') THEN 1 ELSE 0 END), 0) AS present_days
                FROM attendance_logs
                WHERE employee_id = ? AND work_date LIKE ?
                """,
                (emp_id, period_like),
            ).fetchone()

            total_ot = float(att["total_ot"] or 0.0)
            scm_ot = float(att["scm_ot"] or 0.0)
            alpha_days = int(att["alpha_days"] or 0)
            present_days = int(att["present_days"] or 0)

            base_sal = int(emp["base_salary"])
            kpi_score = prev_kpi_map.get(emp_id, 80)
            kpi_grade, kpi_rate = kpi_grade_and_rate(kpi_score)
            kpi_bonus = round(base_sal * kpi_rate / 100.0)

            role = emp["integration_role"]
            labor_cat = str(emp["labor_category"] or "INDIRECT_LABOR")
            crm_deals = 0
            crm_comm_ref = 0
            effective_ot = scm_ot if scm_ot > 0 else total_ot
            if labor_cat == "COMMERCIAL_SALES" or role == "CRM_SALES":
                crm_info = crm_comm_map.get(emp["employee_code"], {"commission": 0, "deals_count": 0})
                crm_deals = int(crm_info.get("deals_count", 0) or 0)
                crm_comm_ref = int(crm_info.get("commission", 0) or 0)
                target_bonus = sales_target_bonus(crm_deals)
                effective_scm_hours = 0.0
            elif labor_cat == "DIRECT_LABOR" or (labor_cat == "INDIRECT_LABOR" and role == "SCM_OPS"):
                target_bonus = ops_target_bonus(effective_ot)
                effective_scm_hours = effective_ot
            else:
                target_bonus = 0
                effective_scm_hours = 0.0

            att_bonus = attendance_bonus_amount(alpha_days)
            emp_total = kpi_bonus + target_bonus + att_bonus

            note = _build_bonus_note(
                kpi_grade=kpi_grade,
                kpi_rate_pct=kpi_rate,
                integration_role=role,
                labor_category=labor_cat,
                crm_deals=crm_deals,
                ot_hours=effective_scm_hours,
                target_bonus=target_bonus,
                alpha_days=alpha_days,
                ot_from_scm=(scm_ot > 0),
            )

            conn.execute(
                """
                INSERT INTO bonus_items (
                    bonus_run_id, employee_id, kpi_score, kpi_grade, kpi_rate_pct, kpi_bonus,
                    crm_deals_count, crm_commission_ref, scm_overtime_hours, target_bonus,
                    alpha_days, present_days, attendance_bonus, total_bonus, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id, emp_id, kpi_score, kpi_grade, kpi_rate, kpi_bonus,
                    crm_deals, crm_comm_ref, effective_scm_hours, target_bonus,
                    alpha_days, present_days, att_bonus, emp_total, note,
                ),
            )

            tot_kpi += kpi_bonus
            tot_target += target_bonus
            tot_att += att_bonus
            tot_all += emp_total

        conn.execute(
            """
            UPDATE bonus_runs
            SET total_employees = ?, total_kpi_bonus = ?, total_target_bonus = ?,
                total_attendance_bonus = ?, total_bonus = ?,
                status = 'DRAFT', finance_check_status = 'BELUM_CEK',
                finance_remaining_total = 0, finance_check_detail_json = '{}',
                finance_note = 'Draft dihitung — klik Verifikasi Anggaran Keuangan sebelum diterapkan ke Payroll.',
                verified_at = '', updated_at = ?
            WHERE id = ?
            """,
            (len(employees), tot_kpi, tot_target, tot_att, tot_all, now, run_id),
        )

    return {
        "bonus_run": get_bonus_run(period),
        "sync_summary": sync_summary,
    }


def update_bonus_item_kpi(period: str, item_id: int, kpi_score: int) -> dict[str, Any]:
    """Memperbarui nilai KPI seorang karyawan dan mereset status verifikasi Keuangan batch terkait."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db_session() as conn:
        run = conn.execute("SELECT * FROM bonus_runs WHERE period = ?", (period,)).fetchone()
        if not run:
            raise LookupError(f"Batch bonus periode {period} belum dibuat.")
        _check_bonus_locked(conn, period)

        item = conn.execute(
            """
            SELECT bi.*, e.base_salary, e.integration_role, e.labor_category
            FROM bonus_items bi
            JOIN employees e ON e.id = bi.employee_id
            WHERE bi.id = ? AND bi.bonus_run_id = ?
            """,
            (item_id, run["id"]),
        ).fetchone()
        if not item:
            raise LookupError("Item bonus karyawan tidak ditemukan.")

        kpi_grade, kpi_rate = kpi_grade_and_rate(kpi_score)
        kpi_bonus = round(int(item["base_salary"]) * kpi_rate / 100.0)
        total_bonus = kpi_bonus + int(item["target_bonus"]) + int(item["attendance_bonus"])
        note = _build_bonus_note(
            kpi_grade=kpi_grade,
            kpi_rate_pct=kpi_rate,
            integration_role=item["integration_role"],
            labor_category=str(item["labor_category"] or "INDIRECT_LABOR"),
            crm_deals=int(item["crm_deals_count"]),
            ot_hours=float(item["scm_overtime_hours"]),
            target_bonus=int(item["target_bonus"]),
            alpha_days=int(item["alpha_days"]),
            ot_from_scm=True,
        )

        conn.execute(
            """
            UPDATE bonus_items
            SET kpi_score = ?, kpi_grade = ?, kpi_rate_pct = ?, kpi_bonus = ?,
                total_bonus = ?, note = ?
            WHERE id = ?
            """,
            (kpi_score, kpi_grade, kpi_rate, kpi_bonus, total_bonus, note, item_id),
        )

        sums = conn.execute(
            """
            SELECT
                COALESCE(SUM(kpi_bonus), 0) AS s_kpi,
                COALESCE(SUM(target_bonus), 0) AS s_target,
                COALESCE(SUM(attendance_bonus), 0) AS s_att,
                COALESCE(SUM(total_bonus), 0) AS s_all
            FROM bonus_items WHERE bonus_run_id = ?
            """,
            (run["id"],),
        ).fetchone()

        conn.execute(
            """
            UPDATE bonus_runs
            SET total_kpi_bonus = ?, total_target_bonus = ?, total_attendance_bonus = ?, total_bonus = ?,
                status = 'DRAFT', finance_check_status = 'BELUM_CEK',
                finance_remaining_total = 0, finance_check_detail_json = '{}',
                finance_note = 'Nilai KPI diperbarui — perlu verifikasi ulang anggaran ke Keuangan.',
                verified_at = '', updated_at = ?
            WHERE id = ?
            """,
            (sums["s_kpi"], sums["s_target"], sums["s_att"], sums["s_all"], now, run["id"]),
        )

    return get_bonus_run(period)  # type: ignore[return-value]


def verify_bonus_with_finance(period: str) -> dict[str, Any]:
    """Memverifikasi kecukupan anggaran bonus ke Sistem Keuangan (Kel. 2) per cost center."""
    run = get_bonus_run(period)
    if not run:
        raise LookupError(f"Batch bonus periode {period} belum dibuat.")
    items = run.get("items") or []
    if not items:
        raise ValueError(f"Batch bonus periode {period} belum memiliki item karyawan.")

    partner = _get_partner("keuangan")
    fmap = partner["field_mapping"]

    cc_groups: dict[str, dict[str, Any]] = {}
    for it in items:
        hrm_cc = str(it.get("cost_center") or "CC-100")
        mapped_cc = _map_cost_center(hrm_cc, fmap)
        grp = cc_groups.setdefault(
            mapped_cc,
            {"finance_cost_center": mapped_cc, "hrm_cost_centers": set(), "employee_count": 0, "needed_minor": 0},
        )
        grp["hrm_cost_centers"].add(hrm_cc)
        grp["employee_count"] += 1
        grp["needed_minor"] += int(it["total_bonus"])

    cc_results: list[dict[str, Any]] = []
    connection_errors = 0

    for mapped_cc, grp in sorted(cc_groups.items()):
        res = check_budget_remaining_from_finance(mapped_cc, period)
        ok = bool(res.get("success"))
        code = int(res.get("status_code") or 503)
        needed = int(grp["needed_minor"])

        if not ok and code == 503:
            connection_errors += 1

        if ok:
            data = res.get("data") or {}
            remaining = int(data.get("remaining_minor", data.get("remaining", 0)) or 0)
            sufficient = remaining >= needed
            cc_status = "CUKUP" if sufficient else "KURANG"
            err_msg = ""
        elif code == 404:
            remaining = 0
            sufficient = False
            cc_status = "TIDAK_DITEMUKAN"
            err_msg = f"Budget {mapped_cc} periode {period} tidak ditemukan"
        else:
            remaining = 0
            sufficient = False
            cc_status = f"HTTP_{code}"
            err_msg = str((res.get("error") or {}).get("error") or res.get("error") or "")

        cc_results.append({
            "finance_cost_center": mapped_cc,
            "hrm_cost_centers": sorted(grp["hrm_cost_centers"]),
            "employee_count": grp["employee_count"],
            "needed_minor": needed,
            "remaining_minor": remaining,
            "difference_minor": remaining - needed,
            "sufficient": sufficient,
            "status": cc_status,
            "status_code": code,
            "error_message": err_msg,
        })

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    if connection_errors == len(cc_groups) and len(cc_groups) > 0:
        err_detail = {
            "checked_at": now,
            "period": period,
            "cost_centers": cc_results,
            "error": "Server Keuangan OFFLINE (HTTP 503)",
        }
        err_note = "Gagal menghubungi server Keuangan (OFFLINE). Pastikan server/ngrok Keuangan aktif."
        with db_session() as conn:
            conn.execute(
                """
                UPDATE bonus_runs
                SET finance_check_status = 'ERROR', finance_check_detail_json = ?,
                    finance_note = ?, updated_at = ?
                WHERE id = ?
                """,
                (json.dumps(err_detail, ensure_ascii=False), err_note, now, run["id"]),
            )
        return {
            "success": False,
            "status_code": 502,
            "error": err_note,
            "bonus_run": get_bonus_run(period),
        }

    # Cek ringkasan dashboard Keuangan secara opsional (abaikan jika tidak tersedia)
    dash_summary: dict[str, Any] = {}
    dash_url = f"{partner['base_url'].rstrip('/')}/v1/dashboard"
    dash_ok, _, dash_data = _request_partner_url(
        partner=partner, method="GET", url=dash_url, params={"period": period},
    )
    if dash_ok and isinstance(dash_data, dict):
        summary_obj = dash_data.get("summary") if isinstance(dash_data.get("summary"), dict) else dash_data
        if "cash_minor" in summary_obj or "budget_remaining_minor" in summary_obj:
            dash_summary = {
                "cash_minor": int(summary_obj.get("cash_minor", 0) or 0),
                "dashboard_budget_remaining_minor": int(summary_obj.get("budget_remaining_minor", 0) or 0),
            }

    all_ok = all(c["sufficient"] for c in cc_results)
    total_remaining = sum(int(c["remaining_minor"]) for c in cc_results)
    total_needed = int(run["total_bonus"])

    if all_ok:
        fin_check_status = "APPROVED"
        new_status = "VERIFIED_FINANCE"
        fin_note = (
            f"Lolos verifikasi Keuangan ({len(cc_results)} cost center mencukupi, "
            f"total sisa anggaran Rp {total_remaining:,} vs kebutuhan Rp {total_needed:,}). "
            "Siap diterapkan ke Payroll."
        ).replace(",", ".")
    else:
        fin_check_status = "INSUFFICIENT"
        new_status = "BUDGET_INSUFFICIENT"
        bad_list = ", ".join(f"{c['finance_cost_center']} ({c['status']})" for c in cc_results if not c["sufficient"])
        fin_note = f"Anggaran Keuangan belum mencukupi / tidak ditemukan untuk: {bad_list}."

    detail_obj = {
        "checked_at": now,
        "period": period,
        "total_needed_minor": total_needed,
        "total_remaining_minor": total_remaining,
        "cost_centers": cc_results,
        **dash_summary,
    }

    with db_session() as conn:
        conn.execute(
            """
            UPDATE bonus_runs
            SET status = ?, finance_check_status = ?, finance_remaining_total = ?,
                finance_check_detail_json = ?, finance_note = ?, verified_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                new_status,
                fin_check_status,
                total_remaining,
                json.dumps(detail_obj, ensure_ascii=False),
                fin_note,
                now,
                now,
                run["id"],
            ),
        )

    return {
        "success": True,
        "approved": all_ok,
        "status_code": 200,
        "bonus_run": get_bonus_run(period),
    }
