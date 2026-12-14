"""Seluruh endpoint REST API HRM (Internal UI & External Partner Provider Kelompok 2, 7, 8)."""
import hashlib
import json
import re
import sqlite3
from datetime import date, datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from hrm_app.auth import (
    get_current_partner,
    hash_secret,
    issue_access_token,
    record_integration_log,
    require_roles,
    require_scope,
)
from hrm_app.config import DEFAULT_PERIOD
from hrm_app.database import db_session
from hrm_app.schemas import (
    ApplicantCreate,
    ApplicantStageUpdate,
    ApprovalCallbackRequest,
    AttendanceCreate,
    BonusGenerateRequest,
    BonusKpiUpdateRequest,
    EmployeeCreate,
    EmployeeUpdate,
    InboundClientCreate,
    LeaveCreate,
    LeaveDecision,
    ManpowerRequestCreate,
    PartnerConfigUpdate,
    PaymentCallbackRequest,
    PayrollGenerateRequest,
    PortalLeaveCreate,
    TokenRequest,
    WarningLetterCreate,
    WarningLetterUpdate,
)
from hrm_app.seed_data import infer_labor_category, seed_database
from hrm_app.services.bonus_service import (
    apply_bonus_approval_decision,
    generate_bonus_run,
    get_bonus_run,
    list_bonus_runs,
    update_bonus_item_kpi,
    verify_bonus_with_finance,
)
from hrm_app.services.integration_service import (
    check_budget_remaining_from_finance,
    check_partner_health,
    fetch_partner_data_preview,
    fetch_scm_overtime,
    invalidate_partner_token_cache,
    poll_payroll_status_from_finance,
    request_recruitment_budget_from_finance,
    submit_payroll_to_finance,
)
from hrm_app.services.payment_status import apply_item_payment_status
from hrm_app.services.leave_service import write_leave_to_attendance
from hrm_app.services.workdays import count_working_days, parse_date
from hrm_app.services.payroll_service import (
    generate_payroll,
    get_payroll_run,
    get_payslip_item,
    list_payroll_runs,
)
from hrm_app.services.portal_service import (
    build_employee_portal_data,
    resolve_employee_for_user,
)

router = APIRouter()


def _utc_iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_external_role(role: Optional[str]) -> Optional[str]:
    if not role:
        return None
    normalized = role.strip().upper()
    aliases = {
        "SALES": "CRM_SALES",
        "OPS": "SCM_OPS",
    }
    return aliases.get(normalized, normalized)


def _next_code(conn: sqlite3.Connection, table: str, col: str, prefix: str, width: int = 3) -> str:
    rows = conn.execute(f"SELECT {col} FROM {table}").fetchall()
    max_num = 0
    for r in rows:
        val = str(r[0])
        if val.startswith(prefix):
            tail = val[len(prefix):]
            if tail.isdigit():
                max_num = max(max_num, int(tail))
    return f"{prefix}{max_num + 1:0{width}d}"


# ==============================================================================
# HEALTH & OAUTH TOKEN (Terbuka untuk Mitra & Uji Konektivitas)
# ==============================================================================

@router.get("/health", tags=["System & Auth"])
def health_check() -> dict[str, Any]:
    """Memeriksa status layanan HRM Kelompok 12 dan profil perusahaan aktif."""
    with db_session() as conn:
        prof = conn.execute("SELECT * FROM company_profile WHERE id = 1").fetchone()
    return {
        "status": "OK",
        "service": "HRM System - Kelompok 12 (IAK)",
        "theme_key": prof["theme_key"] if prof else "unknown",
        "company_name": prof["company_name"] if prof else "Unconfigured",
        "timestamp": _utc_iso_now(),
    }


@router.post("/oauth/token", tags=["System & Auth"])
async def create_oauth_token(request: Request) -> dict[str, Any]:
    """Menerbitkan Bearer access_token bagi sistem mitra (Keuangan, CRM, SCM).
    Menerima JSON maupun form-encoded (CRM mengirim client_credentials sebagai form)."""
    ctype = request.headers.get("content-type", "")
    try:
        if "application/x-www-form-urlencoded" in ctype or "multipart/form-data" in ctype:
            form = await request.form()
            payload = TokenRequest(client_id=str(form.get("client_id") or ""),
                                   client_secret=str(form.get("client_secret") or ""),
                                   grant_type=str(form.get("grant_type")) if form.get("grant_type") is not None else None)
        else:
            payload = TokenRequest(**await request.json())
    except Exception:
        payload = TokenRequest(client_id="", client_secret="", grant_type="")

    return issue_access_token(payload.client_id, payload.client_secret, payload.grant_type)



# ==============================================================================
# EXTERNAL PARTNER API PROVIDER (Terproteksi Bearer Token + Audit Log Inbound)
# ==============================================================================

@router.get("/api/v1/external/employees", tags=["External Integration API (Mitra)"])
def external_list_employees(
    request: Request,
    role: Optional[str] = Query(default=None, description="Filter integration_role: CRM_SALES (atau sales), SCM_OPS (atau ops), INTERNAL, FINANCE"),
    status_filter: Optional[str] = Query(default="AKTIF", alias="status"),
    k3_valid: Optional[bool] = Query(default=None, description="Filter sertifikat K3: true = k3_expiry_date >= hari ini, false = kedaluwarsa/belum ada"),
    partner: dict[str, Any] = Depends(require_scope("read")),
) -> dict[str, Any]:
    """[Untuk CRM Kel. 7 & SCM Kel. 8] Mengambil daftar karyawan terotorisasi beserta cost_center."""
    normalized_role = _normalize_external_role(role)
    today = date.today().isoformat()
    sql = """
        SELECT e.employee_code, e.full_name, e.email, e.phone, d.code AS department_code,
               d.name AS department_name, d.cost_center, e.position_title, e.integration_role, e.labor_category, e.status,
               e.k3_expiry_date
        FROM employees e
        JOIN departments d ON d.id = e.department_id
        WHERE 1=1
    """
    params: list[Any] = []
    if normalized_role:
        sql += " AND e.integration_role = ?"
        params.append(normalized_role)
    if status_filter:
        sql += " AND e.status = ?"
        params.append(status_filter)
    if k3_valid is True:
        sql += " AND e.k3_expiry_date IS NOT NULL AND e.k3_expiry_date >= ?"
        params.append(today)
    elif k3_valid is False:
        sql += " AND COALESCE(e.k3_expiry_date >= ?, 0) = 0"
        params.append(today)
    sql += " ORDER BY e.employee_code"

    with db_session() as conn:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    for r in rows:
        r["assignable"] = r["status"] == "AKTIF"
        r["k3_valid"] = bool(r.get("k3_expiry_date")) and r["k3_expiry_date"] >= today

    record_integration_log(
        "INBOUND", partner["client_id"], "GET", str(request.url.path), 200, 2,
        f"role={normalized_role}, status={status_filter}, k3_valid={k3_valid}",
        f"Mengembalikan {len(rows)} karyawan", True,
    )
    return {"total": len(rows), "requested_by": partner["client_id"], "items": rows}


