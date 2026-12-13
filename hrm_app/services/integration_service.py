"""Adapter Integrasi Lintas Kelompok (Keuangan Kel. 2, CRM Kel. 7, SCM Kel. 8)."""
import json
import time
import uuid
from datetime import datetime
from typing import Any

import requests

from hrm_app.auth import record_integration_log
from hrm_app.config import DEFAULT_PERIOD
from hrm_app.database import db_session
from hrm_app.services.payment_status import apply_item_payment_status
from hrm_app.services.workdays import period_bounds, working_days

# Cache token outbound sementara di memori agar tidak selalu meminta token baru
_OUTBOUND_TOKEN_CACHE: dict[str, dict[str, Any]] = {}


def _get_partner(partner_key: str) -> dict[str, Any]:
    with db_session() as conn:
        row = conn.execute(
            "SELECT * FROM integration_partners WHERE partner_key = ?",
            (partner_key,),
        ).fetchone()
    if not row:
        raise ValueError(f"Konfigurasi partner '{partner_key}' tidak ditemukan.")
    data = dict(row)
    data["endpoints"] = json.loads(data["endpoints_json"])
    data["field_mapping"] = json.loads(data["field_mapping_json"])
    return data


def _build_auth_headers(partner: dict[str, Any], force_refresh: bool = False) -> dict[str, str]:
    headers = {
        "ngrok-skip-browser-warning": "true",
        "Accept": "application/json",
    }
    auth_type = partner.get("auth_type", "NONE")
    if auth_type == "API_KEY":
        h_name = partner.get("api_key_header") or "X-API-Key"
        headers[h_name] = partner.get("api_key_value") or ""
        return headers

    if auth_type == "OAUTH_BEARER":
        pkey = partner["partner_key"]
        cached = _OUTBOUND_TOKEN_CACHE.get(pkey)
        if not force_refresh and cached and cached["exp"] > time.time() + 10:
            headers["Authorization"] = f"Bearer {cached['token']}"
            return headers

        base_url = partner["base_url"].rstrip("/")
        tok_ep = "/" + partner.get("token_endpoint", "/oauth/token").lstrip("/")
        token_url = f"{base_url}{tok_ep}"
        t0 = time.perf_counter()
        try:
            resp = requests.post(
                token_url,
                json={
                    "client_id": partner.get("client_id", ""),
                    "client_secret": partner.get("client_secret", ""),
                },
                headers={"ngrok-skip-browser-warning": "true"},
                timeout=8,
            )
            ms = int((time.perf_counter() - t0) * 1000)
            if resp.status_code == 200:
                payload = resp.json()
                token = payload.get("access_token", "")
                ttl = int(payload.get("expires_in", 600))
                _OUTBOUND_TOKEN_CACHE[pkey] = {"token": token, "exp": time.time() + ttl}
                headers["Authorization"] = f"Bearer {token}"
                record_integration_log(
                    "OUTBOUND", pkey, "POST", token_url, 200, ms,
                    f"Minta token client_id={partner.get('client_id')}",
                    "Token Bearer diterima", True,
                )
            else:
                record_integration_log(
                    "OUTBOUND", pkey, "POST", token_url, resp.status_code, ms,
                    f"Minta token client_id={partner.get('client_id')}",
                    resp.text[:250], False,
                )
        except requests.RequestException as exc:
            ms = int((time.perf_counter() - t0) * 1000)
            record_integration_log(
                "OUTBOUND", pkey, "POST", token_url, 503, ms,
                f"Minta token client_id={partner.get('client_id')}",
                f"Koneksi gagal: {exc}", False,
            )
    return headers


def _request_partner_url(
    partner: dict[str, Any],
    method: str,
    url: str,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    require_auth: bool = True,
    extra_headers: dict[str, str] | None = None,
) -> tuple[bool, int, Any]:
    """Menjalankan request HTTP ke mitra dengan retry OAuth 401 dan pencatatan audit log."""
    partner_key = partner["partner_key"]
    req_id = (extra_headers or {}).get("X-Request-ID") or str(uuid.uuid4())
    headers = (
        _build_auth_headers(partner)
        if require_auth
        else {"ngrok-skip-browser-warning": "true", "Accept": "application/json"}
    )
    if extra_headers:
        for k, v in extra_headers.items():
            if k.lower() != "authorization":
                headers[k] = v
    headers.setdefault("X-Request-ID", req_id)

    t0 = time.perf_counter()
    try:
        resp = requests.request(
            method=method.upper(),
            url=url,
            headers=headers,
            params=params,
            json=json_body,
            timeout=10,
        )
        # Retry satu kali jika token kedaluwarsa (401) pada OAUTH_BEARER
        if resp.status_code == 401 and require_auth and partner.get("auth_type") == "OAUTH_BEARER":
            headers = _build_auth_headers(partner, force_refresh=True)
            if extra_headers:
                for k, v in extra_headers.items():
                    if k.lower() != "authorization":
                        headers[k] = v
            headers.setdefault("X-Request-ID", req_id)
            resp = requests.request(
                method=method.upper(),
                url=url,
                headers=headers,
                params=params,
                json=json_body,
                timeout=10,
            )

        ms = int((time.perf_counter() - t0) * 1000)
        try:
            body_data = resp.json() if resp.content else {}
        except ValueError:
            body_data = {"raw": resp.text[:300]}

        ok = 200 <= resp.status_code < 300
        req_sum = json.dumps(json_body or params or {}, ensure_ascii=False)
        res_sum = json.dumps(body_data, ensure_ascii=False)
        record_integration_log(
            "OUTBOUND", partner_key, method.upper(), url, resp.status_code,
            ms, req_sum, res_sum, ok,
        )
        return ok, resp.status_code, body_data
    except requests.RequestException as exc:
        ms = int((time.perf_counter() - t0) * 1000)
        err = {"error": f"Tidak dapat terhubung ke {partner['partner_name']} ({url}): {exc}"}
        record_integration_log(
            "OUTBOUND", partner_key, method.upper(), url, 503, ms,
            json.dumps(json_body or params or {}, ensure_ascii=False), str(exc), False,
        )
        return False, 503, err


