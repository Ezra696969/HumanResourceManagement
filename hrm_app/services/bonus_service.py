"""Layanan perhitungan Sistem Bonus (Opsi 1-3) dan persetujuan anggaran Keuangan HRM Kelompok 12."""
import json
import sqlite3
from datetime import datetime
from typing import Any

from hrm_app.database import db_session
from hrm_app.services.integration_service import (
    _call_partner,
    _get_partner,
    _map_cost_center,
    fetch_crm_commissions,
    fetch_scm_overtime,
)
from hrm_app.services.workdays import count_working_days, parse_date, period_bounds

ATTENDANCE_BONUS_AMOUNT = 500_000
# Nilai KPI minimal. Di bawah ini wajib ada catatan tindak lanjut sebelum minta persetujuan Keuangan.
KPI_MIN_SCORE = 70
LOCKED_PAYROLL_STATUSES = ("SENT_TO_FINANCE", "PARTIAL_PAID", "PAID")


def kpi_grade_and_rate(score: int) -> tuple[str, float]:
    """Grade KPI (A/B/C/D) dan persentase bonus terhadap gaji pokok (Opsi 1). Skor 0 = belum dinilai."""
    if score <= 0:
        return "-", 0.0
    if score >= 90:
        return "A", 20.0
    if score >= 80:
        return "B", 10.0
    if score >= KPI_MIN_SCORE:
        return "C", 5.0
    return "D", 0.0


def kpi_needs_followup(score: int) -> bool:
    """KPI sudah dinilai tetapi di bawah nilai minimal."""
    return 0 < int(score or 0) < KPI_MIN_SCORE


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


def attendance_bonus_amount(alpha_days: int, leave_days: int = 0, present_days: int = 1) -> int:
    """Bonus kehadiran (Opsi 3): hanya bila 0 Alpha, tidak sedang cuti/sakit/izin, dan benar-benar hadir."""
    if alpha_days > 0 or leave_days > 0 or present_days <= 0:
        return 0
    return ATTENDANCE_BONUS_AMOUNT