@router.get("/api/v1/external/employees/{employee_code}", tags=["External Integration API (Mitra)"])
def external_get_employee(
    employee_code: str,
    request: Request,
    k3_valid: Optional[bool] = Query(default=None, description="Filter sertifikat K3: true = valid, false = kedaluwarsa/belum ada"),
    partner: dict[str, Any] = Depends(require_scope("read")),
) -> dict[str, Any]:
    """[Untuk Mitra] Mengambil profil satu karyawan berdasarkan kode_karyawan (mis. EMP-001)."""
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT e.employee_code, e.full_name, e.email, e.phone, d.code AS department_code,
                   d.name AS department_name, d.cost_center, e.position_title, e.integration_role, e.labor_category, e.status,
                   e.k3_expiry_date
            FROM employees e
            JOIN departments d ON d.id = e.department_id
            WHERE e.employee_code = ?
            """,
            (employee_code,),
        ).fetchone()
        if not row:
            record_integration_log(
                "INBOUND", partner["client_id"], "GET", str(request.url.path), 404, 1,
                employee_code, "Karyawan tidak ditemukan", False,
            )
            raise HTTPException(status_code=404, detail="Karyawan tidak ditemukan")
        enriched = dict(row)
        enriched["assignable"] = enriched["status"] == "AKTIF"
        enriched["k3_valid"] = bool(enriched.get("k3_expiry_date")) and enriched["k3_expiry_date"] >= date.today().isoformat()
        if k3_valid is not None and enriched["k3_valid"] != k3_valid:
            record_integration_log(
                "INBOUND", partner["client_id"], "GET", str(request.url.path), 404, 1,
                employee_code, "Karyawan tidak lolos filter k3_valid", False,
            )
            raise HTTPException(status_code=404, detail="Karyawan tidak ditemukan")

    record_integration_log(
        "INBOUND", partner["client_id"], "GET", str(request.url.path), 200, 1,
        employee_code, f"Ditemukan: {enriched['full_name']}", True,
    )
    return enriched



@router.post("/api/v1/external/manpower-requests", status_code=201, tags=["External Integration API (Mitra)"])
def external_create_manpower_request(
    payload: ManpowerRequestCreate,
    request: Request,
    partner: dict[str, Any] = Depends(require_scope("write")),
) -> dict[str, Any]:
    """[Untuk SCM Kel. 8 / CRM Kel. 7] Mengajukan permintaan penambahan tenaga kerja ke HRM dengan Idempotency-Key."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    idem_key = request.headers.get("Idempotency-Key", "").strip()
    path_str = str(request.url.path)
    if not idem_key:
        raise HTTPException(
            status_code=400,
            detail={"code": "IDEMPOTENCY_KEY_REQUIRED", "message": "Header Idempotency-Key wajib diisi."},
        )
    canon = {
        "requester_system": payload.requester_system,
        "department_id": payload.department_id,
        "department_code": payload.department_code,
        "cost_center": payload.cost_center,
        "position_title": payload.position_title,
        "headcount": payload.headcount,
        "estimated_salary": payload.estimated_salary,
        "period": payload.period,
        "reason": payload.reason,
    }
    payload_hash = hashlib.sha256(json.dumps(canon, sort_keys=True).encode("utf-8")).hexdigest()

    with db_session() as conn:
        if idem_key:
            rec = conn.execute(
                "SELECT * FROM idempotency_records WHERE idempotency_key = ?",
                (idem_key,),
            ).fetchone()
            if rec:
                if rec["payload_hash"] == payload_hash:
                    cached = json.loads(rec["response_json"])
                    record_integration_log(
                        "INBOUND", partner["client_id"], "POST", path_str, 201, 1,
                        f"posisi={payload.position_title}, idempotency_replay={idem_key}",
                        f"Idempotent replay -> {cached.get('request_code')}", True,
                    )
                    return cached
                record_integration_log(
                    "INBOUND", partner["client_id"], "POST", path_str, 409, 1,
                    f"posisi={payload.position_title}, idem={idem_key}",
                    "409 Idempotency conflict: payload berbeda", False,
                )
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "IDEMPOTENCY_CONFLICT",
                        "message": "Idempotency-Key sudah digunakan dengan payload berbeda.",
                    },
                )

        dept_id = payload.department_id
        if not dept_id and payload.cost_center:
            drow = conn.execute(
                "SELECT id FROM departments WHERE cost_center = ? ORDER BY id LIMIT 1", (payload.cost_center,),
            ).fetchone()
            if drow:
                dept_id = int(drow["id"])
        if not dept_id:
            dept_code = payload.department_code or ("SCM" if payload.requester_system == "SCM" else "SLS")
            drow = conn.execute(
                "SELECT id FROM departments WHERE code = ? ORDER BY id LIMIT 1", (dept_code,),
            ).fetchone()
            if not drow:
                drow = conn.execute("SELECT id FROM departments ORDER BY id LIMIT 1").fetchone()
            dept_id = int(drow["id"])

        dept_info = conn.execute("SELECT code, cost_center FROM departments WHERE id = ?", (dept_id,)).fetchone()
        req_code = _next_code(conn, "manpower_requests", "request_code", "MR-2026-", 3)
        cur = conn.execute(
            """
            INSERT INTO manpower_requests (
                request_code, requester_system, department_id, position_title,
                headcount, estimated_salary, period, reason, finance_budget_status, hiring_status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'BELUM_CEK', 'OPEN', ?)
            """,
            (
                req_code,
                payload.requester_system if payload.requester_system != "INTERNAL" else "SCM",
                dept_id,
                payload.position_title,
                payload.headcount,
                payload.estimated_salary,
                payload.period,
                payload.reason,
                now,
            ),
        )
        new_id = int(cur.lastrowid)
        response_body = {
            "id": new_id,
            "request_code": req_code,
            "cost_center": dept_info["cost_center"],
            "period": payload.period,
            "status": "OPEN",
            "message": "Permintaan SDM berhasil dicatat di HRM.",
        }
        if idem_key:
            conn.execute(
                """
                INSERT INTO idempotency_records (idempotency_key, endpoint, payload_hash, status_code, response_json, created_at)
                VALUES (?, ?, ?, 201, ?, ?)
                """,
                (idem_key, path_str, payload_hash, json.dumps(response_body, ensure_ascii=False), _utc_iso_now()),
            )

    record_integration_log(
        "INBOUND", partner["client_id"], "POST", str(request.url.path), 201, 2,
        f"posisi={payload.position_title}, qty={payload.headcount}, cc={dept_info['cost_center']}",
        f"Manpower request {req_code} dibuat", True,
    )
    return response_body


@router.get("/api/v1/external/manpower-requests", tags=["External Integration API (Mitra)"])
def external_list_manpower_requests(
    request: Request,
    partner: dict[str, Any] = Depends(require_scope("read")),
) -> dict[str, Any]:
    """[Untuk Mitra] Melihat status permintaan tenaga kerja yang diajukan ke HRM."""
    with db_session() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT mr.request_code, mr.requester_system, d.name AS department_name, d.cost_center,
                       mr.position_title, mr.headcount, mr.period, mr.finance_budget_status, mr.finance_ref AS finance_reference,
                       mr.hiring_status, mr.created_at
                FROM manpower_requests mr
                JOIN departments d ON d.id = mr.department_id
                ORDER BY mr.id DESC
                """
            ).fetchall()
        ]
    record_integration_log(
        "INBOUND", partner["client_id"], "GET", str(request.url.path), 200, 1,
        "list manpower", f"{len(rows)} permintaan", True,
    )
    return {"total": len(rows), "items": rows}


@router.post("/api/v1/external/payroll/{batch_code}/payment-callback", tags=["External Integration API (Mitra)"])
def external_payment_callback(
    batch_code: str,
    payload: PaymentCallbackRequest,
    request: Request,
    partner: dict[str, Any] = Depends(get_current_partner),
) -> dict[str, Any]:
    """[Untuk Keuangan Kel. 2] Callback pembaruan PaymentStatus payroll (UNPAID/PAID/FAILED) dengan Idempotency-Key."""
    if partner.get("client_id") != "kel2_keuangan":
        raise HTTPException(
            status_code=403,
            detail={"code": "FORBIDDEN", "message": "Callback payroll hanya menerima klien kel2_keuangan."},
        )
    try:
        effective_status = payload.resolved_status()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"code": "BAD_REQUEST", "message": str(exc)})

    idem_key = request.headers.get("Idempotency-Key", "").strip()
    if not idem_key:
        raise HTTPException(
            status_code=400,
            detail={"code": "IDEMPOTENCY_KEY_REQUIRED", "message": "Header Idempotency-Key wajib diisi."},
        )
    canon = {
        "batch_code": batch_code,
        "payment_status": effective_status,
        "finance_ref": payload.finance_ref,
        "amount_minor": payload.amount_minor,
        "currency": payload.currency,
        "note": payload.note,
    }
    if payload.lines:
        canon["lines"] = payload.lines
    payload_hash = hashlib.sha256(json.dumps(canon, sort_keys=True).encode("utf-8")).hexdigest()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    path_str = str(request.url.path)

    with db_session() as conn:
        if idem_key:
            rec = conn.execute(
                "SELECT * FROM idempotency_records WHERE idempotency_key = ?",
                (idem_key,),
            ).fetchone()
            if rec:
                if rec["payload_hash"] == payload_hash:
                    cached = json.loads(rec["response_json"])
                    record_integration_log(
                        "INBOUND", partner["client_id"], "POST", path_str, 200, 1,
                        f"batch={batch_code}, idempotency_replay={idem_key}",
                        f"Idempotent replay -> {cached.get('status')}", True,
                    )
                    return cached
                record_integration_log(
                    "INBOUND", partner["client_id"], "POST", path_str, 409, 1,
                    f"batch={batch_code}, idem={idem_key}",
                    "409 Idempotency conflict: payload berbeda", False,
                )
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "IDEMPOTENCY_CONFLICT",
                        "message": "Idempotency-Key sudah digunakan dengan payload berbeda.",
                    },
                )

        run = conn.execute("SELECT * FROM payroll_runs WHERE batch_code = ?", (batch_code,)).fetchone()
        if not run:
            record_integration_log(
                "INBOUND", partner["client_id"], "POST", path_str, 404, 1,
                batch_code, "Batch payroll tidak ditemukan", False,
            )
            raise HTTPException(status_code=404, detail=f"Batch {batch_code} tidak ditemukan")

        # Status bayar dicatat per karyawan. Kontrak H4: FAILED tidak mengembalikan batch ke FINAL;
        # batch jadi PAID hanya bila semua baris PAID, PARTIAL_PAID bila sebagian.
        pay_res = apply_item_payment_status(conn, int(run["id"]), effective_status, payload.lines, payload.note)
        new_status = pay_res["derived_batch_status"] or run["status"]
        note_text = payload.note or f"Callback Keuangan: PaymentStatus={effective_status}"
        if pay_res["failed"]:
            note_text += f" · {pay_res['failed']} karyawan gagal transfer"
        if payload.amount_minor is not None and payload.amount_minor != int(run["total_net"]):
            note_text += (
                f" Perhatian: amount_minor mismatch (tercatat={int(run['total_net'])}, "
                f"payload={payload.amount_minor})."
            )
        conn.execute(
            """
            UPDATE payroll_runs
            SET status = ?, finance_batch_ref = COALESCE(NULLIF(?, ''), finance_batch_ref),
                finance_note = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_status, payload.finance_ref, note_text, now, run["id"]),
        )
        updated_ref = payload.finance_ref or run["finance_batch_ref"]
        response_body = {
            "batch_code": batch_code,
            "run_id": batch_code,
            "status": new_status,
            "payment_status": effective_status,
            "finance_ref": updated_ref,
            "payment_summary": {k: pay_res[k] for k in ("paid", "failed", "unpaid", "total")},
            "unknown_employees": pay_res["unknown_employees"],
            "message": (
                "Status pembayaran payroll diperbarui."
                if new_status in ("PAID", "PARTIAL_PAID")
                else f"Callback PaymentStatus={effective_status} dicatat; status batch tetap {new_status}."
            ),
        }
        if idem_key:
            conn.execute(
                """
                INSERT INTO idempotency_records (idempotency_key, endpoint, payload_hash, status_code, response_json, created_at)
                VALUES (?, ?, ?, 200, ?, ?)
                """,
                (idem_key, path_str, payload_hash, json.dumps(response_body, ensure_ascii=False), _utc_iso_now()),
            )

    record_integration_log(
        "INBOUND", partner["client_id"], "POST", path_str, 200, 2,
        f"batch={batch_code}, payment_status={effective_status}",
        f"Status payroll -> {new_status}", True,
    )
    return response_body