def _call_partner(
    partner_key: str,
    method: str,
    endpoint_key: str,
    path_params: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    require_auth: bool = True,
    extra_headers: dict[str, str] | None = None,
) -> tuple[bool, int, Any, dict[str, Any]]:
    """Memanggil API sistem mitra dengan pencatatan log dan dukungan adapter mapping."""
    partner = _get_partner(partner_key)
    if not partner["is_active"]:
        return False, 503, {"error": f"Integrasi {partner_key} sedang dinonaktifkan."}, partner

    ep_template = partner["endpoints"].get(endpoint_key)
    if not ep_template:
        return False, 400, {"error": f"Endpoint '{endpoint_key}' belum dikonfigurasi."}, partner

    ep_path = ep_template.format(**(path_params or {}))
    url = f"{partner['base_url'].rstrip('/')}/{ep_path.lstrip('/')}"
    ok, code, body_data = _request_partner_url(
        partner=partner,
        method=method,
        url=url,
        params=params,
        json_body=json_body,
        require_auth=require_auth,
        extra_headers=extra_headers,
    )
    return ok, code, body_data, partner


def _map_cost_center(cost_center: str, field_mapping: dict[str, Any]) -> str:
    """Memetakan kode cost_center HRM ke kode partner bila cost_center_map dikonfigurasi."""
    cc_map = field_mapping.get("cost_center_map")
    if isinstance(cc_map, dict) and cost_center in cc_map:
        return str(cc_map[cost_center])
    return cost_center


def check_partner_health(partner_key: str) -> dict[str, Any]:
    """Mengecek status kesehatan server mitra dan memperbarui tabel integration_partners."""
    ok, code, data, partner = _call_partner(
        partner_key, "GET", "health", require_auth=False,
    )
    if not ok and code == 404 and partner["endpoints"].get("health", "/health") == "/health":
        fallback_url = f"{partner['base_url'].rstrip('/')}/healthz"
        req_id = str(uuid.uuid4())
        t0 = time.perf_counter()
        try:
            resp = requests.get(
                fallback_url,
                headers={"ngrok-skip-browser-warning": "true", "Accept": "application/json", "X-Request-ID": req_id},
                timeout=8,
            )
            ms = int((time.perf_counter() - t0) * 1000)
            try:
                fb_data = resp.json() if resp.content else {}
            except ValueError:
                fb_data = {"raw": resp.text[:300]}
            fb_ok = 200 <= resp.status_code < 300
            record_integration_log(
                "OUTBOUND", partner_key, "GET", fallback_url, resp.status_code,
                ms, "{}", json.dumps(fb_data, ensure_ascii=False), fb_ok,
            )
            if fb_ok:
                ok, code, data = True, resp.status_code, fb_data
        except requests.RequestException:
            pass
    status_text = "ONLINE" if ok else "OFFLINE"
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db_session() as conn:
        conn.execute(
            "UPDATE integration_partners SET last_health_status = ?, last_checked_at = ? WHERE partner_key = ?",
            (status_text, now, partner_key),
        )
    return {
        "partner_key": partner_key,
        "partner_name": partner["partner_name"],
        "group_label": partner["group_label"],
        "base_url": partner["base_url"],
        "status": status_text,
        "status_code": code,
        "checked_at": now,
        "detail": data,
    }