def _attendance_bonus_reason(alpha_days: int, leave_days: int, present_days: int) -> str:
    if alpha_days > 0:
        return f"Alpha {alpha_days} hari (Bonus Hadir Hangus)"
    if leave_days > 0:
        return f"Cuti/Sakit {leave_days} hari (Bonus Hadir Tidak Berlaku)"
    if present_days <= 0:
        return "Belum ada catatan hadir (Bonus Hadir Tidak Berlaku)"
    return "Kehadiran Penuh"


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
    leave_days: int = 0,
    present_days: int = 1,
) -> str:
    """Menyusun catatan ringkas komponen bonus per karyawan sesuai 3 jalur manufaktur."""
    parts = ["KPI belum dinilai" if kpi_grade == "-" else f"KPI {kpi_grade} ({kpi_rate_pct:g}%)"]
    if target_bonus > 0:
        if labor_category == "COMMERCIAL_SALES" or integration_role == "CRM_SALES":
            parts.append(f"Target Sales CRM ({crm_deals} deal)")
        elif labor_category == "DIRECT_LABOR" or integration_role == "SCM_OPS":
            prefix = "Target Ops SCM" if ot_from_scm else "Produktivitas Lembur"
            parts.append(f"{prefix} ({ot_hours:g} jam)")
    parts.append(_attendance_bonus_reason(alpha_days, leave_days, present_days))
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
        and existing_payroll["status"] in LOCKED_PAYROLL_STATUSES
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
    result["kpi_min_score"] = KPI_MIN_SCORE
    result["kpi_unscored_count"] = sum(1 for it in item_dicts if int(it.get("kpi_score") or 0) <= 0)
    result["kpi_followup_missing"] = [
        it["full_name"]
        for it in item_dicts
        if kpi_needs_followup(int(it.get("kpi_score") or 0)) and not str(it.get("kpi_followup_note") or "").strip()
    ]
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

        # Nilai KPI & catatan tindak lanjut yang sudah diisi atasan tetap dipertahankan saat hitung ulang.
        prev_kpi_map: dict[int, int] = {}
        prev_followup_map: dict[int, str] = {}
        if existing_run:
            for row in conn.execute(
                "SELECT employee_id, kpi_score, kpi_followup_note FROM bonus_items WHERE bonus_run_id = ?",
                (existing_run["id"],),
            ).fetchall():
                prev_kpi_map[int(row["employee_id"])] = int(row["kpi_score"])
                prev_followup_map[int(row["employee_id"])] = str(row["kpi_followup_note"] or "")

        period_start, period_end = period_bounds(period)
        employees = conn.execute(
            """
            SELECT e.*, d.code AS department_code, d.name AS department_name, d.cost_center
            FROM employees e
            JOIN departments d ON d.id = e.department_id
            WHERE (e.status != 'NONAKTIF' OR (COALESCE(e.resign_date, '') != '' AND e.resign_date >= ?))
              AND e.join_date <= ?
            ORDER BY e.employee_code
            """,
            (period_start.isoformat(), period_end.isoformat()),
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
            # Hanya catatan INTERNAL yang dihitung sebagai hari hadir/alpha/cuti;
            # baris SCM_SYNC hanya membawa jam lembur.
            att = conn.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN source = 'INTERNAL' THEN overtime_hours ELSE 0 END), 0) AS internal_ot,
                    COALESCE(SUM(CASE WHEN source = 'SCM_SYNC' THEN overtime_hours ELSE 0 END), 0) AS scm_ot,
                    COUNT(DISTINCT CASE WHEN source = 'INTERNAL' AND status = 'ALPHA' THEN work_date END) AS alpha_days,
                    COUNT(DISTINCT CASE WHEN source = 'INTERNAL' AND status IN ('HADIR', 'TERLAMBAT') THEN work_date END) AS present_days,
                    COUNT(DISTINCT CASE WHEN source = 'INTERNAL' AND status IN ('CUTI', 'SAKIT', 'IZIN') THEN work_date END) AS leave_days
                FROM attendance_logs
                WHERE employee_id = ? AND work_date LIKE ?
                """,
                (emp_id, period_like),
            ).fetchone()

            internal_ot = float(att["internal_ot"] or 0.0)
            scm_ot = float(att["scm_ot"] or 0.0)
            alpha_days = int(att["alpha_days"] or 0)
            present_days = int(att["present_days"] or 0)
            leave_days = int(att["leave_days"] or 0)
            # Cuti yang sudah disetujui tetap dihitung walau belum tercatat di tabel absensi.
            approved_leave_days = 0
            for lv in conn.execute(
                """
                SELECT start_date, end_date FROM leave_requests
                WHERE employee_id = ? AND status = 'APPROVED' AND start_date <= ? AND end_date >= ?
                """,
                (emp_id, period_end.isoformat(), period_start.isoformat()),
            ).fetchall():
                lv_start = max(period_start, parse_date(lv["start_date"]))
                lv_end = min(period_end, parse_date(lv["end_date"]))
                approved_leave_days += count_working_days(lv_start, lv_end)
            leave_days = max(leave_days, approved_leave_days)

            base_sal = int(emp["base_salary"])
            # Belum dinilai atasan = 0 (tidak dapat bonus KPI), bukan otomatis 80.
            kpi_score = prev_kpi_map.get(emp_id, 0)
            followup_note = prev_followup_map.get(emp_id, "") if kpi_needs_followup(kpi_score) else ""
            kpi_grade, kpi_rate = kpi_grade_and_rate(kpi_score)
            kpi_bonus = round(base_sal * kpi_rate / 100.0)

            role = emp["integration_role"]
            labor_cat = str(emp["labor_category"] or "INDIRECT_LABOR")
            crm_deals = 0
            crm_comm_ref = 0
            # Lembur SCM menggantikan lembur manual INTERNAL (cegah hitung ganda).
            effective_ot = scm_ot if scm_ot > 0 else internal_ot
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

            att_bonus = attendance_bonus_amount(alpha_days, leave_days, present_days)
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
                leave_days=leave_days,
                present_days=present_days,
            )

            conn.execute(
                """
                INSERT INTO bonus_items (
                    bonus_run_id, employee_id, kpi_score, kpi_grade, kpi_rate_pct, kpi_followup_note, kpi_bonus,
                    crm_deals_count, crm_commission_ref, scm_overtime_hours, target_bonus,
                    alpha_days, present_days, leave_days, attendance_bonus, total_bonus, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id, emp_id, kpi_score, kpi_grade, kpi_rate, followup_note, kpi_bonus,
                    crm_deals, crm_comm_ref, effective_scm_hours, target_bonus,
                    alpha_days, present_days, leave_days, att_bonus, emp_total, note,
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
                finance_note = 'Draft dihitung — isi nilai KPI, lalu minta persetujuan anggaran ke Keuangan.',
                verified_at = '', updated_at = ?
            WHERE id = ?
            """,
            (len(employees), tot_kpi, tot_target, tot_att, tot_all, now, run_id),
        )

    return {
        "bonus_run": get_bonus_run(period),
        "sync_summary": sync_summary,
    }


def update_bonus_item_kpi(
    period: str,
    item_id: int,
    kpi_score: int,
    followup_note: str | None = None,
) -> dict[str, Any]:
    """Memperbarui nilai KPI (dan catatan tindak lanjut bila di bawah minimal), lalu reset persetujuan Keuangan."""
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
        if kpi_needs_followup(kpi_score):
            note_val = (followup_note if followup_note is not None else str(item["kpi_followup_note"] or "")).strip()
        else:
            note_val = ""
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
            leave_days=int(item["leave_days"] or 0),
            present_days=int(item["present_days"] or 0),
        )

        score_changed = int(item["kpi_score"]) != int(kpi_score)
        conn.execute(
            """
            UPDATE bonus_items
            SET kpi_score = ?, kpi_grade = ?, kpi_rate_pct = ?, kpi_bonus = ?,
                total_bonus = ?, note = ?, kpi_followup_note = ?
            WHERE id = ?
            """,
            (kpi_score, kpi_grade, kpi_rate, kpi_bonus, total_bonus, note, note_val, item_id),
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

        if score_changed:
            # Nominal berubah: persetujuan Keuangan sebelumnya tidak berlaku lagi.
            conn.execute(
                """
                UPDATE bonus_runs
                SET total_kpi_bonus = ?, total_target_bonus = ?, total_attendance_bonus = ?, total_bonus = ?,
                    status = 'DRAFT', finance_check_status = 'BELUM_CEK',
                    finance_remaining_total = 0, finance_check_detail_json = '{}',
                    finance_note = 'Nilai KPI diperbarui — perlu minta persetujuan ulang ke Keuangan.',
                    verified_at = '', updated_at = ?
                WHERE id = ?
                """,
                (sums["s_kpi"], sums["s_target"], sums["s_att"], sums["s_all"], now, run["id"]),
            )
        else:
            conn.execute("UPDATE bonus_runs SET updated_at = ? WHERE id = ?", (now, run["id"]))

    return get_bonus_run(period)  # type: ignore[return-value]


# ------------------------------------------------------------------------------
# Persetujuan anggaran bonus oleh Keuangan (Kel. 2)
# ------------------------------------------------------------------------------
# Sebelumnya HRM hanya "mengintip" sisa anggaran (GET remaining) sehingga dana bisa keburu
# dipakai divisi lain. Sekarang HRM mengajukan BudgetReservation per cost center; Keuangan
# mengunci dana dan memutuskan APPROVED / PENDING_APPROVAL / REJECTED. Keputusan yang masih
# PENDING datang belakangan lewat callback POST /api/v1/external/approvals/{id}.

def _bonus_reservation_ref(period: str, finance_cc: str) -> str:
    return f"BON-{period}-{finance_cc}"


def _aggregate_bonus_approval(cc_results: list[dict[str, Any]], total_needed: int) -> tuple[str, str, str]:
    """Menentukan (status batch, finance_check_status, catatan) dari hasil per cost center."""
    statuses = [c["status"] for c in cc_results]
    if not statuses:
        return "VERIFIED_FINANCE", "APPROVED", "Total bonus Rp 0 — tidak perlu reservasi anggaran."
    bad = [c for c in cc_results if c["status"] in ("INSUFFICIENT", "REJECTED")]
    if bad:
        bad_list = ", ".join(f"{c['finance_cost_center']} ({c['status']})" for c in bad)
        fin_status = "REJECTED" if any(c["status"] == "REJECTED" for c in bad) else "INSUFFICIENT"
        return "BUDGET_INSUFFICIENT", fin_status, f"Keuangan menolak / anggaran tidak cukup untuk: {bad_list}."
    if any(st == "ERROR" for st in statuses):
        err_list = ", ".join(c["finance_cost_center"] for c in cc_results if c["status"] == "ERROR")
        return "DRAFT", "ERROR", f"Sebagian pengajuan gagal terkirim ({err_list}). Coba ajukan ulang."
    if any(st == "PENDING_APPROVAL" for st in statuses):
        waiting = sum(1 for st in statuses if st == "PENDING_APPROVAL")
        return (
            "PENDING_FINANCE_APPROVAL",
            "PENDING_APPROVAL",
            f"Anggaran sudah direservasi, menunggu persetujuan Keuangan untuk {waiting} cost center.",
        )
    return (
        "VERIFIED_FINANCE",
        "APPROVED",
        f"Disetujui Keuangan ({len(cc_results)} cost center, total Rp {total_needed:,}). Siap dimasukkan ke gaji.".replace(",", "."),
    )


def verify_bonus_with_finance(period: str) -> dict[str, Any]:
    """Mengajukan persetujuan + reservasi anggaran bonus ke Keuangan (Kel. 2) per cost center."""
    run = get_bonus_run(period)
    if not run:
        raise LookupError(f"Batch bonus periode {period} belum dibuat.")
    items = run.get("items") or []
    if not items:
        raise ValueError(f"Batch bonus periode {period} belum memiliki item karyawan.")
    if run["status"] == "APPLIED_TO_PAYROLL":
        raise ValueError("Bonus sudah dimasukkan ke gaji; tidak perlu diajukan ulang.")
    missing = run.get("kpi_followup_missing") or []
    if missing:
        raise ValueError(
            f"KPI di bawah {KPI_MIN_SCORE} wajib diberi catatan tindak lanjut dulu: {', '.join(missing)}."
        )

    partner = _get_partner("keuangan")
    fmap = partner["field_mapping"]

    cc_groups: dict[str, dict[str, Any]] = {}
    for it in items:
        if int(it["total_bonus"]) <= 0:
            continue
        hrm_cc = str(it.get("cost_center") or "CC-100")
        mapped_cc = _map_cost_center(hrm_cc, fmap)
        grp = cc_groups.setdefault(
            mapped_cc,
            {"finance_cost_center": mapped_cc, "hrm_cost_centers": set(), "employee_count": 0, "needed": 0},
        )
        grp["hrm_cost_centers"].add(hrm_cc)
        grp["employee_count"] += 1
        grp["needed"] += int(it["total_bonus"])

    cc_results: list[dict[str, Any]] = []
    for mapped_cc, grp in sorted(cc_groups.items()):
        needed = int(grp["needed"])
        count = int(grp["employee_count"])
        ref = _bonus_reservation_ref(period, mapped_cc)
        needed_minor = needed * 100  # kontrak: 1 rupiah = 100 minor
        # Hanya field yang ada di kontrak §2.11 (Keuangan menolak field tambahan). Kontrak mewajibkan
        # amount_minor = headcount x estimated_salary_minor, jadi satu cost center diajukan sebagai satu
        # paket (headcount 1). Keuangan mengenali bonus dari awalan BON- dan requester_system.
        payload = {
            "manpower_request_id": ref,
            "request_code": ref,
            "cost_center": mapped_cc,
            "period": period,
            "headcount": 1,
            "estimated_salary_minor": needed_minor,
            "amount_minor": needed_minor,
            "currency": "IDR",
            "requester_system": "HRM_BONUS",
            "position_title": f"Bonus karyawan periode {period}",
            "reason": f"Reservasi anggaran bonus KPI/target/kehadiran untuk {count} karyawan",
        }
        ok, code, data, _ = _call_partner(
            "keuangan",
            "POST",
            "check_recruitment_budget",  # endpoint /v1/budget-reservations dipakai bersama
            json_body=payload,
            extra_headers={"Idempotency-Key": f"bonus-reservation:{ref}:{needed}"},
        )
        data_dict = data if isinstance(data, dict) else {}
        if ok:
            raw = str(data_dict.get("status") or "").upper()
            if raw in ("APPROVED", "PENDING_APPROVAL", "REJECTED"):
                cc_status = raw
            elif raw == "PENDING":
                cc_status = "PENDING_APPROVAL"
            else:
                cc_status = "APPROVED" if data_dict.get("approved") else "PENDING_APPROVAL"
            message = str(data_dict.get("message") or "")
        else:
            err = data_dict.get("error")
            err_code = str(err.get("code") or "") if isinstance(err, dict) else ""
            # 422 lain (mis. payload tidak valid) bukan berarti dana kurang.
            cc_status = "INSUFFICIENT" if err_code == "BUDGET_INSUFFICIENT" else "ERROR"
            message = str((err.get("message") if isinstance(err, dict) else err) or f"HTTP {code}")
        cc_results.append({
            "finance_cost_center": mapped_cc,
            "hrm_cost_centers": sorted(grp["hrm_cost_centers"]),
            "employee_count": count,
            "needed_amount": needed,  # rupiah
            "remaining_amount": int(data_dict.get("remaining_minor", 0) or 0) // 100,  # rupiah
            "reservation_ref": ref,
            "finance_ref": str(
                data_dict.get("finance_ref") or data_dict.get("reservation_id")
                or (f"APR-{data_dict['approval_id']}" if data_dict.get("approval_id") else "")
            ),
            "approval_id": data_dict.get("approval_id"),
            "status": cc_status,
            "status_code": code,
            "message": message,
            "sufficient": cc_status in ("APPROVED", "PENDING_APPROVAL"),
        })

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    total_needed = int(run["total_bonus"])
    detail_obj = {
        "checked_at": now,
        "period": period,
        "total_needed": total_needed,
        "cost_centers": cc_results,
    }

    if cc_results and all(c["status"] == "ERROR" for c in cc_results):
        err_note = "Gagal menghubungi server Keuangan (OFFLINE). Pastikan server/ngrok Keuangan aktif."
        detail_obj["error"] = err_note
        with db_session() as conn:
            conn.execute(
                """
                UPDATE bonus_runs
                SET finance_check_status = 'ERROR', finance_check_detail_json = ?,
                    finance_note = ?, updated_at = ?
                WHERE id = ?
                """,
                (json.dumps(detail_obj, ensure_ascii=False), err_note, now, run["id"]),
            )
        return {"success": False, "status_code": 502, "error": err_note, "bonus_run": get_bonus_run(period)}

    new_status, fin_status, fin_note = _aggregate_bonus_approval(cc_results, total_needed)
    total_remaining = sum(int(c["remaining_amount"]) for c in cc_results)
    with db_session() as conn:
        conn.execute(
            """
            UPDATE bonus_runs
            SET status = ?, finance_check_status = ?, finance_remaining_total = ?,
                finance_check_detail_json = ?, finance_note = ?, verified_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                new_status, fin_status, total_remaining, json.dumps(detail_obj, ensure_ascii=False),
                fin_note, now if new_status == "VERIFIED_FINANCE" else "", now, run["id"],
            ),
        )

    return {
        "success": True,
        "approved": new_status == "VERIFIED_FINANCE",
        "pending": new_status == "PENDING_FINANCE_APPROVAL",
        "status_code": 200,
        "bonus_run": get_bonus_run(period),
    }