@router.post("/api/v1/external/approvals/{approval_id}", tags=["External Integration API (Mitra)"])
def external_approval_callback(
    approval_id: int,
    payload: ApprovalCallbackRequest,
    request: Request,
    partner: dict[str, Any] = Depends(get_current_partner),
) -> dict[str, Any]:
    """[Untuk Keuangan Kel. 2] Callback keputusan maker-checker approval (APPROVED/REJECTED/PENDING) untuk Payroll atau Budget."""
    if partner.get("client_id") != "kel2_keuangan":
        raise HTTPException(
            status_code=403,
            detail={"code": "FORBIDDEN", "message": "Callback approval hanya menerima klien kel2_keuangan."},
        )

    idem_key = request.headers.get("Idempotency-Key", "").strip()
    kind = (payload.kind or "").strip().upper()
    decision = payload.status.upper()
    ref = (payload.reference or "").strip()
    decider = (payload.decided_by or "Keuangan").strip() or "Keuangan"
    reason_txt = (payload.reason or "").strip()

    canon = {
        "approval_id": approval_id,
        "kind": kind,
        "reference": ref,
        "status": decision,
        "reason": reason_txt,
        "decided_by": decider,
        "result": payload.result,
    }
    payload_hash = hashlib.sha256(json.dumps(canon, sort_keys=True).encode("utf-8")).hexdigest()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    path_str = str(request.url.path)

    with db_session() as conn:
        if idem_key:
            rec = conn.execute(
                "SELECT * FROM idempotency_records WHERE idempotency_key = ?",
                (idem_key,),
            ).fetchone()
            if rec:
                if rec["payload_hash"] == payload_hash:
                    cached = json.loads(rec["response_json"])
                    record_integration_log(
                        "INBOUND", partner["client_id"], "POST", path_str, 200, 1,
                        f"approval_id={approval_id}, replay={idem_key}",
                        f"Idempotent replay -> {cached.get('status')}", True,
                    )
                    return cached
                record_integration_log(
                    "INBOUND", partner["client_id"], "POST", path_str, 409, 1,
                    f"approval_id={approval_id}, idem={idem_key}",
                    "409 Idempotency conflict: payload berbeda", False,
                )
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "IDEMPOTENCY_CONFLICT",
                        "message": "Idempotency-Key sudah digunakan dengan payload berbeda.",
                    },
                )

        new_status = decision
        note_text = ""

        if kind == "BONUS_RESERVATION" or ref.upper().startswith("BON-"):
            bonus_res = apply_bonus_approval_decision(conn, ref, decision, decider, reason_txt, approval_id)
            if not bonus_res:
                record_integration_log(
                    "INBOUND", partner["client_id"], "POST", path_str, 404, 1,
                    f"approval_id={approval_id}, kind={kind}, reference={ref}", "Batch bonus tidak ditemukan", False,
                )
                raise HTTPException(status_code=404, detail=f"Reservasi bonus {ref} tidak ditemukan")
            new_status = bonus_res["status"]
            note_text = bonus_res["note"]

        elif kind in ("PAYROLL_ACCRUAL", ""):
            run = conn.execute("SELECT * FROM payroll_runs WHERE batch_code = ?", (ref,)).fetchone()
            if run:
                if decision == "REJECTED":
                    new_status = "PAID" if run["status"] == "PAID" else "REJECTED"
                    note_text = f"Ditolak Keuangan ({decider}): {reason_txt or 'Tanpa alasan'}"
                    fin_ref = run["finance_batch_ref"] or f"APR-{approval_id}"
                elif decision == "APPROVED":
                    new_status = "PAID" if run["status"] == "PAID" else "SENT_TO_FINANCE"
                    res_dict = payload.result if isinstance(payload.result, dict) else {}
                    fin_ref = str(
                        res_dict.get("finance_ref")
                        or res_dict.get("reference_id")
                        or run["finance_batch_ref"]
                        or f"APR-{approval_id}"
                    )
                    note_text = f"Disetujui Keuangan ({decider}); diposting menunggu pembayaran."
                else:
                    new_status = run["status"]
                    fin_ref = run["finance_batch_ref"] or f"APR-{approval_id}"
                    note_text = f"Menunggu approval Keuangan (Approval #{approval_id})."

                conn.execute(
                    """
                    UPDATE payroll_runs
                    SET status = ?, finance_batch_ref = COALESCE(NULLIF(?, ''), finance_batch_ref),
                        finance_note = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (new_status, fin_ref, note_text, now, run["id"]),
                )
            elif kind == "PAYROLL_ACCRUAL":
                record_integration_log(
                    "INBOUND", partner["client_id"], "POST", path_str, 404, 1,
                    f"approval_id={approval_id}, reference={ref}", "Batch payroll tidak ditemukan", False,
                )
                raise HTTPException(status_code=404, detail=f"Batch payroll {ref} tidak ditemukan")

        elif kind == "BUDGET_RESERVATION" or (not note_text and ref):
            mr = conn.execute("SELECT * FROM manpower_requests WHERE request_code = ?", (ref,)).fetchone()
            if not mr:
                record_integration_log(
                    "INBOUND", partner["client_id"], "POST", path_str, 404, 1,
                    f"approval_id={approval_id}, kind={kind}, reference={ref}",
                    "Referensi approval tidak ditemukan", False,
                )
                raise HTTPException(status_code=404, detail=f"Referensi {ref} tidak ditemukan")
            new_status = "APPROVED" if decision == "APPROVED" else ("REJECTED" if decision == "REJECTED" else "PENDING_APPROVAL")
            note_text = f"Keputusan Keuangan ({decider}): {new_status}" + (f" - {reason_txt}" if reason_txt else "")
            conn.execute(
                "UPDATE manpower_requests SET finance_budget_status = ?, finance_ref = COALESCE(NULLIF(finance_ref, ''), ?) WHERE id = ?",
                (new_status, f"APR-{approval_id}", mr["id"]),
            )

        if not note_text:
            record_integration_log(
                "INBOUND", partner["client_id"], "POST", path_str, 404, 1,
                f"approval_id={approval_id}, kind={kind}, reference={ref}",
                "Referensi approval tidak ditemukan", False,
            )
            raise HTTPException(status_code=404, detail=f"Referensi {ref or approval_id} tidak ditemukan")

        response_body = {
            "approval_id": approval_id,
            "kind": kind,
            "reference": ref,
            "decision": decision,
            "status": new_status,
            "reason": reason_txt,
            "finance_note": note_text,
        }
        if idem_key:
            conn.execute(
                """
                INSERT INTO idempotency_records (idempotency_key, endpoint, payload_hash, status_code, response_json, created_at)
                VALUES (?, ?, ?, 200, ?, ?)
                """,
                (idem_key, path_str, payload_hash, json.dumps(response_body, ensure_ascii=False), _utc_iso_now()),
            )

    record_integration_log(
        "INBOUND", partner["client_id"], "POST", path_str, 200, 2,
        f"approval_id={approval_id}, kind={kind}, ref={ref}, decision={decision}",
        f"{new_status} | {note_text}", True,
    )
    return response_body


@router.get("/api/v1/external/logs/summary", tags=["External Integration API (Mitra)"])
def external_logs_summary(
    request: Request,
    partner: dict[str, Any] = Depends(get_current_partner),
) -> dict[str, Any]:
    """Ringkasan panggilan API hanya untuk mitra yang meminta.

    Sebelumnya query mengambil seluruh tabel sehingga setiap mitra melihat trafik
    dan nama partner lain. Mitra tidak boleh membaca log pihak ketiga.
    """
    with db_session() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT direction, partner_key, method, url_or_path, COUNT(*) AS jumlah_panggilan,
                       SUM(CASE WHEN success = 1 THEN 1 ELSE 0 END) AS sukses
                FROM integration_logs
                WHERE partner_key = ?
                GROUP BY direction, partner_key, method, url_or_path
                ORDER BY jumlah_panggilan DESC
                """,
                (partner["client_id"],),
            ).fetchall()
        ]
    return {"requested_by": partner["client_id"], "summary": rows}