def fetch_crm_commissions(period: str) -> dict[str, Any]:
    """Menarik data komisi & jumlah deal sales dari CRM (Kelompok 7) memakai field_mapping."""
    partner = _get_partner("crm")
    fmap = partner["field_mapping"]
    q_param = fmap.get("period_query_param", "periode")
    ok, code, data, _ = _call_partner("crm", "GET", "get_commissions", params={q_param: period})
    if not ok:
        return {"success": False, "status_code": code, "error": data, "commissions": {}}

    items_key = fmap.get("items_key", "items")
    raw_items = data if isinstance(data, list) else data.get(items_key, [])
    emp_field = fmap.get("employee_code_field", "kode_karyawan")
    comm_field = fmap.get("commission_field", "total_komisi")
    deals_field = fmap.get("deals_count_field", "jumlah_deal")

    comm_map: dict[str, dict[str, int]] = {}
    for item in raw_items:
        ecode = str(item.get(emp_field, "")).strip()
        if not ecode:
            continue
        comm_map[ecode] = {
            "commission": int(float(item.get(comm_field, 0) or 0)),
            "deals_count": int(item.get(deals_field, 0) or 0),
        }

    return {
        "success": True,
        "status_code": code,
        "period": period,
        "synced_count": len(comm_map),
        "commissions": comm_map,
    }


def fetch_scm_overtime(period: str) -> dict[str, Any]:
    """Menarik lembur operasional dari SCM (Kelompok 8) dan menyimpannya per tanggal di attendance_logs.

    Bila SCM mengirim rincian harian (`rincian`: [{tanggal, jam}] atau field `tanggal` per item),
    tiap hari disimpan di tanggalnya sendiri sehingga bisa diaudit hari kerja vs hari libur.
    Bila SCM hanya mengirim total bulanan, total itu disimpan di hari kerja terakhir periode
    dengan catatan "rekap bulanan" (keterbatasan data dari SCM, bukan dari HRM).
    """
    partner = _get_partner("scm")
    fmap = partner["field_mapping"]
    q_param = fmap.get("period_query_param", "periode")
    ok, code, data, _ = _call_partner("scm", "GET", "get_overtime", params={q_param: period})
    if not ok:
        return {"success": False, "status_code": code, "error": data, "overtime": {}}

    items_key = fmap.get("items_key", "items")
    raw_items = data if isinstance(data, list) else data.get(items_key, [])
    emp_field = fmap.get("employee_code_field", "kode_karyawan")
    ot_field = fmap.get("overtime_hours_field", "total_jam_lembur")
    note_field = fmap.get("note_field", "catatan")
    date_field = fmap.get("date_field", "tanggal")
    detail_field = fmap.get("daily_detail_field", "rincian")
    detail_hours_field = fmap.get("daily_hours_field", "jam")

    period_start, period_end = period_bounds(period)
    period_workdays = working_days(period_start, period_end)
    fallback_date = (period_workdays[-1] if period_workdays else period_end).isoformat()

    def _daily_entries(item: dict[str, Any]) -> list[tuple[str, float]]:
        entries: list[tuple[str, float]] = []
        detail = item.get(detail_field)
        if isinstance(detail, list):
            for d in detail:
                if not isinstance(d, dict):
                    continue
                tgl = str(d.get(date_field) or d.get("tanggal") or d.get("date") or "").strip()[:10]
                jam = float(d.get(detail_hours_field, d.get("jam_lembur", 0)) or 0)
                if tgl.startswith(period) and jam > 0:
                    entries.append((tgl, jam))
        if not entries:
            tgl = str(item.get(date_field) or "").strip()[:10]
            if tgl.startswith(period):
                entries.append((tgl, float(item.get(ot_field, 0) or 0)))
        return entries

    overtime_map: dict[str, dict[str, Any]] = {}

    with db_session() as conn:
        # Sinkron ulang = ganti data SCM periode ini (termasuk tumpukan lama di satu tanggal).
        conn.execute(
            "DELETE FROM attendance_logs WHERE source = 'SCM_SYNC' AND work_date LIKE ?",
            (f"{period}-%",),
        )
        for item in raw_items:
            ecode = str(item.get(emp_field, "")).strip()
            if not ecode:
                continue
            note = str(item.get(note_field, "Sinkronisasi lembur SCM") or "Sinkronisasi lembur SCM")
            entries = _daily_entries(item)
            daily = bool(entries)
            if not entries:
                total = float(item.get(ot_field, 0) or 0)
                entries = [(fallback_date, total)] if total > 0 else []
            hours = round(sum(h for _, h in entries), 2)

            emp_row = conn.execute(
                "SELECT id FROM employees WHERE employee_code = ?", (ecode,),
            ).fetchone()
            prev = overtime_map.get(ecode, {"overtime_hours": 0.0, "days": 0})
            overtime_map[ecode] = {
                "overtime_hours": round(prev["overtime_hours"] + hours, 2),
                "days": prev["days"] + len(entries),
                "daily_detail": daily,
                "note": note,
                "matched_in_hrm": bool(emp_row),
            }
            if not emp_row:
                continue
            for work_date, jam in entries:
                if jam <= 0:
                    continue
                row_note = f"[SCM] {note}" if daily else f"[SCM] Rekap bulanan (SCM tidak kirim rincian harian) · {note}"
                conn.execute(
                    """
                    INSERT INTO attendance_logs (employee_id, work_date, status, regular_hours, overtime_hours, source, note)
                    VALUES (?, ?, 'HADIR', 0.0, ?, 'SCM_SYNC', ?)
                    ON CONFLICT(employee_id, work_date, source)
                    DO UPDATE SET overtime_hours = attendance_logs.overtime_hours + excluded.overtime_hours,
                                  note = excluded.note
                    """,
                    (emp_row["id"], work_date, jam, row_note),
                )

    return {
        "success": True,
        "status_code": code,
        "period": period,
        "synced_count": len(overtime_map),
        "overtime": overtime_map,
    }