def apply_bonus_approval_decision(
    conn: sqlite3.Connection,
    reference: str,
    decision: str,
    decided_by: str = "Keuangan",
    reason: str = "",
    approval_id: Any = None,
) -> dict[str, Any] | None:
    """Menerapkan keputusan Keuangan (callback) untuk reservasi bonus `BON-YYYY-MM-<CC>`.

    Mengembalikan None bila referensi bukan milik batch bonus mana pun.
    """
    ref = (reference or "").strip()
    parts = ref.split("-")
    if len(parts) < 3 or parts[0].upper() != "BON":
        return None
    batch_code = "-".join(parts[:3])
    run = conn.execute("SELECT * FROM bonus_runs WHERE batch_code = ?", (batch_code,)).fetchone()
    if not run:
        return None
    try:
        detail = json.loads(run["finance_check_detail_json"] or "{}")
    except ValueError:
        detail = {}
    cc_results = detail.get("cost_centers") or []
    decision = decision.upper()
    new_cc_status = {"APPROVED": "APPROVED", "REJECTED": "REJECTED"}.get(decision, "PENDING_APPROVAL")
    matched = False
    for c in cc_results:
        # Referensi tanpa cost center (BON-YYYY-MM) berlaku untuk semua cost center batch itu.
        if c.get("reservation_ref") == ref or ref == batch_code:
            c["status"] = new_cc_status
            c["sufficient"] = new_cc_status in ("APPROVED", "PENDING_APPROVAL")
            c["decided_by"] = decided_by
            c["decision_reason"] = reason
            if approval_id is not None:
                c["approval_id"] = approval_id
            matched = True
    if not matched:
        return None

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    detail["cost_centers"] = cc_results
    detail["last_decision_at"] = now
    new_status, fin_status, fin_note = _aggregate_bonus_approval(cc_results, int(run["total_bonus"]))
    if decision == "REJECTED" and reason:
        fin_note += f" Alasan: {reason}"
    if run["status"] == "APPLIED_TO_PAYROLL":
        new_status = "APPLIED_TO_PAYROLL"  # sudah masuk gaji; jangan mundurkan status
    conn.execute(
        """
        UPDATE bonus_runs
        SET status = ?, finance_check_status = ?, finance_check_detail_json = ?, finance_note = ?,
            verified_at = CASE WHEN ? = 'VERIFIED_FINANCE' THEN ? ELSE verified_at END, updated_at = ?
        WHERE id = ?
        """,
        (new_status, fin_status, json.dumps(detail, ensure_ascii=False), fin_note, new_status, now, now, run["id"]),
    )
    return {"batch_code": batch_code, "status": new_status, "finance_check_status": fin_status, "note": fin_note}