# ==============================================================================
# INTERNAL HRM API (Untuk Web UI & Pengelolaan Modul HRM Lengkap)
# ==============================================================================

@router.get("/api/v1/auth/me", tags=["Internal HRM - System"])
def get_current_user_info(user: dict[str, Any] = Depends(require_roles("HR_MANAGER", "HR_ADMIN", "EMPLOYEE"))) -> dict[str, Any]:
    return user


@router.get("/api/v1/system/profile", tags=["Internal HRM - System"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def get_system_profile() -> dict[str, Any]:
    with db_session() as conn:
        prof = dict(conn.execute("SELECT * FROM company_profile WHERE id = 1").fetchone())
    return {"profile": prof}


@router.get("/api/v1/dashboard", tags=["Internal HRM - Dashboard"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def get_dashboard_summary(period: str = DEFAULT_PERIOD) -> dict[str, Any]:
    with db_session() as conn:
        prof = dict(conn.execute("SELECT * FROM company_profile WHERE id = 1").fetchone())
        emp_stats = dict(
            conn.execute(
                """
                SELECT
                    COUNT(*) AS total_all,
                    SUM(CASE WHEN status = 'AKTIF' THEN 1 ELSE 0 END) AS total_aktif,
                    SUM(CASE WHEN integration_role = 'CRM_SALES' AND status = 'AKTIF' THEN 1 ELSE 0 END) AS total_crm_sales,
                    SUM(CASE WHEN integration_role = 'SCM_OPS' AND status = 'AKTIF' THEN 1 ELSE 0 END) AS total_scm_ops
                FROM employees
                """
            ).fetchone()
        )
        pending_leaves = conn.execute(
            "SELECT COUNT(*) FROM leave_requests WHERE status = 'PENDING'"
        ).fetchone()[0]
        open_manpower = conn.execute(
            "SELECT COUNT(*) FROM manpower_requests WHERE hiring_status != 'FILLED' AND hiring_status != 'CANCELLED'"
        ).fetchone()[0]
        dept_breakdown = [
            dict(r)
            for r in conn.execute(
                """
                SELECT d.code, d.name, COUNT(e.id) AS total_employees,
                       COALESCE(SUM(e.base_salary + e.fixed_allowance), 0) AS monthly_fixed_cost
                FROM departments d
                LEFT JOIN employees e ON e.department_id = d.id AND e.status != 'NONAKTIF'
                GROUP BY d.id
                ORDER BY d.id
                """
            ).fetchall()
        ]
        labor_rows = {
            r["labor_category"]: dict(r)
            for r in conn.execute(
                """
                SELECT COALESCE(labor_category, 'INDIRECT_LABOR') AS labor_category,
                       COUNT(*) AS total_employees,
                       COALESCE(SUM(base_salary + fixed_allowance), 0) AS monthly_fixed_cost
                FROM employees
                WHERE status != 'NONAKTIF'
                GROUP BY COALESCE(labor_category, 'INDIRECT_LABOR')
                """
            ).fetchall()
        }
        labor_category_breakdown = [
            labor_rows.get(
                cat,
                {"labor_category": cat, "total_employees": 0, "monthly_fixed_cost": 0},
            )
            for cat in ("DIRECT_LABOR", "INDIRECT_LABOR", "COMMERCIAL_SALES")
        ]
        payroll_row = conn.execute(
            "SELECT * FROM payroll_runs WHERE period = ? ORDER BY id DESC LIMIT 1", (period,)
        ).fetchone()
        partners = [
            dict(r)
            for r in conn.execute(
                "SELECT partner_key, partner_name, group_label, base_url, auth_type, is_active, last_health_status, last_checked_at FROM integration_partners"
            ).fetchall()
        ]
        recent_logs = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM integration_logs ORDER BY id DESC LIMIT 8"
            ).fetchall()
        ]
    return {
        "company": prof,
        "period": period,
        "kpis": {
            "total_employees": emp_stats["total_all"] or 0,
            "active_employees": emp_stats["total_aktif"] or 0,
            "crm_sales_staff": emp_stats["total_crm_sales"] or 0,
            "scm_ops_staff": emp_stats["total_scm_ops"] or 0,
            "pending_leaves": pending_leaves,
            "open_manpower_requests": open_manpower,
            "latest_payroll": dict(payroll_row) if payroll_row else None,
        },
        "department_breakdown": dept_breakdown,
        "labor_category_breakdown": labor_category_breakdown,
        "partners": partners,
        "recent_logs": recent_logs,
    }


@router.get("/api/v1/departments", tags=["Internal HRM - Organisasi"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def list_departments() -> list[dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT d.*, COUNT(e.id) AS employee_count
            FROM departments d
            LEFT JOIN employees e ON e.department_id = d.id AND e.status != 'NONAKTIF'
            GROUP BY d.id
            ORDER BY d.id
            """
        ).fetchall()
    return [dict(r) for r in rows]


@router.get("/api/v1/employees", tags=["Internal HRM - Karyawan"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def list_employees(
    department_id: Optional[int] = None,
    integration_role: Optional[str] = None,
    labor_category: Optional[str] = None,
    status_filter: Optional[str] = Query(default=None, alias="status"),
    search: Optional[str] = None,
) -> list[dict[str, Any]]:
    sql = """
        SELECT e.*, d.code AS department_code, d.name AS department_name
        FROM employees e
        JOIN departments d ON d.id = e.department_id
        WHERE 1=1
    """
    params: list[Any] = []
    if department_id:
        sql += " AND e.department_id = ?"
        params.append(department_id)
    if integration_role:
        sql += " AND e.integration_role = ?"
        params.append(integration_role)
    if labor_category:
        sql += " AND e.labor_category = ?"
        params.append(labor_category)
    if status_filter:
        sql += " AND e.status = ?"
        params.append(status_filter)
    if search:
        sql += " AND (e.full_name LIKE ? OR e.employee_code LIKE ? OR e.position_title LIKE ?)"
        like = f"%{search}%"
        params.extend([like, like, like])
    sql += " ORDER BY e.employee_code"
    with db_session() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


@router.post("/api/v1/employees", status_code=201, tags=["Internal HRM - Karyawan"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def create_employee(payload: EmployeeCreate) -> dict[str, Any]:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    labor_cat = payload.labor_category or infer_labor_category(payload.position_title, payload.integration_role)
    with db_session() as conn:
        emp_code = payload.employee_code or _next_code(conn, "employees", "employee_code", "EMP-", 3)
        try:
            cur = conn.execute(
                """
                INSERT INTO employees (
                    employee_code, full_name, email, phone, department_id, position_title,
                    employment_type, integration_role, labor_category, status, join_date, base_salary,
                    fixed_allowance, overtime_rate, bank_name, bank_account, leave_quota, k3_expiry_date,
                    ptkp_status, npwp, bpjs_number, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    emp_code, payload.full_name, payload.email, payload.phone, payload.department_id,
                    payload.position_title, payload.employment_type, payload.integration_role, labor_cat, payload.status,
                    payload.join_date, payload.base_salary, payload.fixed_allowance, payload.overtime_rate,
                    payload.bank_name, payload.bank_account, payload.leave_quota, payload.k3_expiry_date,
                    payload.ptkp_status, payload.npwp, payload.bpjs_number, payload.notes, now,
                ),
            )
            new_id = int(cur.lastrowid)
            row = conn.execute(
                """
                SELECT e.*, d.code AS department_code, d.name AS department_name
                FROM employees e JOIN departments d ON d.id = e.department_id
                WHERE e.id = ?
                """,
                (new_id,),
            ).fetchone()
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail=f"Kode karyawan, email, atau departemen tidak valid: {exc}")
    return dict(row)


@router.put("/api/v1/employees/{emp_id}", tags=["Internal HRM - Karyawan"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def update_employee(emp_id: int, payload: EmployeeUpdate) -> dict[str, Any]:
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    if not updates:
        raise HTTPException(status_code=400, detail="Tidak ada field yang diperbarui.")
    if updates.get("resign_date"):
        try:
            updates["resign_date"] = parse_date(updates["resign_date"]).isoformat()
        except ValueError:
            raise HTTPException(status_code=400, detail="Format tanggal keluar harus YYYY-MM-DD.")
    if updates.get("status") == "NONAKTIF" and not updates.get("resign_date"):
        # Tanpa tanggal keluar, karyawan dianggap keluar hari ini (gaji bulan berjalan dibayar prorata).
        updates["resign_date"] = date.today().isoformat()
    elif updates.get("status") in ("AKTIF", "CUTI"):
        updates.setdefault("resign_date", "")
    set_clause = ", ".join(f"{k} = ?" for k in updates.keys())
    params = list(updates.values()) + [emp_id]
    with db_session() as conn:
        try:
            cur = conn.execute(f"UPDATE employees SET {set_clause} WHERE id = ?", params)
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail=f"Gagal memperbarui data karyawan: {exc}")
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Karyawan tidak ditemukan")
        row = conn.execute(
            """
            SELECT e.*, d.code AS department_code, d.name AS department_name
            FROM employees e JOIN departments d ON d.id = e.department_id
            WHERE e.id = ?
            """,
            (emp_id,),
        ).fetchone()
    return dict(row)


@router.delete("/api/v1/employees/{emp_id}", tags=["Internal HRM - Karyawan"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def deactivate_or_delete_employee(emp_id: int, resign_date: Optional[str] = None) -> dict[str, Any]:
    """Menonaktifkan karyawan (riwayat payroll tetap). Gaji bulan keluar tetap dibayar prorata s/d resign_date."""
    try:
        r_date = parse_date(resign_date).isoformat() if resign_date else date.today().isoformat()
    except ValueError:
        raise HTTPException(status_code=400, detail="Format tanggal keluar harus YYYY-MM-DD.")
    with db_session() as conn:
        cur = conn.execute(
            "UPDATE employees SET status = 'NONAKTIF', resign_date = ? WHERE id = ?", (r_date, emp_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Karyawan tidak ditemukan")
    return {"message": "Status karyawan diubah menjadi NONAKTIF", "id": emp_id, "resign_date": r_date}


# ==============================================================================
# ABSENSI, LEMBUR & CUTI
# ==============================================================================

@router.get("/api/v1/attendance", tags=["Internal HRM - Absensi & Cuti"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def list_attendance(period: Optional[str] = None) -> list[dict[str, Any]]:
    sql = """
        SELECT a.*, e.employee_code, e.full_name, d.name AS department_name
        FROM attendance_logs a
        JOIN employees e ON e.id = a.employee_id
        JOIN departments d ON d.id = e.department_id
        WHERE 1=1
    """
    params: list[Any] = []
    if period:
        sql += " AND a.work_date LIKE ?"
        params.append(f"{period}-%")
    sql += " ORDER BY a.work_date DESC, e.employee_code"
    with db_session() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


@router.post("/api/v1/attendance", status_code=201, tags=["Internal HRM - Absensi & Cuti"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def upsert_attendance(payload: AttendanceCreate) -> dict[str, Any]:
    with db_session() as conn:
        try:
            conn.execute(
                """
                INSERT INTO attendance_logs (employee_id, work_date, status, shift_code, regular_hours, overtime_hours, source, note)
                VALUES (?, ?, ?, ?, ?, ?, 'INTERNAL', ?)
                ON CONFLICT(employee_id, work_date, source)
                DO UPDATE SET status = excluded.status,
                              shift_code = excluded.shift_code,
                              regular_hours = excluded.regular_hours,
                              overtime_hours = excluded.overtime_hours,
                              note = excluded.note
                """,
                (payload.employee_id, payload.work_date, payload.status, payload.shift_code, payload.regular_hours, payload.overtime_hours, payload.note),
            )
            row = conn.execute(
                """
                SELECT a.*, e.employee_code, e.full_name
                FROM attendance_logs a JOIN employees e ON e.id = a.employee_id
                WHERE a.employee_id = ? AND a.work_date = ? AND a.source = 'INTERNAL'
                """,
                (payload.employee_id, payload.work_date),
            ).fetchone()
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=400, detail="employee_id tidak valid")
    return dict(row)


@router.post("/api/v1/attendance/sync-scm", tags=["Internal HRM - Absensi & Cuti"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def sync_overtime_from_scm(period: str = DEFAULT_PERIOD) -> dict[str, Any]:
    """Menarik catatan jam lembur operasional dari server SCM (Kelompok 8)."""
    res = fetch_scm_overtime(period)
    if not res["success"]:
        raise HTTPException(status_code=502, detail=res)
    return res


@router.get("/api/v1/leaves", tags=["Internal HRM - Absensi & Cuti"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def list_leaves() -> list[dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT l.*, e.employee_code, e.full_name, e.leave_quota, d.name AS department_name
            FROM leave_requests l
            JOIN employees e ON e.id = l.employee_id
            JOIN departments d ON d.id = e.department_id
            ORDER BY CASE l.status WHEN 'PENDING' THEN 0 ELSE 1 END, l.id DESC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def _create_leave_request_for_employee(
    employee_id: int,
    leave_type: str,
    start_date: str,
    end_date: str,
    reason: str,
) -> dict[str, Any]:
    """Membuat pengajuan cuti dengan validasi hari kerja Senin–Jumat, bentrok tanggal, dan kuota."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        start_d, end_d = parse_date(start_date), parse_date(end_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Format tanggal cuti harus YYYY-MM-DD.")
    if end_d < start_d:
        raise HTTPException(status_code=400, detail="Tanggal selesai cuti tidak boleh sebelum tanggal mulai.")
    days_count = count_working_days(start_d, end_d)
    if days_count == 0:
        raise HTTPException(status_code=400, detail="Rentang cuti tidak mengandung hari kerja (Senin–Jumat).")
    with db_session() as conn:
        emp = conn.execute("SELECT leave_quota FROM employees WHERE id = ?", (employee_id,)).fetchone()
        if not emp:
            raise HTTPException(status_code=404, detail="Karyawan tidak ditemukan")
        overlap = conn.execute(
            """
            SELECT id, start_date, end_date, status FROM leave_requests
            WHERE employee_id = ? AND status IN ('PENDING', 'APPROVED') AND start_date <= ? AND end_date >= ?
            ORDER BY id LIMIT 1
            """,
            (employee_id, end_d.isoformat(), start_d.isoformat()),
        ).fetchone()
        if overlap:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Tanggal bertabrakan dengan pengajuan cuti #{overlap['id']} "
                    f"({overlap['start_date']} s/d {overlap['end_date']}, {overlap['status']})."
                ),
            )
        if leave_type == "TAHUNAN" and days_count > emp["leave_quota"]:
            raise HTTPException(status_code=400, detail=f"Sisa kuota cuti ({emp['leave_quota']} hari) tidak mencukupi untuk {days_count} hari kerja.")
        cur = conn.execute(
            """
            INSERT INTO leave_requests (employee_id, leave_type, start_date, end_date, days_count, reason, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?)
            """,
            (employee_id, leave_type, start_d.isoformat(), end_d.isoformat(), days_count, reason, now),
        )
        row = conn.execute("SELECT * FROM leave_requests WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


@router.post("/api/v1/leaves", status_code=201, tags=["Internal HRM - Absensi & Cuti"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def create_leave_request(payload: LeaveCreate) -> dict[str, Any]:
    return _create_leave_request_for_employee(
        payload.employee_id, payload.leave_type, payload.start_date, payload.end_date, payload.reason,
    )


@router.patch("/api/v1/leaves/{leave_id}", tags=["Internal HRM - Absensi & Cuti"])
def decide_leave_request(
    leave_id: int,
    payload: LeaveDecision,
    user: dict[str, Any] = Depends(require_roles("HR_MANAGER")),
) -> dict[str, Any]:
    reviewer = user.get("display_name") or payload.reviewed_by if payload.reviewed_by == "HR Manager" else payload.reviewed_by
    with db_session() as conn:
        leave = conn.execute("SELECT * FROM leave_requests WHERE id = ?", (leave_id,)).fetchone()
        if not leave:
            raise HTTPException(status_code=404, detail="Pengajuan cuti tidak ditemukan")
        if leave["status"] != "PENDING":
            raise HTTPException(status_code=400, detail=f"Pengajuan sudah diputuskan ({leave['status']}).")

        if payload.status == "APPROVED" and leave["leave_type"] == "TAHUNAN":
            conn.execute(
                "UPDATE employees SET leave_quota = MAX(0, leave_quota - ?) WHERE id = ?",
                (leave["days_count"], leave["employee_id"]),
            )
        conn.execute(
            "UPDATE leave_requests SET status = ?, reviewed_by = ? WHERE id = ?",
            (payload.status, reviewer, leave_id),
        )
        days_written = 0
        if payload.status == "APPROVED":
            # Cuti disetujui langsung tercatat di absensi (CUTI / SAKIT) per hari kerja.
            days_written = write_leave_to_attendance(conn, leave)
        updated = conn.execute("SELECT * FROM leave_requests WHERE id = ?", (leave_id,)).fetchone()
    result = dict(updated)
    result["attendance_days_written"] = days_written
    return result


# ==============================================================================
# REKRUTMEN & MANPOWER REQUEST (Terintegrasi dengan SCM & Keuangan)
# ==============================================================================

@router.get("/api/v1/manpower-requests", tags=["Internal HRM - Rekrutmen"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def list_manpower_requests() -> list[dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT mr.*, d.code AS department_code, d.name AS department_name, d.cost_center,
                   (SELECT COUNT(*) FROM applicants a WHERE a.manpower_request_id = mr.id) AS applicant_count,
                   (SELECT COUNT(*) FROM applicants a WHERE a.manpower_request_id = mr.id AND a.stage = 'HIRED') AS hired_count
            FROM manpower_requests mr
            JOIN departments d ON d.id = mr.department_id
            ORDER BY mr.id DESC
            """
        ).fetchall()
    return [dict(r) for r in rows]


@router.post("/api/v1/manpower-requests", status_code=201, tags=["Internal HRM - Rekrutmen"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def create_manpower_request(payload: ManpowerRequestCreate) -> dict[str, Any]:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db_session() as conn:
        dept_id = payload.department_id
        if not dept_id and payload.cost_center:
            drow = conn.execute("SELECT id FROM departments WHERE cost_center = ? ORDER BY id LIMIT 1", (payload.cost_center,)).fetchone()
            if drow:
                dept_id = int(drow["id"])
        if not dept_id:
            drow = conn.execute("SELECT id FROM departments ORDER BY id LIMIT 1").fetchone()
            dept_id = int(drow["id"])
        req_code = _next_code(conn, "manpower_requests", "request_code", "MR-2026-", 3)
        cur = conn.execute(
            """
            INSERT INTO manpower_requests (
                request_code, requester_system, department_id, position_title,
                headcount, estimated_salary, period, reason, finance_budget_status, hiring_status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'BELUM_CEK', 'OPEN', ?)
            """,
            (
                req_code, payload.requester_system, dept_id, payload.position_title,
                payload.headcount, payload.estimated_salary, payload.period, payload.reason, now,
            ),
        )
        row = conn.execute(
            """
            SELECT mr.*, d.code AS department_code, d.name AS department_name, d.cost_center
            FROM manpower_requests mr
            JOIN departments d ON d.id = mr.department_id
            WHERE mr.id = ?
            """,
            (cur.lastrowid,),
        ).fetchone()
    return dict(row)


@router.get("/api/v1/budgets/{cost_center}/remaining", tags=["Internal HRM - Rekrutmen"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def get_budget_remaining(cost_center: str, period: str = DEFAULT_PERIOD) -> dict[str, Any]:
    """Memeriksa sisa anggaran cost center tertentu di Sistem Keuangan (Kelompok 2)."""
    res = check_budget_remaining_from_finance(cost_center, period)
    if not res["success"]:
        code = res["status_code"] if res["status_code"] in (400, 404, 409, 422) else 502
        raise HTTPException(status_code=code, detail=res.get("error") or res)
    return res["data"]


@router.post("/api/v1/manpower-requests/{req_id}/check-budget", tags=["Internal HRM - Rekrutmen"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def check_manpower_budget(req_id: int) -> dict[str, Any]:
    """Mengajukan BudgetReservation rekrutmen ke Sistem Keuangan (Kelompok 2)."""
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT mr.*, d.code AS department_code, d.cost_center
            FROM manpower_requests mr
            JOIN departments d ON d.id = mr.department_id
            WHERE mr.id = ?
            """,
            (req_id,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Manpower request tidak ditemukan")
    res = request_recruitment_budget_from_finance(dict(row))
    if not res["success"]:
        code = res["status_code"] if res["status_code"] in (400, 409, 422) else 502
        raise HTTPException(status_code=code, detail=res.get("error") or res)
    return res


@router.get("/api/v1/applicants", tags=["Internal HRM - Rekrutmen"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def list_applicants() -> list[dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT a.*, mr.request_code, mr.position_title, mr.department_id, mr.estimated_salary,
                   mr.requester_system, mr.finance_budget_status, mr.headcount,
                   (SELECT COUNT(*) FROM applicants x WHERE x.manpower_request_id = mr.id AND x.stage = 'HIRED') AS hired_count,
                   d.name AS department_name
            FROM applicants a
            JOIN manpower_requests mr ON mr.id = a.manpower_request_id
            JOIN departments d ON d.id = mr.department_id
            ORDER BY a.id DESC
            """
        ).fetchall()
    return [dict(r) for r in rows]


@router.post("/api/v1/applicants", status_code=201, tags=["Internal HRM - Rekrutmen"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def create_applicant(payload: ApplicantCreate) -> dict[str, Any]:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db_session() as conn:
        mr = conn.execute("SELECT id FROM manpower_requests WHERE id = ?", (payload.manpower_request_id,)).fetchone()
        if not mr:
            raise HTTPException(status_code=404, detail="Lowongan manpower request tidak ditemukan")
        cur = conn.execute(
            """
            INSERT INTO applicants (manpower_request_id, full_name, email, phone, skills, stage, created_at)
            VALUES (?, ?, ?, ?, ?, 'APPLIED', ?)
            """,
            (payload.manpower_request_id, payload.full_name, payload.email, payload.phone, payload.skills, now),
        )
        row = conn.execute("SELECT * FROM applicants WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


ONBOARDING_FIELD_LABELS = {
    "offered_salary": "gaji aktual hasil offering",
    "start_date": "tanggal mulai kerja",
    "bank_name": "nama bank",
    "bank_account": "nomor rekening",
    "npwp": "NPWP",
    "bpjs_number": "nomor BPJS",
}


@router.patch("/api/v1/applicants/{app_id}/stage", tags=["Internal HRM - Rekrutmen"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def update_applicant_stage(app_id: int, payload: ApplicantStageUpdate) -> dict[str, Any]:
    """Memperbarui tahap pelamar; HIRED = onboarding jadi karyawan, dengan guard anggaran, kuota, dan data offering."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db_session() as conn:
        app_row = conn.execute(
            """
            SELECT a.*, mr.department_id, mr.position_title, mr.estimated_salary, mr.headcount, mr.requester_system,
                   mr.request_code, mr.finance_budget_status
            FROM applicants a
            JOIN manpower_requests mr ON mr.id = a.manpower_request_id
            WHERE a.id = ?
            """,
            (app_id,),
        ).fetchone()
        if not app_row:
            raise HTTPException(status_code=404, detail="Pelamar tidak ditemukan")
        if app_row["stage"] == "HIRED" and payload.stage != "HIRED":
            raise HTTPException(
                status_code=409,
                detail={"code": "ALREADY_HIRED", "message": "Pelamar sudah jadi karyawan; tahapnya tidak bisa diubah lagi."},
            )

        # Data offering disimpan di pelamar setiap kali dikirim (boleh dicicil di tahap OFFERED).
        offer = {
            "offered_salary": payload.offered_salary if payload.offered_salary is not None else app_row["offered_salary"],
            "start_date": (payload.start_date if payload.start_date is not None else app_row["start_date"]) or "",
            "bank_name": (payload.hire_bank_name or app_row["bank_name"] or "").strip(),
            "bank_account": (payload.hire_bank_account or app_row["bank_account"] or "").strip(),
            "npwp": (payload.npwp if payload.npwp is not None else app_row["npwp"] or "").strip(),
            "bpjs_number": (payload.bpjs_number if payload.bpjs_number is not None else app_row["bpjs_number"] or "").strip(),
        }
        offer["start_date"] = str(offer["start_date"]).strip()
        conn.execute(
            """
            UPDATE applicants SET offered_salary = ?, start_date = ?, ptkp_status = ?, bank_name = ?, bank_account = ?, npwp = ?, bpjs_number = ?
            WHERE id = ?
            """,
            (int(offer["offered_salary"] or 0), offer["start_date"], payload.ptkp_status, offer["bank_name"], offer["bank_account"],
             offer["npwp"], offer["bpjs_number"], app_id),
        )

        hired_code = app_row["hired_employee_code"]
        if payload.stage == "HIRED" and app_row["stage"] != "HIRED":
            budget_status = str(app_row["finance_budget_status"] or "BELUM_CEK")
            if budget_status != "APPROVED":
                conn.commit()  # data offering tetap tersimpan walau aktivasi ditolak
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "BUDGET_NOT_APPROVED",
                        "message": (
                            f"Belum bisa merekrut: anggaran {app_row['request_code']} belum disetujui Keuangan "
                            f"(status: {budget_status}). Ajukan reservasi anggaran dulu."
                        ),
                    },
                )
            hired_now = conn.execute(
                "SELECT COUNT(*) FROM applicants WHERE manpower_request_id = ? AND stage = 'HIRED'",
                (app_row["manpower_request_id"],),
            ).fetchone()[0]
            if hired_now >= int(app_row["headcount"]):
                conn.commit()
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "HEADCOUNT_FULL",
                        "message": f"Kuota {app_row['request_code']} sudah penuh ({hired_now}/{app_row['headcount']} orang).",
                    },
                )
            missing = [k for k, v in offer.items() if not v]
            start_d = None
            if offer["start_date"]:
                try:
                    start_d = parse_date(offer["start_date"])
                except ValueError:
                    missing.append("start_date")
            if missing:
                conn.commit()
                labels = [ONBOARDING_FIELD_LABELS[k] for k in dict.fromkeys(missing)]
                raise HTTPException(
                    status_code=422,
                    detail={
                        "code": "ONBOARDING_DATA_INCOMPLETE",
                        "message": "Karyawan tidak bisa diaktifkan. Lengkapi dulu: " + ", ".join(labels) + ".",
                        "missing": list(dict.fromkeys(missing)),
                    },
                )

            emp_code = _next_code(conn, "employees", "employee_code", "EMP-", 3)
            role = payload.hire_integration_role
            if role == "INTERNAL":
                if app_row["requester_system"] == "SCM":
                    role = "SCM_OPS"
                elif app_row["requester_system"] == "CRM":
                    role = "CRM_SALES"
            labor_cat = infer_labor_category(app_row["position_title"], role)
            try:
                conn.execute(
                    """
                    INSERT INTO employees (
                        employee_code, full_name, email, phone, department_id, position_title,
                        employment_type, integration_role, labor_category, status, join_date, base_salary,
                        fixed_allowance, overtime_rate, bank_name, bank_account, leave_quota, ptkp_status, npwp, bpjs_number,
                        notes, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'KONTRAK', ?, ?, 'AKTIF', ?, ?, 1000000, 55000, ?, ?, 12, ?, ?, ?, ?, ?)
                    """,
                    (
                        emp_code, app_row["full_name"], app_row["email"], app_row["phone"],
                        app_row["department_id"], app_row["position_title"], role, labor_cat,
                        start_d.isoformat() if start_d else offer["start_date"], int(offer["offered_salary"]),
                        offer["bank_name"], offer["bank_account"], payload.ptkp_status, offer["npwp"], offer["bpjs_number"],
                        f"Rekrutmen dari {app_row['requester_system']} ({app_row['request_code']})", now,
                    ),
                )
            except sqlite3.IntegrityError:
                raise HTTPException(status_code=409, detail=f"Email '{app_row['email']}' sudah terdaftar sebagai karyawan.")

            hired_code = emp_code
            new_mr_status = "FILLED" if hired_now + 1 >= int(app_row["headcount"]) else "INTERVIEW"
            conn.execute(
                "UPDATE manpower_requests SET hiring_status = ? WHERE id = ?",
                (new_mr_status, app_row["manpower_request_id"]),
            )

        conn.execute(
            "UPDATE applicants SET stage = ?, hired_employee_code = ? WHERE id = ?",
            (payload.stage, hired_code, app_id),
        )
        updated = conn.execute("SELECT * FROM applicants WHERE id = ?", (app_id,)).fetchone()
    return dict(updated)


# ==============================================================================
# PENGGAJIAN (PAYROLL ENGINE & INTEGRASI KEUANGAN / CRM / SCM)
# ==============================================================================

@router.get("/api/v1/payroll", tags=["Internal HRM - Payroll"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def get_all_payroll_runs() -> list[dict[str, Any]]:
    return list_payroll_runs()


@router.get("/api/v1/payroll/payslip/{item_id}", tags=["Internal HRM - Payroll"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def get_payslip(item_id: int) -> dict[str, Any]:
    item = get_payslip_item(item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Slip gaji tidak ditemukan")
    # Slip diterbitkan per karyawan: cukup baris karyawan ini yang PAID, tidak menunggu satu batch.
    if item.get("payment_status") != "PAID":
        raise HTTPException(
            status_code=422,
            detail={
                "code": "PAYSLIP_NOT_PAID",
                "message": (
                    "Slip gaji baru dapat diterbitkan setelah gaji karyawan ini dibayar Keuangan "
                    f"(status bayar: {item.get('payment_status') or 'UNPAID'}, status batch: {item['batch_status']})."
                ),
            },
        )
    return item


@router.get("/api/v1/payroll/{period}", tags=["Internal HRM - Payroll"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def get_payroll_by_period(period: str) -> dict[str, Any]:
    run = get_payroll_run(period)
    if not run:
        return {"period": period, "exists": False, "items": []}
    return {"exists": True, **run}


@router.post("/api/v1/payroll/generate", tags=["Internal HRM - Payroll"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def api_generate_payroll(payload: PayrollGenerateRequest) -> dict[str, Any]:
    try:
        return generate_payroll(payload.period, sync_external=payload.sync_external)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/v1/payroll/{period}/submit-finance", tags=["Internal HRM - Payroll"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def api_submit_payroll_to_finance(period: str) -> dict[str, Any]:
    run = get_payroll_run(period)
    if not run:
        raise HTTPException(status_code=404, detail=f"Payroll periode {period} belum di-generate.")
    res = submit_payroll_to_finance(run, run["items"])
    if not res["success"]:
        code = res["status_code"] if res["status_code"] in (400, 409, 422) else 502
        raise HTTPException(status_code=code, detail=res.get("error") or res)
    return res


@router.post("/api/v1/payroll/{period}/sync-finance-status", tags=["Internal HRM - Payroll"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def api_sync_payroll_finance_status(period: str) -> dict[str, Any]:
    run = get_payroll_run(period)
    if not run:
        raise HTTPException(status_code=404, detail=f"Payroll periode {period} tidak ditemukan.")
    res = poll_payroll_status_from_finance(run["batch_code"])
    if not res["success"]:
        code = res["status_code"] if res["status_code"] in (400, 404, 409, 422) else 502
        raise HTTPException(status_code=code, detail=res.get("error") or res)
    return res


# ==============================================================================
# SISTEM BONUS & INSENTIF (Opsi 1-3 + Verifikasi Keuangan)
# ==============================================================================

@router.get("/api/v1/bonus", tags=["Internal HRM - Bonus & Insentif"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def get_all_bonus_runs() -> list[dict[str, Any]]:
    return list_bonus_runs()


@router.get("/api/v1/bonus/{period}", tags=["Internal HRM - Bonus & Insentif"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def get_bonus_by_period(period: str) -> dict[str, Any]:
    run = get_bonus_run(period)
    if not run:
        return {"period": period, "exists": False, "items": []}
    return {"exists": True, **run}


@router.post("/api/v1/bonus/generate", tags=["Internal HRM - Bonus & Insentif"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def api_generate_bonus(payload: BonusGenerateRequest) -> dict[str, Any]:
    try:
        return generate_bonus_run(payload.period, sync_external=payload.sync_external)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.patch("/api/v1/bonus/{period}/items/{item_id}/kpi", tags=["Internal HRM - Bonus & Insentif"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def api_update_bonus_kpi(period: str, item_id: int, payload: BonusKpiUpdateRequest) -> dict[str, Any]:
    try:
        return update_bonus_item_kpi(period, item_id, payload.kpi_score, payload.followup_note)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/v1/bonus/{period}/verify-finance", tags=["Internal HRM - Bonus & Insentif"], dependencies=[Depends(require_roles("HR_MANAGER"))])
@router.post("/api/v1/bonus/{period}/request-approval", tags=["Internal HRM - Bonus & Insentif"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def api_verify_bonus_finance(period: str) -> dict[str, Any]:
    """Mengajukan persetujuan + reservasi anggaran bonus ke Keuangan (bukan sekadar cek sisa saldo)."""
    try:
        res = verify_bonus_with_finance(period)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not res["success"]:
        raise HTTPException(status_code=502, detail=res.get("error") or res)
    return res


# ==============================================================================
# INTEGRATION HUB (Koneksi Mitra Ngrok, Kredensial Inbound, & Logs)
# ==============================================================================

SECRET_COLUMNS = ("client_secret", "api_key_value")


def _public_partner(row: dict[str, Any]) -> dict[str, Any]:
    """Kredensial keluar tetap tersimpan untuk dipakai adapter, tetapi tidak pernah dikembalikan API."""
    data = dict(row)
    data["endpoints"] = json.loads(data["endpoints_json"])
    data["field_mapping"] = json.loads(data["field_mapping_json"])
    for column in SECRET_COLUMNS:
        data[column] = ""
        data[f"{column}_set"] = bool(row.get(column))
    return data


@router.get("/api/v1/integration/partners", tags=["Internal HRM - Integration Hub"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def list_partners() -> list[dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute("SELECT * FROM integration_partners ORDER BY group_label").fetchall()
    return [_public_partner(dict(r)) for r in rows]


@router.put("/api/v1/integration/partners/{partner_key}", tags=["Internal HRM - Integration Hub"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def update_partner(partner_key: str, payload: PartnerConfigUpdate) -> dict[str, Any]:
    with db_session() as conn:
        existing = conn.execute(
            "SELECT * FROM integration_partners WHERE partner_key = ?", (partner_key,)
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Partner tidak ditemukan")

        # Kredensial kosong berarti "pertahankan yang tersimpan": UI tidak pernah menerima nilai lama,
        # jadi mengirim kosong mustahil berarti menghapus kecuali memang disengaja.
        conn.execute(
            """
            UPDATE integration_partners
            SET partner_name = COALESCE(?, partner_name),
                base_url = ?, auth_type = ?, token_endpoint = ?,
                client_id = ?, client_secret = COALESCE(NULLIF(?, ''), client_secret),
                api_key_header = ?, api_key_value = COALESCE(NULLIF(?, ''), api_key_value),
                endpoints_json = ?, field_mapping_json = ?, is_active = ?
            WHERE partner_key = ?
            """,
            (
                payload.partner_name,
                payload.base_url.rstrip("/"),
                payload.auth_type,
                payload.token_endpoint,
                payload.client_id,
                payload.client_secret,
                payload.api_key_header,
                payload.api_key_value,
                json.dumps(payload.endpoints),
                json.dumps(payload.field_mapping),
                1 if payload.is_active else 0,
                partner_key,
            ),
        )
        updated = dict(conn.execute("SELECT * FROM integration_partners WHERE partner_key = ?", (partner_key,)).fetchone())
    invalidate_partner_token_cache(partner_key)
    return _public_partner(updated)


@router.post("/api/v1/integration/partners/{partner_key}/health", tags=["Internal HRM - Integration Hub"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def check_single_partner_health(partner_key: str) -> dict[str, Any]:
    try:
        return check_partner_health(partner_key)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/api/v1/integration/partners/health-all", tags=["Internal HRM - Integration Hub"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def check_all_partners_health() -> list[dict[str, Any]]:
    return [check_partner_health(k) for k in ("keuangan", "crm", "scm")]


@router.get("/api/v1/integration/partners/{partner_key}/preview", tags=["Internal HRM - Integration Hub"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def preview_partner_data(
    partner_key: str,
    period: str = Query(default=DEFAULT_PERIOD),
    limit: int = Query(default=10, ge=1, le=50),
) -> dict[str, Any]:
    try:
        return fetch_partner_data_preview(partner_key, period=period, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/api/v1/integration/clients", tags=["Internal HRM - Integration Hub"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def list_inbound_clients() -> list[dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            "SELECT client_id, partner_name, allowed_scopes, is_active, created_at, client_secret"
            " FROM api_clients ORDER BY client_id"
        ).fetchall()
    return [{**dict(r), "client_secret_set": bool(r["client_secret"]), "client_secret": None}
            for r in rows]


@router.post("/api/v1/integration/clients", status_code=201, tags=["Internal HRM - Integration Hub"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def create_inbound_client(payload: InboundClientCreate) -> dict[str, Any]:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db_session() as conn:
        try:
            conn.execute(
                """
                INSERT INTO api_clients (client_id, client_secret, partner_name, allowed_scopes, is_active, created_at)
                VALUES (?, ?, ?, ?, 1, ?)
                """,
                (payload.client_id, hash_secret(payload.client_secret), payload.partner_name,
                 payload.allowed_scopes, now),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=409, detail="client_id sudah terdaftar")
    # Plaintext dikembalikan sekali di sini; GET tidak pernah menampilkannya lagi.
    return {"client_id": payload.client_id, "client_secret": payload.client_secret,
            "partner_name": payload.partner_name, "is_active": 1}


@router.delete("/api/v1/integration/clients/{client_id}", tags=["Internal HRM - Integration Hub"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def delete_inbound_client(client_id: str) -> dict[str, Any]:
    with db_session() as conn:
        cur = conn.execute("DELETE FROM api_clients WHERE client_id = ?", (client_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Client tidak ditemukan")
    return {"deleted": client_id}


@router.get("/api/v1/integration/logs", tags=["Internal HRM - Integration Hub"], dependencies=[Depends(require_roles("HR_MANAGER"))])
def list_integration_logs(limit: int = Query(default=50, ge=1, le=200)) -> list[dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            "SELECT * FROM integration_logs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


# ==============================================================================
# SURAT PERINGATAN (INTERNAL HR) & PORTAL MANDIRI KARYAWAN (TANPA PANGGILAN MITRA)
# ==============================================================================

def _portal_employee_or_404(user: dict[str, Any]) -> dict[str, Any]:
    emp = resolve_employee_for_user(user)
    if not emp:
        raise HTTPException(status_code=404, detail="Profil karyawan untuk akun ini tidak ditemukan.")
    return emp


@router.get("/api/v1/warnings", tags=["Internal HRM - Karyawan"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def list_warning_letters(employee_id: Optional[int] = None) -> list[dict[str, Any]]:
    sql = """
        SELECT w.*, e.employee_code, e.full_name, d.name AS department_name
        FROM warning_letters w
        JOIN employees e ON e.id = w.employee_id
        JOIN departments d ON d.id = e.department_id
        WHERE 1=1
    """
    params: list[Any] = []
    if employee_id is not None:
        sql += " AND w.employee_id = ?"
        params.append(employee_id)
    sql += " ORDER BY w.issued_date DESC, w.id DESC"
    with db_session() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


@router.post("/api/v1/warnings", status_code=201, tags=["Internal HRM - Karyawan"])
def create_warning_letter(
    payload: WarningLetterCreate,
    user: dict[str, Any] = Depends(require_roles("HR_MANAGER", "HR_ADMIN")),
) -> dict[str, Any]:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        issued = parse_date(payload.issued_date).isoformat()
        valid_until = parse_date(payload.valid_until).isoformat() if payload.valid_until.strip() else ""
    except ValueError:
        raise HTTPException(status_code=400, detail="Format tanggal Surat Peringatan harus YYYY-MM-DD.")
    if valid_until and valid_until < issued:
        raise HTTPException(status_code=400, detail="Tanggal berlaku sampai tidak boleh sebelum tanggal terbit.")

    with db_session() as conn:
        emp = conn.execute("SELECT id FROM employees WHERE id = ?", (payload.employee_id,)).fetchone()
        if not emp:
            raise HTTPException(status_code=404, detail="Karyawan tidak ditemukan")
        letter_num = _next_code(conn, "warning_letters", "letter_number", "SP-2026-", 3)
        cur = conn.execute(
            """
            INSERT INTO warning_letters (
                letter_number, employee_id, sp_level, issued_date, valid_until,
                reason, description, status, issued_by, acknowledged_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'AKTIF', ?, '', ?)
            """,
            (
                letter_num,
                payload.employee_id,
                payload.sp_level,
                issued,
                valid_until,
                payload.reason.strip(),
                payload.description.strip(),
                user.get("display_name") or user.get("username") or "HR",
                now,
            ),
        )
        row = conn.execute(
            """
            SELECT w.*, e.employee_code, e.full_name, d.name AS department_name
            FROM warning_letters w
            JOIN employees e ON e.id = w.employee_id
            JOIN departments d ON d.id = e.department_id
            WHERE w.id = ?
            """,
            (cur.lastrowid,),
        ).fetchone()
    return dict(row)


@router.patch("/api/v1/warnings/{warning_id}", tags=["Internal HRM - Karyawan"], dependencies=[Depends(require_roles("HR_MANAGER", "HR_ADMIN"))])
def update_warning_letter_status(warning_id: int, payload: WarningLetterUpdate) -> dict[str, Any]:
    with db_session() as conn:
        cur = conn.execute(
            "UPDATE warning_letters SET status = ? WHERE id = ?",
            (payload.status, warning_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Surat Peringatan tidak ditemukan")
        row = conn.execute("SELECT * FROM warning_letters WHERE id = ?", (warning_id,)).fetchone()
    return dict(row)


@router.get("/api/v1/portal/dashboard", tags=["Portal Mandiri Karyawan"])
def get_employee_portal_dashboard(
    period: str = Query(default=DEFAULT_PERIOD),
    user: dict[str, Any] = Depends(require_roles("EMPLOYEE")),
) -> dict[str, Any]:
    if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", period):
        raise HTTPException(status_code=400, detail="Periode harus berformat YYYY-MM.")
    emp = _portal_employee_or_404(user)
    data = build_employee_portal_data(int(emp["id"]), period)
    if not data:
        raise HTTPException(status_code=404, detail="Data karyawan tidak ditemukan.")
    return data


@router.post("/api/v1/portal/leaves", status_code=201, tags=["Portal Mandiri Karyawan"])
def create_portal_leave_request(
    payload: PortalLeaveCreate,
    user: dict[str, Any] = Depends(require_roles("EMPLOYEE")),
) -> dict[str, Any]:
    emp = _portal_employee_or_404(user)
    return _create_leave_request_for_employee(
        int(emp["id"]), payload.leave_type, payload.start_date, payload.end_date, payload.reason
    )


@router.get("/api/v1/portal/payslip/{item_id}", tags=["Portal Mandiri Karyawan"])
def get_portal_payslip(
    item_id: int,
    user: dict[str, Any] = Depends(require_roles("EMPLOYEE")),
) -> dict[str, Any]:
    emp = _portal_employee_or_404(user)
    item = get_payslip_item(item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Slip gaji tidak ditemukan.")
    if int(item["employee_id"]) != int(emp["id"]):
        raise HTTPException(status_code=403, detail="Anda tidak memiliki akses ke slip gaji karyawan lain.")
    if item.get("payment_status") != "PAID":
        raise HTTPException(
            status_code=422,
            detail={
                "code": "PAYSLIP_NOT_PAID",
                "message": (
                    "Slip gaji baru dapat dibuka setelah gaji Anda dibayarkan oleh Keuangan "
                    f"(status bayar: {item.get('payment_status') or 'UNPAID'})."
                ),
            },
        )
    return item


@router.post("/api/v1/portal/warnings/{warning_id}/acknowledge", tags=["Portal Mandiri Karyawan"])
def acknowledge_portal_warning(
    warning_id: int,
    user: dict[str, Any] = Depends(require_roles("EMPLOYEE")),
) -> dict[str, Any]:
    emp = _portal_employee_or_404(user)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db_session() as conn:
        row = conn.execute("SELECT * FROM warning_letters WHERE id = ?", (warning_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Surat Peringatan tidak ditemukan.")
        if int(row["employee_id"]) != int(emp["id"]):
            raise HTTPException(status_code=403, detail="Anda tidak memiliki akses ke Surat Peringatan ini.")
        if not str(row["acknowledged_at"] or "").strip():
            conn.execute(
                "UPDATE warning_letters SET acknowledged_at = ? WHERE id = ?",
                (now, warning_id),
            )
            row = conn.execute("SELECT * FROM warning_letters WHERE id = ?", (warning_id,)).fetchone()
    return dict(row)