def submit_payroll_to_finance(payroll_run: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any]:
    """Mengirim tagihan rekap PayrollAccrual HRM ke sistem Keuangan (Kelompok 2)."""
    sum_gross = sum(int(it["gross_salary"]) for it in items)
    sum_ded = sum(int(it["tax_pph21"]) + int(it["bpjs_deduction"]) + int(it["absent_deduction"]) for it in items)
    sum_net = sum(int(it["net_salary"]) for it in items)
    if (
        sum_gross != int(payroll_run["total_gross"])
        or sum_ded != int(payroll_run["total_deductions"])
        or sum_net != int(payroll_run["total_net"])
    ):
        return {
            "success": False,
            "status_code": 422,
            "error": {
                "error": {
                    "code": "PAYROLL_TOTAL_MISMATCH",
                    "message": "Total baris karyawan tidak sama dengan total batch payroll.",
                }
            },
        }

    partner_cfg = _get_partner("keuangan")
    fmap_cfg = partner_cfg["field_mapping"]
    lines = []
    for it in items:
        net = int(it["net_salary"]) * 100
        tax = int(it["tax_pph21"]) * 100
        bpjs = int(it["bpjs_deduction"]) * 100
        absent = int(it["absent_deduction"]) * 100
        earned_gross = net + tax + bpjs  # bruto setelah potongan absen (= beban gaji di Keuangan)
        # Keuangan menolak field di luar kontrak (extra=forbid): tunjangan shift digabung ke tunjangan
        # tetap, sedangkan bonus lain sudah termasuk di gross_salary_minor.
        lines.append({
            "employee_code": it["employee_code"],
            "full_name": it["full_name"],
            "department_code": it.get("department_code", ""),
            "department_name": it["department_name"],
            "cost_center": _map_cost_center(it.get("cost_center", "CC-100"), fmap_cfg),
            "base_salary_minor": int(it["base_salary"]) * 100,
            "fixed_allowance_minor": (int(it["fixed_allowance"]) + int(it.get("shift_allowance", 0))) * 100,
            "overtime_pay_minor": int(it["overtime_pay"]) * 100,
            "crm_commission_minor": int(it["crm_commission"]) * 100,
            "tax_pph21_minor": tax,
            "bpjs_deduction_minor": bpjs,
            "absent_deduction_minor": absent,
            "gross_salary_minor": earned_gross + absent,
            "deductions_minor": tax + bpjs + absent,
            "net_salary_minor": net,
            "bank_name": it["bank_name"],
            "bank_account": it["bank_account"],
        })
    payload = {
        "payroll_run_id": payroll_run["batch_code"],
        "run_id": payroll_run["batch_code"],
        "batch_code": payroll_run["batch_code"],
        "period": payroll_run["period"],
        "currency": "IDR",
        "total_employees": int(payroll_run["total_employees"]),
        "total_gross_minor": sum(line["gross_salary_minor"] for line in lines),
        "total_deductions_minor": sum(line["deductions_minor"] for line in lines),
        "total_net_minor": sum(line["net_salary_minor"] for line in lines),
        "lines": lines,
    }
    idem_key = f"payroll-accrual:{payroll_run['batch_code']}:{payroll_run['period']}"
    ok, code, data, partner = _call_partner(
        "keuangan",
        "POST",
        "submit_payroll",
        json_body=payload,
        extra_headers={"Idempotency-Key": idem_key},
    )
    if not ok:
        if code == 409:
            # Sudah ada di Keuangan (IDEMPOTENCY_CONFLICT/PAYROLL_EXISTS): sinkronkan status, jangan kirim ulang dengan key baru.
            synced = poll_payroll_status_from_finance(payroll_run["batch_code"])
            return {"success": bool(synced.get("success")), "status_code": code, "error": data, "synced": synced}
        return {"success": False, "status_code": code, "error": data}

    fmap = partner["field_mapping"]
    ref_field = fmap.get("reference_field", "finance_ref")
    if isinstance(data, dict) and (code == 202 or str(data.get("status") or "").upper() == "PENDING") and data.get("approval_id"):
        finance_ref = f"APR-{data['approval_id']}"
        fin_note = f"Menunggu approval Keuangan (Approval #{data['approval_id']})."
    else:
        finance_ref = str(data.get(ref_field) or data.get("reference_id") or f"FIN-{payroll_run['batch_code']}")
        fin_note = str(data.get("message") or "PayrollAccrual diterima (POSTED) oleh Keuangan, menunggu pencairan.")

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db_session() as conn:
        conn.execute(
            """
            UPDATE payroll_runs
            SET status = 'SENT_TO_FINANCE', finance_batch_ref = ?, finance_note = ?, updated_at = ?
            WHERE id = ?
            """,
            (finance_ref, fin_note, now, payroll_run["id"]),
        )
    return {
        "success": True,
        "status_code": code,
        "finance_batch_ref": finance_ref,
        "status": "SENT_TO_FINANCE",
        "detail": data,
    }


def poll_payroll_status_from_finance(batch_code: str) -> dict[str, Any]:
    """Mengecek status pencairan gaji batch tertentu di Sistem Keuangan (Kelompok 2)."""
    ok, code, data, partner = _call_partner(
        "keuangan",
        "GET",
        "check_payroll_status",
        path_params={"run_id": batch_code, "batch_code": batch_code},
    )
    if not ok:
        if code == 404:
            # Selama approval PENDING accrual belum terposting di Keuangan (404 wajar):
            # laporkan PENDING_APPROVAL, jangan gagalkan sinkronisasi di UI.
            with db_session() as conn:
                run = conn.execute(
                    "SELECT finance_batch_ref FROM payroll_runs WHERE batch_code = ?",
                    (batch_code,),
                ).fetchone()
            fin_ref = str(run["finance_batch_ref"] or "") if run else ""
            if fin_ref.startswith("APR-"):
                return {
                    "success": True,
                    "status_code": code,
                    "batch_code": batch_code,
                    "remote_status": "PENDING",
                    "payment_status": "UNPAID",
                    "local_status": "PENDING_APPROVAL",
                    "detail": data,
                }
        return {"success": False, "status_code": code, "error": data}

    fmap = partner["field_mapping"]
    status_field = fmap.get("status_field", "status")
    remote_status = str(data.get(status_field) or data.get("status") or "").upper()
    payment_status = str(data.get("payment_status") or "").upper()
    fin_note = str(data.get("note") or data.get("message") or "")
    fin_ref = str(data.get(fmap.get("reference_field", "finance_ref"), "") or "")

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    remote_paid = remote_status in ("PAID", "LUNAS", "DISBURSED") or payment_status == "PAID"
    remote_lines = data.get("lines") if isinstance(data.get("lines"), list) else []
    with db_session() as conn:
        run_row = conn.execute("SELECT id, status FROM payroll_runs WHERE batch_code = ?", (batch_code,)).fetchone()
        pay_res: dict[str, Any] = {"derived_batch_status": ""}
        if run_row:
            if remote_lines:
                pay_res = apply_item_payment_status(conn, int(run_row["id"]), payment_status, remote_lines, fin_note)
            elif remote_paid:
                pay_res = apply_item_payment_status(conn, int(run_row["id"]), "PAID", None, fin_note)
            elif payment_status == "FAILED":
                pay_res = apply_item_payment_status(conn, int(run_row["id"]), "FAILED", None, fin_note)
        mapped_local = pay_res.get("derived_batch_status") or "SENT_TO_FINANCE"
        conn.execute(
            """
            UPDATE payroll_runs
            SET status = ?,
                finance_batch_ref = COALESCE(NULLIF(?, ''), finance_batch_ref),
                finance_note = ?,
                updated_at = ?
            WHERE batch_code = ?
            """,
            (
                mapped_local,
                fin_ref,
                fin_note or f"Status dari Keuangan: {remote_status} (PaymentStatus: {payment_status or '-'})",
                now,
                batch_code,
            ),
        )
    return {
        "success": True,
        "status_code": code,
        "batch_code": batch_code,
        "remote_status": remote_status,
        "payment_status": payment_status or ("PAID" if mapped_local == "PAID" else "UNPAID"),
        "local_status": mapped_local,
        "detail": data,
    }


def check_budget_remaining_from_finance(cost_center: str, period: str = DEFAULT_PERIOD) -> dict[str, Any]:
    """Memeriksa sisa anggaran cost center tertentu di Sistem Keuangan (Kelompok 2)."""
    partner = _get_partner("keuangan")
    mapped_cc = _map_cost_center(cost_center, partner["field_mapping"])
    ok, code, data, _ = _call_partner(
        "keuangan",
        "GET",
        "check_budget_remaining",
        path_params={"cost_center": mapped_cc},
        params={"period": period},
    )
    if not ok:
        return {"success": False, "status_code": code, "cost_center": mapped_cc, "period": period, "error": data}
    return {"success": True, "status_code": code, "cost_center": mapped_cc, "period": period, "data": data}


def request_recruitment_budget_from_finance(manpower_req: dict[str, Any]) -> dict[str, Any]:
    """Mengajukan BudgetReservation rekrutmen karyawan baru ke Sistem Keuangan (Kelompok 2)."""
    partner_cfg = _get_partner("keuangan")
    mapped_cc = _map_cost_center(manpower_req.get("cost_center") or "CC-300", partner_cfg["field_mapping"])
    period = manpower_req.get("period") or DEFAULT_PERIOD
    amount_minor = int(manpower_req["headcount"]) * int(manpower_req["estimated_salary"]) * 100
    payload = {
        "manpower_request_id": manpower_req["request_code"],
        "request_code": manpower_req["request_code"],
        "cost_center": mapped_cc,
        "department_code": manpower_req.get("department_code") or "",
        "period": period,
        "headcount": int(manpower_req["headcount"]),
        "estimated_salary_minor": int(manpower_req["estimated_salary"]) * 100,
        "amount_minor": amount_minor,
        "currency": "IDR",
        "requester_system": manpower_req["requester_system"],
        "position_title": manpower_req["position_title"],
        "reason": manpower_req["reason"],
    }
    idem_key = f"budget-reservation:{manpower_req['request_code']}"
    ok, code, data, partner = _call_partner(
        "keuangan",
        "POST",
        "check_recruitment_budget",
        json_body=payload,
        extra_headers={"Idempotency-Key": idem_key},
    )
    if not ok:
        if code == 422:
            with db_session() as conn:
                conn.execute(
                    "UPDATE manpower_requests SET finance_budget_status = 'REJECTED' WHERE id = ?",
                    (manpower_req["id"],),
                )
            return {"success": False, "status_code": 422, "finance_budget_status": "REJECTED", "error": data}
        return {"success": False, "status_code": code, "error": data}

    fmap = partner["field_mapping"]
    raw_status = str(data.get("status") or "").upper()
    if raw_status in ("APPROVED", "PENDING_APPROVAL", "REJECTED"):
        new_status = raw_status
    elif code == 202 or raw_status == "PENDING":
        new_status = "PENDING_APPROVAL"
    else:
        approved = bool(data.get(fmap.get("approved_field", "approved"), False))
        new_status = "APPROVED" if approved else "REJECTED"
    if (code == 202 or raw_status == "PENDING") and data.get("approval_id"):
        fin_ref = f"APR-{data['approval_id']}"
    else:
        fin_ref = str(
            data.get(fmap.get("reference_field", "finance_ref"))
            or data.get("reservation_id")
            or data.get("id")
            or f"BGT-{manpower_req['request_code']}"
        )

    with db_session() as conn:
        conn.execute(
            "UPDATE manpower_requests SET finance_budget_status = ?, finance_ref = ? WHERE id = ?",
            (new_status, fin_ref, manpower_req["id"]),
        )
    return {
        "success": True,
        "status_code": code,
        "finance_budget_status": new_status,
        "finance_ref": fin_ref,
        "detail": data,
    }


def invalidate_partner_token_cache(partner_key: str) -> None:
    """Menghapus cache token OAuth outbound agar kredensial baru langsung dipakai."""
    _OUTBOUND_TOKEN_CACHE.pop(partner_key, None)


def _fmt_idr_minor(val: Any) -> str:
    """Memformat nominal `*_minor` dari Keuangan (1 rupiah = 100 minor) menjadi string Rp."""
    try:
        return _fmt_idr(float(val) / 100)
    except (TypeError, ValueError):
        return _fmt_idr(val)


def _fmt_idr(val: Any) -> str:
    """Memformat nilai integer rupiah bulat menjadi string Rp yang mudah dibaca."""
    try:
        num = int(round(float(val)))
    except (TypeError, ValueError):
        return str(val or "-")
    prefix = "-Rp " if num < 0 else "Rp "
    return f"{prefix}{abs(num):,}".replace(",", ".")


def fetch_partner_data_preview(
    partner_key: str,
    period: str = DEFAULT_PERIOD,
    limit: int = 10,
) -> dict[str, Any]:
    """Mengambil katalog jenis data & maksimal N baris awal data live dari mitra terpilih."""
    limit = max(1, min(int(limit), 50))
    partner = _get_partner(partner_key)
    all_rows: list[dict[str, Any]] = []
    data_catalog: list[dict[str, str]] = []
    error_msg: str | None = None
    success = False

    if partner_key == "keuangan":
        dash_url = f"{partner['base_url'].rstrip('/')}/v1/dashboard"
        dash_ok, dash_code, dash_data = _request_partner_url(
            partner=partner,
            method="GET",
            url=dash_url,
            params={"period": period},
        )
        dash_dict = dash_data if (dash_ok and isinstance(dash_data, dict)) else {}

        # Kumpulkan target cost_center unik (dari mapping HRM dan dari ringkasan budgets dashboard)
        target_ccs: list[str] = []
        for raw_cc in ("CC-100", "CC-200", "CC-300", "CC-400", "CC-500"):
            mapped = _map_cost_center(raw_cc, partner["field_mapping"])
            if mapped not in target_ccs:
                target_ccs.append(mapped)
        for dash_cc in (dash_dict.get("budgets") or {}).keys():
            if dash_cc not in target_ccs:
                target_ccs.append(str(dash_cc))

        budget_rows: list[dict[str, Any]] = []
        for cc in target_ccs:
            b_ok, b_code, b_data, _ = _call_partner(
                "keuangan",
                "GET",
                "check_budget_remaining",
                path_params={"cost_center": cc},
                params={"period": period},
            )
            if b_ok and isinstance(b_data, dict):
                rem = b_data.get("remaining_minor", b_data.get("remaining", 0))
                budget_rows.append({
                    "kategori": "Anggaran Cost Center",
                    "kode": str(b_data.get("cost_center") or cc),
                    "keterangan": f"Sisa anggaran periode {b_data.get('period') or period}",
                    "nilai": _fmt_idr_minor(rem),
                    "periode_status": str(b_data.get("period") or period),
                })

        data_catalog = [
            {
                "nama_data": "Sisa Anggaran per Cost Center",
                "endpoint": "/v1/budgets/{cost_center}/remaining?period=" + period,
                "method": "GET",
                "fungsi_hrm": "Validasi sisa anggaran departemen sebelum rekrutmen/payroll",
                "status": "TERAMBIL" if budget_rows else "TIDAK_TERSEDIA",
                "keterangan": f"{len(budget_rows)} cost center aktif ditemukan untuk periode {period}" if budget_rows else "Belum ada baris anggaran pada periode ini (404)",
            },
            {
                "nama_data": "Ringkasan Dashboard, Laba Rugi & Neraca",
                "endpoint": f"/v1/dashboard?period={period}",
                "method": "GET",
                "fungsi_hrm": "Posisi kas, piutang/utang, total sisa anggaran, laba rugi, dan neraca perusahaan",
                "status": "TERAMBIL" if dash_ok else "TIDAK_TERSEDIA",
                "keterangan": "Berhasil diambil dari server Keuangan" if dash_ok else f"Tidak tersedia di server Keuangan (HTTP {dash_code})",
            },
            {
                "nama_data": "Reservasi Anggaran Rekrutmen (H1-H4)",
                "endpoint": partner["endpoints"].get("check_recruitment_budget", "/v1/budget-reservations"),
                "method": "POST",
                "fungsi_hrm": "Mengajukan penahanan anggaran saat ada Manpower Request baru",
                "status": "SIAP_PAKAI",
                "keterangan": "Dipanggil otomatis dari menu Rekrutmen & Pengajuan SDM",
            },
            {
                "nama_data": "Akrual & Status Pembayaran Payroll (H5-H9)",
                "endpoint": partner["endpoints"].get("submit_payroll", "/v1/payroll-accruals"),
                "method": "POST / GET",
                "fungsi_hrm": "Mengirim rekap gaji bulanan & mengecek status lunas (PAID) untuk slip gaji",
                "status": "SIAP_PAKAI",
                "keterangan": "Dipanggil dari menu Penggajian (Payroll)",
            },
        ]

        all_rows.extend(budget_rows)
        if dash_ok and dash_dict:
            summary = dash_dict.get("summary") or {}
            p_stat = str(summary.get("period_status") or period)
            for label, key, ket in (
                ("Kas Perusahaan", "cash_minor", "Saldo kas tunai/bank saat ini"),
                ("Piutang Usaha", "receivables_minor", "Total tagihan pelanggan yang belum lunas"),
                ("Utang Usaha", "payables_minor", "Total kewajiban tagihan supplier"),
                ("Pembayaran Pending", "pending_payments_minor", f"{summary.get('pending_payments_count', 0)} pembayaran menunggu checker"),
                ("Total Sisa Anggaran", "budget_remaining_minor", "Akumulasi sisa anggaran aktif Keuangan"),
            ):
                if key in summary:
                    all_rows.append({
                        "kategori": "Ringkasan Keuangan",
                        "kode": key,
                        "keterangan": f"{label} ({ket})",
                        "nilai": _fmt_idr_minor(summary.get(key)),
                        "periode_status": p_stat,
                    })

            pl = dash_dict.get("profit_loss") or {}
            pl_per = str(pl.get("period") or period)
            for label, key in (
                ("Pendapatan (Revenue)", "revenue_minor"),
                ("Retur Penjualan", "retur_minor"),
                ("Beban Gaji", "salary_expense_minor"),
                ("Laba / Rugi Bersih", "profit_minor"),
            ):
                if key in pl:
                    all_rows.append({
                        "kategori": "Laba Rugi",
                        "kode": label,
                        "keterangan": f"Komponen laba rugi periode {pl_per}",
                        "nilai": _fmt_idr_minor(pl.get(key)),
                        "periode_status": pl_per,
                    })

            bs = dash_dict.get("balance_sheet") or {}
            as_of = str(bs.get("as_of") or dash_dict.get("as_of") or period)
            if bs:
                liab = bs.get("liabilities") or {}
                for kode, ket, val in (
                    ("Total Aset", "Akumulasi Kas, Piutang, Persediaan, PPN Masukan", bs.get("total_assets_minor")),
                    ("Total Liabilitas & Ekuitas", f"Neraca seimbang: {'Ya' if bs.get('balanced') else 'Tidak'}", bs.get("total_liabilities_equity_minor")),
                    ("Ekuitas", "Modal & saldo laba ditahan", bs.get("equity_minor")),
                    ("Utang Gaji", "Kewajiban gaji periode berjalan", liab.get("Utang Gaji")),
                ):
                    if val is not None:
                        all_rows.append({
                            "kategori": "Neraca",
                            "kode": kode,
                            "keterangan": ket,
                            "nilai": _fmt_idr_minor(val),
                            "periode_status": as_of,
                        })

            customers = (dash_dict.get("receivables") or {}).get("customers") or []
            for cust in customers[:5]:
                all_rows.append({
                    "kategori": "Piutang Pelanggan",
                    "kode": str(cust.get("customer_id") or "-"),
                    "keterangan": f"Jatuh tempo (overdue): {_fmt_idr_minor(cust.get('overdue_minor', 0))}",
                    "nilai": _fmt_idr_minor(cust.get("outstanding_minor", 0)),
                    "periode_status": str(dash_dict.get("as_of") or period),
                })

        success = bool(all_rows) or dash_ok
        if not success:
            error_msg = f"Gagal mengambil data dari Keuangan (HTTP {dash_code})"

    elif partner_key == "crm":
        fmap = partner["field_mapping"]
        q_param = fmap.get("period_query_param", "periode")
        ok, code, data, _ = _call_partner("crm", "GET", "get_commissions", params={q_param: period})
        items_key = fmap.get("items_key", "items")
        raw_items = (data if isinstance(data, list) else data.get(items_key, [])) if (ok and isinstance(data, (list, dict))) else []
        emp_field = fmap.get("employee_code_field", "kode_karyawan")
        comm_field = fmap.get("commission_field", "total_komisi")
        deals_field = fmap.get("deals_count_field", "jumlah_deal")

        data_catalog = [
            {
                "nama_data": "Rekap Komisi Sales per Karyawan",
                "endpoint": f"{partner['endpoints'].get('get_commissions', '/v1/sales/komisi')}?{q_param}={period}",
                "method": "GET",
                "fungsi_hrm": "Menghitung komponen komisi otomatis pada Payroll tim Sales",
                "status": "TERAMBIL" if ok else "GAGAL",
                "keterangan": f"{len(raw_items)} baris data komisi diterima" if ok else f"Gagal mengambil data (HTTP {code})",
            }
        ]
        for item in raw_items:
            ecode = str(item.get(emp_field, "")).strip() or "-"
            deals = int(float(item.get(deals_field, 0) or 0))
            comm = int(float(item.get(comm_field, 0) or 0))
            all_rows.append({
                "kategori": "Komisi Sales",
                "kode": ecode,
                "keterangan": f"{item.get('nama', 'Sales')} ({deals} deal)",
                "nilai": _fmt_idr(comm),
                "periode_status": period,
            })
        success = ok
        if not success:
            error_msg = f"Gagal mengambil data dari CRM (HTTP {code})"

    elif partner_key == "scm":
        fmap = partner["field_mapping"]
        q_param = fmap.get("period_query_param", "periode")
        ok, code, data, _ = _call_partner("scm", "GET", "get_overtime", params={q_param: period})
        items_key = fmap.get("items_key", "items")
        raw_items = (data if isinstance(data, list) else data.get(items_key, [])) if (ok and isinstance(data, (list, dict))) else []
        emp_field = fmap.get("employee_code_field", "kode_karyawan")
        ot_field = fmap.get("overtime_hours_field", "total_jam_lembur")
        note_field = fmap.get("note_field", "catatan")

        data_catalog = [
            {
                "nama_data": "Rekap Jam Lembur Operasional Pabrik/Gudang",
                "endpoint": f"{partner['endpoints'].get('get_overtime', '/v1/operasional/lembur')}?{q_param}={period}",
                "method": "GET",
                "fungsi_hrm": "Sinkronisasi jam lembur ke absensi (SCM_SYNC) & perhitungan gaji lembur",
                "status": "TERAMBIL" if ok else "GAGAL",
                "keterangan": f"{len(raw_items)} baris data lembur diterima" if ok else f"Gagal mengambil data (HTTP {code})",
            }
        ]
        for item in raw_items:
            ecode = str(item.get(emp_field, "")).strip() or "-"
            hours = float(item.get(ot_field, 0) or 0)
            note = str(item.get(note_field) or "Jam lembur operasional")
            all_rows.append({
                "kategori": "Lembur Operasional",
                "kode": ecode,
                "keterangan": note,
                "nilai": f"{hours:g} jam",
                "periode_status": period,
            })
        success = ok
        if not success:
            error_msg = f"Gagal mengambil data dari SCM (HTTP {code})"

    preview_rows = [{**row, "no": idx} for idx, row in enumerate(all_rows[:limit], start=1)]
    return {
        "partner_key": partner_key,
        "partner_name": partner["partner_name"],
        "group_label": partner["group_label"],
        "base_url": partner["base_url"],
        "period": period,
        "limit": limit,
        "success": success,
        "error": error_msg,
        "data_catalog": data_catalog,
        "total_rows": len(all_rows),
        "rows": preview_rows,
    }
