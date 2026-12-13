"""Pengujian unit, API, UI routes, dan integrasi End-to-End HRM <-> Keuangan/CRM/SCM."""
import socket
import threading
import time

import pytest
import uvicorn
from fastapi.testclient import TestClient

import hrm_app.config as cfg
import hrm_app.database as db_mod
from hrm_app.auth import ACTIVE_TOKENS
from hrm_app.main import create_app
from hrm_app.seed_data import seed_database
from hrm_app.services.integration_service import _OUTBOUND_TOKEN_CACHE
from mocks.mock_crm import app as crm_app
from mocks.mock_keuangan import app as fin_app, reset_mock_state
from mocks.mock_scm import app as scm_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _start_uvicorn_bg(app, port: int) -> uvicorn.Server:
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    deadline = time.time() + 5
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    return server


@pytest.fixture()
def hrm_client(tmp_path, monkeypatch):
    test_db = tmp_path / "test_hrm.db"
    monkeypatch.setattr(cfg, "HRM_DB_PATH", test_db)
    monkeypatch.setattr(db_mod, "HRM_DB_PATH", test_db)
    ACTIVE_TOKENS.clear()
    _OUTBOUND_TOKEN_CACHE.clear()
    reset_mock_state()
    seed_database(theme_key="software", force_reset=True, preserve_partners=False, db_path=test_db)
    app = create_app()
    with TestClient(app) as client:
        # Semua halaman dan API internal butuh sesi operator (lihat login.html).
        client.post("/login", data={"username": "admin", "password": "hrm12345"})
        yield client


def test_all_web_pages_render_200(hrm_client: TestClient):
    for route in ("/", "/employees", "/attendance", "/recruitment", "/payroll", "/integration"):
        resp = hrm_client.get(route)
        assert resp.status_code == 200, f"Gagal merender {route}"
        assert "HRM" in resp.text
        assert "theme-switcher" not in resp.text
        assert "Tema studi kasus" not in resp.text


def test_theme_switching_preserves_custom_partner_url(hrm_client: TestClient):
    # Ubah URL CRM dulu
    partners = hrm_client.get("/api/v1/integration/partners").json()
    crm = next(p for p in partners if p["partner_key"] == "crm")
    scm = next(p for p in partners if p["partner_key"] == "scm")
    assert scm["base_url"] == "http://127.0.0.1:9001"  # SCM asli (Kel. 8) di port 9001, bukan mock SCM :5003
    upd = hrm_client.put(
        "/api/v1/integration/partners/crm",
        json={
            "base_url": "https://crm-custom.ngrok-free.app",
            "auth_type": crm["auth_type"],
            "token_endpoint": crm["token_endpoint"],
            "client_id": crm["client_id"],
            "client_secret": "",  # dikosongkan = pertahankan nilai tersimpan
            "api_key_header": crm["api_key_header"],
            "api_key_value": "",  # dikosongkan = pertahankan nilai tersimpan
            "endpoints": crm["endpoints"],
            "field_mapping": crm["field_mapping"],
            "is_active": True,
        },
    )
    assert upd.status_code == 200
    upd_scm = hrm_client.put(
        "/api/v1/integration/partners/scm",
        json={
            "base_url": "http://127.0.0.1:5003",
            "auth_type": scm["auth_type"],
            "token_endpoint": scm["token_endpoint"],
            "client_id": scm["client_id"],
            "client_secret": "",  # dikosongkan = pertahankan nilai tersimpan
            "api_key_header": scm["api_key_header"],
            "api_key_value": "",  # dikosongkan = pertahankan nilai tersimpan
            "endpoints": scm["endpoints"],
            "field_mapping": scm["field_mapping"],
            "is_active": True,
        },
    )
    assert upd_scm.status_code == 200

    # Switch ke manufaktur dan telekomunikasi
    for theme, expected_name in (
        ("manufaktur", "PT Panata Jaya Mandiri"),
        ("telekomunikasi", "PT Cakrawala Telekomunikasi Nusantara"),
    ):
        sw = hrm_client.post("/api/v1/system/switch-theme", json={"theme_key": theme, "preserve_partners": True})
        assert sw.status_code == 200
        assert sw.json()["company_name"] == expected_name

    # Pastikan URL custom CRM tetap terjaga
    partners_after = hrm_client.get("/api/v1/integration/partners").json()
    crm_after = next(p for p in partners_after if p["partner_key"] == "crm")
    assert crm_after["base_url"] == "https://crm-custom.ngrok-free.app"


    scm_after = next(p for p in partners_after if p["partner_key"] == "scm")
    assert scm_after["base_url"] == "http://127.0.0.1:9001"  # default lama :5003 dimigrasi seed
def test_inbound_oauth_and_external_endpoints(hrm_client: TestClient):
    # Tanpa token -> 401
    assert hrm_client.get("/api/v1/external/employees").status_code == 401

    # Secret salah -> 401
    bad_tok = hrm_client.post("/oauth/token", json={"client_id": "kel7_crm", "client_secret": "salah"})
    assert bad_tok.status_code == 401

    # Token valid -> 200
    tok_resp = hrm_client.post("/oauth/token", json={"client_id": "kel7_crm", "client_secret": "secret-kel7-crm"})
    assert tok_resp.status_code == 200
    # Form-encoded client_credentials (CRM) juga diterima
    form_tok = hrm_client.post("/oauth/token", data={"grant_type": "client_credentials",
                                                     "client_id": "kel7_crm", "client_secret": "secret-kel7-crm"})
    assert form_tok.status_code == 200
    token = tok_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    sales = hrm_client.get("/api/v1/external/employees?role=CRM_SALES", headers=headers)
    assert sales.status_code == 200
    assert sales.json()["total"] >= 2
    assert all(it["integration_role"] == "CRM_SALES" for it in sales.json()["items"])

    # SCM kirim manpower request
    mr = hrm_client.post(
        "/api/v1/external/manpower-requests",
        headers={**headers, "Idempotency-Key": "manpower-request:test-inbound"},
        json={
            "requester_system": "SCM",
            "position_title": "Staff Gudang Uji",
            "headcount": 1,
            "estimated_salary": 6500000,
            "reason": "Testing integrasi inbound",
        },
    )
    assert mr.status_code == 201
    assert mr.json()["request_code"].startswith("MR-2026-")

    # Idempotency-Key wajib: header kosong -> 400 IDEMPOTENCY_KEY_REQUIRED
    no_key = hrm_client.post(
        "/api/v1/external/manpower-requests",
        headers=headers,
        json={
            "requester_system": "SCM",
            "position_title": "Staff Gudang Tanpa Key",
            "headcount": 1,
            "estimated_salary": 6500000,
            "reason": "Uji header wajib",
        },
    )
    assert no_key.status_code == 400
    assert no_key.json()["error"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"

    # Payload tidak valid -> 400 PAYLOAD_INVALID
    bad_payload = hrm_client.post(
        "/api/v1/external/manpower-requests",
        headers={**headers, "Idempotency-Key": "manpower-request:test-bad-payload"},
        json={"requester_system": "SCM", "headcount": "bukan-angka"},
    )
    assert bad_payload.status_code == 400
    assert bad_payload.json()["error"]["code"] == "PAYLOAD_INVALID"

    # finance_reference ikut di respons agar CRM tidak selalu menerima None
    listed = hrm_client.get("/api/v1/external/manpower-requests", headers=headers).json()["items"]
    assert all("finance_reference" in it for it in listed)


def test_manpower_request_idempotency(hrm_client: TestClient):
    tok = hrm_client.post("/oauth/token", json={"client_id": "kel8_scm", "client_secret": "secret-kel8-scm"})
    assert tok.status_code == 200
    headers = {"Authorization": f"Bearer {tok.json()['access_token']}", "Idempotency-Key": "test-manpower-idem"}
    body = {
        "requester_system": "SCM",
        "position_title": "Staff Gudang Idempoten",
        "headcount": 2,
        "estimated_salary": 7000000,
        "period": "2026-11",
        "reason": "Uji idempotensi manpower",
    }

    first = hrm_client.post("/api/v1/external/manpower-requests", headers=headers, json=body)
    second = hrm_client.post("/api/v1/external/manpower-requests", headers=headers, json=body)
    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["request_code"] == second.json()["request_code"]

    items = hrm_client.get("/api/v1/external/manpower-requests", headers=headers).json()["items"]
    assert sum(1 for it in items if it["position_title"] == "Staff Gudang Idempoten") == 1

    conflict = hrm_client.post(
        "/api/v1/external/manpower-requests",
        headers=headers,
        json={**body, "headcount": 3},
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "IDEMPOTENCY_CONFLICT"


def test_employee_leave_and_auto_onboarding(hrm_client: TestClient):
    # Tambah pelamar & HIRED -> otomatis membuat karyawan baru
    mrs = hrm_client.get("/api/v1/manpower-requests").json()
    mr_id = mrs[0]["id"]
    app_resp = hrm_client.post(
        "/api/v1/applicants",
        json={
            "manpower_request_id": mr_id,
            "full_name": "Bintang Pratama",
            "email": "bintang.pratama@example.com",
            "phone": "081299998888",
            "skills": "Supply Chain, Python",
        },
    )
    assert app_resp.status_code == 201
    app_id = app_resp.json()["id"]

    hire = hrm_client.patch(f"/api/v1/applicants/{app_id}/stage", json={"stage": "HIRED"})
    assert hire.status_code == 200
    new_code = hire.json()["hired_employee_code"]
    assert new_code.startswith("EMP-")

    emps = hrm_client.get("/api/v1/employees").json()
    created_emp = next(e for e in emps if e["employee_code"] == new_code)
    assert created_emp["full_name"] == "Bintang Pratama"

    # Ajukan cuti & approve -> kuota berkurang
    lv = hrm_client.post(
        "/api/v1/leaves",
        json={
            "employee_id": created_emp["id"],
            "leave_type": "TAHUNAN",
            "start_date": "2026-11-24",
            "end_date": "2026-11-25",
            "days_count": 2,
            "reason": "Urusan keluarga",
        },
    )
    assert lv.status_code == 201
    dec = hrm_client.patch(f"/api/v1/leaves/{lv.json()['id']}", json={"status": "APPROVED", "reviewed_by": "HR"})
    assert dec.status_code == 200

    emps_after = hrm_client.get("/api/v1/employees").json()
    emp_after = next(e for e in emps_after if e["id"] == created_emp["id"])
    assert emp_after["leave_quota"] == 10


def test_end_to_end_live_integration_with_three_mocks(hrm_client: TestClient):
    p_fin, p_crm, p_scm = _free_port(), _free_port(), _free_port()
    s_fin = _start_uvicorn_bg(fin_app, p_fin)
    s_crm = _start_uvicorn_bg(crm_app, p_crm)
    s_scm = _start_uvicorn_bg(scm_app, p_scm)
    try:
        # Arahkan adapter HRM ke port test mock servers
        partners = {p["partner_key"]: p for p in hrm_client.get("/api/v1/integration/partners").json()}
        for key, port in (("keuangan", p_fin), ("crm", p_crm), ("scm", p_scm)):
            p = partners[key]
            r = hrm_client.put(
                f"/api/v1/integration/partners/{key}",
                json={
                    "base_url": f"http://127.0.0.1:{port}",
                    "auth_type": p["auth_type"],
                    "token_endpoint": p["token_endpoint"],
                    "client_id": p["client_id"],
                    "client_secret": "",  # dikosongkan = pertahankan nilai tersimpan
                    "api_key_header": p["api_key_header"],
                    "api_key_value": "",  # dikosongkan = pertahankan nilai tersimpan
                    "endpoints": p["endpoints"],
                    "field_mapping": p["field_mapping"],
                    "is_active": True,
                },
            )
            assert r.status_code == 200

        # 1. Health check seluruh mitra
        hc = hrm_client.post("/api/v1/integration/partners/health-all")
        assert hc.status_code == 200
        assert all(x["status"] == "ONLINE" for x in hc.json())

        # 2. Cek anggaran rekrutmen ke Mock Keuangan
        mrs = hrm_client.get("/api/v1/manpower-requests").json()
        bgt = hrm_client.post(f"/api/v1/manpower-requests/{mrs[0]['id']}/check-budget")
        assert bgt.status_code == 200
        assert bgt.json()["finance_budget_status"] == "APPROVED"

        # 3. Generate payroll dengan sync komisi CRM & lembur SCM
        gen = hrm_client.post("/api/v1/payroll/generate", json={"period": "2026-11", "sync_external": True})
        assert gen.status_code == 200
        gen_data = gen.json()
        assert gen_data["sync_summary"]["crm"]["success"] is True
        assert gen_data["sync_summary"]["scm"]["success"] is True

        items = gen_data["payroll_run"]["items"]
        emp5 = next(i for i in items if i["employee_code"] == "EMP-005")
        emp3 = next(i for i in items if i["employee_code"] == "EMP-003")
        assert emp5["crm_commission"] == 3200000
        assert emp3["overtime_hours"] >= 6.0

        # 4. Kirim payroll ke Keuangan
        sub = hrm_client.post("/api/v1/payroll/2026-11/submit-finance")
        assert sub.status_code == 200
        assert sub.json()["status"] == "SENT_TO_FINANCE"

        # 5. Keuangan memproses bayar (callback ke HRM) via token Kel. 2
        tok_fin = hrm_client.post("/oauth/token", json={"client_id": "kel2_keuangan", "client_secret": "secret-kel2-keuangan"}).json()["access_token"]
        cb = hrm_client.post(
            "/api/v1/external/payroll/PAY-2026-11/payment-callback",
            headers={"Authorization": f"Bearer {tok_fin}", "Idempotency-Key": "payment:payroll:PAY-2026-11:e2e"},
            json={"status": "PAID", "finance_ref": sub.json()["finance_batch_ref"], "note": "Lunas via E2E Test"},
        )
        assert cb.status_code == 200
        assert cb.json()["status"] == "PAID"

        # 6. Verifikasi status di HRM sudah PAID & log tercatat
        pr_check = hrm_client.get("/api/v1/payroll/2026-11").json()
        assert pr_check["status"] == "PAID"
        logs = hrm_client.get("/api/v1/integration/logs?limit=50").json()
        assert len(logs) >= 6
    finally:
        s_fin.should_exit = True
        s_crm.should_exit = True
        s_scm.should_exit = True


def test_cloud_unified_single_port_gateway(tmp_path, monkeypatch):
    import os
    import requests
    from cloud_entry import create_cloud_app

    test_db = tmp_path / "cloud_hrm.db"
    monkeypatch.setattr(cfg, "HRM_DB_PATH", test_db)
    monkeypatch.setattr(db_mod, "HRM_DB_PATH", test_db)
    port = _free_port()
    monkeypatch.setenv("PORT", str(port))
    monkeypatch.delenv("VERCEL", raising=False)
    ACTIVE_TOKENS.clear()
    _OUTBOUND_TOKEN_CACHE.clear()
    reset_mock_state()

    cloud_app = create_cloud_app()
    server = _start_uvicorn_bg(cloud_app, port)
    try:
        base = f"http://127.0.0.1:{port}"
        health = requests.get(f"{base}/health", timeout=5)
        assert health.status_code == 200
        assert health.json()["company_name"] == "PT Panata Jaya Mandiri"
        assert requests.get(f"{base}/", timeout=5).status_code == 200
        assert requests.get(f"{base}/mock/keuangan/", timeout=5).status_code == 200
        assert requests.get(f"{base}/mock/crm/", timeout=5).status_code == 200
        assert requests.get(f"{base}/mock/scm/", timeout=5).status_code == 200

        session = requests.Session()
        login = session.post(f"{base}/login", data={"username": "admin", "password": "hrm12345"}, timeout=5)
        assert login.status_code == 200  # requests mengikuti redirect 303 ke dashboard

        hc = session.post(f"{base}/api/v1/integration/partners/health-all", timeout=5)
        assert hc.status_code == 200
        assert all(item["status"] == "ONLINE" for item in hc.json())

        gen = session.post(
            f"{base}/api/v1/payroll/generate",
            json={"period": "2026-11", "sync_external": True},
            timeout=5,
        )
        assert gen.status_code == 200
        assert gen.json()["sync_summary"]["crm"]["success"] is True
        assert gen.json()["sync_summary"]["scm"]["success"] is True
    finally:
        server.should_exit = True
        os.environ.pop("CLOUD_UNIFIED_MODE", None)
        os.environ.pop("HRM_BASE_URL", None)


def test_contract_headers_error_envelope_and_k3_gate(hrm_client: TestClient):
    # 1. X-Request-ID echo & error envelope standar
    hc = hrm_client.get("/health", headers={"X-Request-ID": "req-test-123"})
    assert hc.status_code == 200
    assert hc.headers.get("X-Request-ID") == "req-test-123"
    assert hc.json()["timestamp"].endswith("Z")

    unauth = hrm_client.get("/api/v1/external/employees", headers={"X-Request-ID": "req-err-401"})
    assert unauth.status_code == 401
    assert unauth.headers.get("X-Request-ID") == "req-err-401"
    unauth_body = unauth.json()
    assert unauth_body["error"]["code"] == "UNAUTHORIZED"
    assert unauth_body["error"]["request_id"] == "req-err-401"
    assert "detail" in unauth_body

    # 2. Switch ke manufaktur & cek daftar karyawan eksternal (k3_valid/k3_expiry_date ikut) serta alias role=sales
    sw = hrm_client.post("/api/v1/system/switch-theme", json={"theme_key": "manufaktur", "preserve_partners": True})
    assert sw.status_code == 200

    emp_page = hrm_client.get("/employees")
    assert emp_page.status_code == 200
    assert "openCertModal" not in emp_page.text
    assert "cert-modal" not in emp_page.text

    tok = hrm_client.post("/oauth/token", json={"client_id": "kel8_scm", "client_secret": "secret-kel8-scm"}).json()["access_token"]
    headers = {"Authorization": f"Bearer {tok}"}

    ops_all = hrm_client.get("/api/v1/external/employees?role=SCM_OPS", headers=headers).json()["items"]
    ext_emp3 = next(it for it in ops_all if it["employee_code"] == "EMP-003")
    assert ext_emp3["cost_center"] == "CC-200"
    assert ext_emp3["assignable"] is True
    assert "k3_status" not in ext_emp3
    assert ext_emp3["k3_valid"] is True
    assert ext_emp3["k3_expiry_date"] == "2029-12-31"

    # Filter k3_valid: EMP-003 (2029-12-31) valid, EMP-004 (2025-06-30) kedaluwarsa
    ops_valid = hrm_client.get("/api/v1/external/employees?role=SCM_OPS&k3_valid=true", headers=headers).json()["items"]
    valid_codes = {it["employee_code"] for it in ops_valid}
    assert "EMP-003" in valid_codes
    assert "EMP-004" not in valid_codes
    assert all(it["k3_valid"] is True for it in ops_valid)

    ops_invalid = hrm_client.get("/api/v1/external/employees?role=SCM_OPS&k3_valid=false", headers=headers).json()["items"]
    invalid_codes = {it["employee_code"] for it in ops_invalid}
    assert "EMP-004" in invalid_codes
    assert "EMP-003" not in invalid_codes
    assert all(it["k3_valid"] is False for it in ops_invalid)

    # Alias role=sales wajib mengembalikan CRM_SALES
    sales_alias = hrm_client.get("/api/v1/external/employees?role=sales", headers=headers)
    assert sales_alias.status_code == 200
    assert sales_alias.json()["total"] >= 2
    assert all(it["integration_role"] == "CRM_SALES" for it in sales_alias.json()["items"])


def test_contract_h1_to_h9_budget_payroll_idempotency_and_payslip_gate(hrm_client: TestClient):
    import requests

    p_fin, p_crm, p_scm = _free_port(), _free_port(), _free_port()
    s_fin = _start_uvicorn_bg(fin_app, p_fin)
    s_crm = _start_uvicorn_bg(crm_app, p_crm)
    s_scm = _start_uvicorn_bg(scm_app, p_scm)
    try:
        sw = hrm_client.post("/api/v1/system/switch-theme", json={"theme_key": "manufaktur", "preserve_partners": True})
        assert sw.status_code == 200

        partners = {p["partner_key"]: p for p in hrm_client.get("/api/v1/integration/partners").json()}
        for key, port in (("keuangan", p_fin), ("crm", p_crm), ("scm", p_scm)):
            p = partners[key]
            r = hrm_client.put(
                f"/api/v1/integration/partners/{key}",
                json={
                    "base_url": f"http://127.0.0.1:{port}",
                    "auth_type": p["auth_type"],
                    "token_endpoint": p["token_endpoint"],
                    "client_id": p["client_id"],
                    "client_secret": "",  # dikosongkan = pertahankan nilai tersimpan
                    "api_key_header": p["api_key_header"],
                    "api_key_value": "",  # dikosongkan = pertahankan nilai tersimpan
                    "endpoints": p["endpoints"],
                    "field_mapping": p["field_mapping"],
                    "is_active": True,
                },
            )
            assert r.status_code == 200

        # H8: Sisa anggaran CC-300 awal 150.000.000 IDR
        rem = hrm_client.get("/api/v1/budgets/CC-300/remaining?period=2026-11")
        assert rem.status_code == 200
        assert rem.json()["remaining_minor"] == 15_000_000_000
        assert rem.json()["currency"] == "IDR"

        # H1 Insufficient budget -> 422 BUDGET_INSUFFICIENT & tanpa reservasi sebagian
        mr_over = hrm_client.post(
            "/api/v1/manpower-requests",
            json={
                "requester_system": "SCM",
                "cost_center": "CC-300",
                "position_title": "Operator Overbudget",
                "headcount": 20,
                "estimated_salary": 50_000_000,
                "period": "2026-11",
                "reason": "Uji penolakan 422 BUDGET_INSUFFICIENT",
            },
        ).json()
        res_over = hrm_client.post(f"/api/v1/manpower-requests/{mr_over['id']}/check-budget")
        assert res_over.status_code == 422
        assert res_over.json()["error"]["code"] == "BUDGET_INSUFFICIENT"
        rem_after_over = hrm_client.get("/api/v1/budgets/CC-300/remaining?period=2026-11").json()
        assert rem_after_over["remaining_minor"] == 15_000_000_000

        # H1 Pending approval (> 100jt dan <= 150jt)
        mr_pend = hrm_client.post(
            "/api/v1/manpower-requests",
            json={
                "requester_system": "SCM",
                "cost_center": "CC-200",
                "position_title": "Tim CNC Khusus",
                "headcount": 12,
                "estimated_salary": 10_000_000,
                "period": "2026-11",
                "reason": "Uji PENDING_APPROVAL > 100jt",
            },
        ).json()
        res_pend = hrm_client.post(f"/api/v1/manpower-requests/{mr_pend['id']}/check-budget")
        assert res_pend.status_code == 200
        assert res_pend.json()["finance_budget_status"] == "PENDING_APPROVAL"

        # H1 Normal approved MR (MR-2026-001: 2 * 6.5jt = 13jt di CC-300)
        mrs = hrm_client.get("/api/v1/manpower-requests").json()
        mr1 = next(m for m in mrs if m["request_code"] == "MR-2026-001")
        res_ok = hrm_client.post(f"/api/v1/manpower-requests/{mr1['id']}/check-budget")
        assert res_ok.status_code == 200
        assert res_ok.json()["finance_budget_status"] == "APPROVED"
        rem_after_mr1 = hrm_client.get("/api/v1/budgets/CC-300/remaining?period=2026-11").json()
        assert rem_after_mr1["remaining_minor"] == 15_000_000_000 - 1_300_000_000

        # H6 Total mismatch langsung ke Mock Keuangan -> 422 PAYROLL_TOTAL_MISMATCH
        fin_tok = requests.post(
            f"http://127.0.0.1:{p_fin}/oauth/token",
            json={"client_id": "hrm-kel12", "client_secret": "demo"},
            timeout=5,
        ).json()["access_token"]
        mismatch = requests.post(
            f"http://127.0.0.1:{p_fin}/v1/payroll-accruals",
            headers={"Authorization": f"Bearer {fin_tok}", "Idempotency-Key": "payroll-mismatch-1"},
            json={
                "payroll_run_id": "PAY-MISMATCH",
                "period": "2026-11",
                "currency": "IDR",
                "total_employees": 1,
                "total_gross_minor": 1_000_000_000,
                "total_deductions_minor": 50_000_000,
                "total_net_minor": 950_000_000,
                "lines": [{"employee_code": "EMP-001", "cost_center": "CC-100", "gross_salary_minor": 1_000_000_000, "net_salary_minor": 900_000_000}],
            },
            timeout=5,
        )
        assert mismatch.status_code == 422
        assert mismatch.json()["error"]["code"] == "PAYROLL_TOTAL_MISMATCH"

        # H2, H5, H9: Generate payroll -> cek cost_center -> slip terkunci 422 -> submit accrual (POSTED)
        gen = hrm_client.post("/api/v1/payroll/generate", json={"period": "2026-11", "sync_external": True})
        assert gen.status_code == 200
        items = gen.json()["payroll_run"]["items"]
        assert all(it.get("cost_center") for it in items)
        first_item_id = items[0]["id"]

        slip_locked = hrm_client.get(f"/api/v1/payroll/payslip/{first_item_id}")
        assert slip_locked.status_code == 422
        assert slip_locked.json()["error"]["code"] == "PAYSLIP_NOT_PAID"

        sub = hrm_client.post("/api/v1/payroll/2026-11/submit-finance")
        assert sub.status_code == 200
        assert sub.json()["status"] == "SENT_TO_FINANCE"
        assert sub.json()["detail"]["status"] == "POSTED"

        # Cek status via GET /v1/payroll-accruals/{run_id}
        polled = hrm_client.post("/api/v1/payroll/2026-11/sync-finance-status")
        assert polled.status_code == 200
        assert polled.json()["remote_status"] == "POSTED"
        assert polled.json()["local_status"] == "SENT_TO_FINANCE"

        # Reservasi anggaran periode 2026-11 dilepas saat PayrollAccrual diposting
        rem_released = hrm_client.get("/api/v1/budgets/CC-300/remaining?period=2026-11").json()
        assert rem_released["remaining_minor"] == 15_000_000_000

        # H4 & H7: Callback FAILED -> tetap SENT_TO_FINANCE, idempotent replay -> 200, conflict -> 409
        cb_tok = hrm_client.post("/oauth/token", json={"client_id": "kel2_keuangan", "client_secret": "secret-kel2-keuangan"}).json()["access_token"]
        fail_payload = {"payment_status": "FAILED", "finance_ref": sub.json()["finance_batch_ref"], "note": "Gagal transfer bank"}

        cb_fail = hrm_client.post(
            "/api/v1/external/payroll/PAY-2026-11/payment-callback",
            headers={"Authorization": f"Bearer {cb_tok}", "Idempotency-Key": "pay-cb-fail-1"},
            json=fail_payload,
        )
        assert cb_fail.status_code == 200
        assert cb_fail.json()["status"] == "SENT_TO_FINANCE"
        assert cb_fail.json()["payment_status"] == "FAILED"

        cb_no_key = hrm_client.post(
            "/api/v1/external/payroll/PAY-2026-11/payment-callback",
            headers={"Authorization": f"Bearer {cb_tok}"},
            json={"payment_status": "FAILED", "finance_ref": sub.json()["finance_batch_ref"]},
        )
        assert cb_no_key.status_code == 400
        assert cb_no_key.json()["error"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"

        # REJECTED adalah alias FAILED pada respons callback
        cb_rejected = hrm_client.post(
            "/api/v1/external/payroll/PAY-2026-11/payment-callback",
            headers={"Authorization": f"Bearer {cb_tok}", "Idempotency-Key": "pay-cb-rejected-1"},
            json={"payment_status": "REJECTED", "finance_ref": sub.json()["finance_batch_ref"], "note": "Alias FAILED"},
        )
        assert cb_rejected.status_code == 200
        assert cb_rejected.json()["payment_status"] == "FAILED"

        # Replay payload sama -> 200 tanpa error
        cb_replay = hrm_client.post(
            "/api/v1/external/payroll/PAY-2026-11/payment-callback",
            headers={"Authorization": f"Bearer {cb_tok}", "Idempotency-Key": "pay-cb-fail-1"},
            json=fail_payload,
        )
        assert cb_replay.status_code == 200
        assert cb_replay.json()["status"] == "SENT_TO_FINANCE"

        # Replay key sama + payload beda -> 409 IDEMPOTENCY_CONFLICT
        cb_conflict = hrm_client.post(
            "/api/v1/external/payroll/PAY-2026-11/payment-callback",
            headers={"Authorization": f"Bearer {cb_tok}", "Idempotency-Key": "pay-cb-fail-1"},
            json={"payment_status": "PAID", "finance_ref": sub.json()["finance_batch_ref"], "note": "Payload beda"},
        )
        assert cb_conflict.status_code == 409
        assert cb_conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

        # H3 & H9: Callback PAID -> status PAID -> slip gaji terbuka 200
        cb_paid = hrm_client.post(
            "/api/v1/external/payroll/PAY-2026-11/payment-callback",
            headers={"Authorization": f"Bearer {cb_tok}", "Idempotency-Key": "pay-cb-paid-1"},
            json={"payment_status": "PAID", "finance_ref": sub.json()["finance_batch_ref"], "note": "Lunas via contract test"},
        )
        assert cb_paid.status_code == 200
        assert cb_paid.json()["status"] == "PAID"

        tok_crm = hrm_client.post(
            "/oauth/token", json={"client_id": "kel7_crm", "client_secret": "secret-kel7-crm"}
        ).json()["access_token"]
        cb_wrong = hrm_client.post(
            "/api/v1/external/payroll/PAY-2026-11/payment-callback",
            headers={"Authorization": f"Bearer {tok_crm}", "Idempotency-Key": "pay-cb-crm-1"},
            json={"payment_status": "PAID", "finance_ref": "FIN-X", "note": "klien salah"},
        )
        assert cb_wrong.status_code == 403
        assert cb_wrong.json()["error"]["code"] == "FORBIDDEN"

        slip_ok = hrm_client.get(f"/api/v1/payroll/payslip/{first_item_id}")
        assert slip_ok.status_code == 200
        assert slip_ok.json()["batch_status"] == "PAID"
        assert slip_ok.json()["cost_center"]
    finally:
        s_fin.should_exit = True
        s_crm.should_exit = True
        s_scm.should_exit = True


def test_keuangan_real_contract_compatibility_alpha_and_cost_center_map(hrm_client: TestClient):
    from mocks.mock_keuangan import PAYROLL_DISBURSEMENTS

    p_fin, p_crm, p_scm = _free_port(), _free_port(), _free_port()
    s_fin = _start_uvicorn_bg(fin_app, p_fin)
    s_crm = _start_uvicorn_bg(crm_app, p_crm)
    s_scm = _start_uvicorn_bg(scm_app, p_scm)
    try:
        sw = hrm_client.post("/api/v1/system/switch-theme", json={"theme_key": "manufaktur", "preserve_partners": True})
        assert sw.status_code == 200

        cc_map = {
            "CC-100": "WH-01",
            "CC-200": "PRD-01",
            "CC-300": "WH-01",
            "CC-400": "WH-01",
            "CC-500": "WH-01",
        }
        partners = {p["partner_key"]: p for p in hrm_client.get("/api/v1/integration/partners").json()}
        for key, port in (("keuangan", p_fin), ("crm", p_crm), ("scm", p_scm)):
            p = partners[key]
            eps = dict(p["endpoints"])
            fmap = dict(p["field_mapping"])
            if key == "keuangan":
                eps["health"] = "/healthz"
                fmap["cost_center_map"] = cc_map
            r = hrm_client.put(
                f"/api/v1/integration/partners/{key}",
                json={
                    "base_url": f"http://127.0.0.1:{port}",
                    "auth_type": p["auth_type"],
                    "token_endpoint": p["token_endpoint"],
                    "client_id": p["client_id"],
                    "client_secret": "",  # dikosongkan = pertahankan nilai tersimpan
                    "api_key_header": p["api_key_header"],
                    "api_key_value": "",  # dikosongkan = pertahankan nilai tersimpan
                    "endpoints": eps,
                    "field_mapping": fmap,
                    "is_active": True,
                },
            )
            assert r.status_code == 200

        # 1. /healthz OK
        hc = hrm_client.post("/api/v1/integration/partners/keuangan/health")
        assert hc.status_code == 200
        assert hc.json()["status"] == "ONLINE"

        # 2. cost_center_map pada BudgetRemaining & BudgetReservation (CC-300 -> WH-01)
        rem = hrm_client.get("/api/v1/budgets/CC-300/remaining?period=2026-11")
        assert rem.status_code == 200
        assert rem.json()["cost_center"] == "WH-01"
        assert rem.json()["remaining_minor"] == 30_000_000_000

        mrs = hrm_client.get("/api/v1/manpower-requests").json()
        mr1 = next(m for m in mrs if m["request_code"] == "MR-2026-001")
        res_bgt = hrm_client.post(f"/api/v1/manpower-requests/{mr1['id']}/check-budget")
        assert res_bgt.status_code == 200
        assert res_bgt.json()["finance_budget_status"] == "APPROVED"
        assert res_bgt.json()["detail"]["cost_center"] == "WH-01"

        # 3. Payroll accrual dengan karyawan ALPHA (EMP-007): payload ke Keuangan mengirim
        # absent_deduction_minor asli dan gross kontraktual = net + tax + bpjs + absen
        gen = hrm_client.post("/api/v1/payroll/generate", json={"period": "2026-11", "sync_external": True})
        assert gen.status_code == 200
        local_emp7 = next(i for i in gen.json()["payroll_run"]["items"] if i["employee_code"] == "EMP-007")
        assert local_emp7["absent_deduction"] > 0

        sub = hrm_client.post("/api/v1/payroll/2026-11/submit-finance")
        assert sub.status_code == 200
        posted = PAYROLL_DISBURSEMENTS["PAY-2026-11"]
        sent_lines = posted["rincian"]
        assert len(sent_lines) >= 8
        sent_emp7 = next(line for line in sent_lines if line["employee_code"] == "EMP-007")
        assert sent_emp7["absent_deduction_minor"] == local_emp7["absent_deduction"] * 100
        assert all(
            line["gross_salary_minor"] == line["net_salary_minor"] + line["tax_pph21_minor"] + line["bpjs_deduction_minor"] + line["absent_deduction_minor"]
            for line in sent_lines
        )
        assert all(line["cost_center"] in {"WH-01", "PRD-01"} for line in sent_lines)
        assert posted["total_gross"] == sum(line["gross_salary_minor"] for line in sent_lines)
        assert posted["total_deductions"] == sum(line["tax_pph21_minor"] + line["bpjs_deduction_minor"] + line["absent_deduction_minor"] for line in sent_lines)
        assert posted["total_net"] == sum(line["net_salary_minor"] for line in sent_lines)
    finally:
        s_fin.should_exit = True
        s_crm.should_exit = True
        s_scm.should_exit = True


def test_credentials_are_not_returned_and_update_keeps_stored_secret(hrm_client: TestClient):
    partners = hrm_client.get("/api/v1/integration/partners").json()
    assert all(p["client_secret"] == "" and p["api_key_value"] == "" for p in partners)
    assert any(p["client_secret_set"] for p in partners)

    clients = hrm_client.get("/api/v1/integration/clients").json()
    assert all(c["client_secret"] is None and c["client_secret_set"] for c in clients)
    assert "secret-kel7-crm" not in hrm_client.get("/api/v1/integration/clients").text

    # PUT tanpa secret tidak menghapus yang tersimpan, dan adapter tetap bisa minta token.
    crm = next(p for p in partners if p["partner_key"] == "crm")
    updated = hrm_client.put("/api/v1/integration/partners/crm", json={
        "base_url": crm["base_url"], "auth_type": crm["auth_type"],
        "token_endpoint": crm["token_endpoint"], "client_id": crm["client_id"],
        "client_secret": "", "api_key_header": crm["api_key_header"], "api_key_value": "",
        "endpoints": crm["endpoints"], "field_mapping": crm["field_mapping"], "is_active": True,
    })
    assert updated.status_code == 200 and updated.json()["client_secret_set"] is True


def test_inbound_client_secret_is_hashed_and_plaintext_returned_once(hrm_client: TestClient):
    created = hrm_client.post("/api/v1/integration/clients", json={
        "client_id": "kel-test-hash", "client_secret": "rahasia-uji-123",
        "partner_name": "Mitra Uji", "allowed_scopes": "read",
    })
    assert created.status_code == 201 and created.json()["client_secret"] == "rahasia-uji-123"

    with db_mod.db_session() as conn:
        stored = conn.execute(
            "SELECT client_secret FROM api_clients WHERE client_id = 'kel-test-hash'"
        ).fetchone()["client_secret"]
    assert stored.startswith("scrypt$") and "rahasia-uji-123" not in stored

    token = hrm_client.post("/oauth/token", json={"client_id": "kel-test-hash", "client_secret": "rahasia-uji-123"})
    assert token.status_code == 200


def test_external_log_summary_only_shows_callers_own_traffic(hrm_client: TestClient):
    tok_crm = hrm_client.post("/oauth/token", json={
        "client_id": "kel7_crm", "client_secret": "secret-kel7-crm"}).json()["access_token"]
    tok_scm = hrm_client.post("/oauth/token", json={
        "client_id": "kel8_scm", "client_secret": "secret-kel8-scm"}).json()["access_token"]
    hrm_client.get("/api/v1/external/employees", headers={"Authorization": f"Bearer {tok_crm}"})
    hrm_client.get("/api/v1/external/employees", headers={"Authorization": f"Bearer {tok_scm}"})

    crm = hrm_client.get("/api/v1/external/logs/summary",
                         headers={"Authorization": f"Bearer {tok_crm}"}).json()

    assert crm["requested_by"] == "kel7_crm"
    assert crm["summary"], "harus ada trafik milik pemanggil"
    assert {row["partner_key"] for row in crm["summary"]} == {"kel7_crm"}


def test_login_required_for_pages_and_internal_api(tmp_path, monkeypatch):
    test_db = tmp_path / "auth_hrm.db"
    monkeypatch.setattr(cfg, "HRM_DB_PATH", test_db)
    monkeypatch.setattr(db_mod, "HRM_DB_PATH", test_db)
    ACTIVE_TOKENS.clear()
    seed_database(theme_key="software", force_reset=True, preserve_partners=False, db_path=test_db)
    with TestClient(create_app()) as client:
        page = client.get("/integration", follow_redirects=False)
        assert page.status_code == 303 and page.headers["location"].startswith("/login")

        api = client.get("/api/v1/integration/partners")
        assert api.status_code == 401 and api.json()["error"]["code"] == "UNAUTHORIZED"

        wrong = client.post("/login", data={"username": "admin", "password": "salah"})
        assert wrong.status_code == 401 and "salah" in wrong.text

        ok = client.post("/login", data={"username": "admin", "password": "hrm12345"},
                         follow_redirects=False)
        assert ok.status_code == 303
        assert client.get("/api/v1/integration/partners").status_code == 200
        assert client.get("/integration").status_code == 200

        client.get("/logout")
        assert client.get("/api/v1/integration/partners").status_code == 401


def test_login_next_only_allows_internal_paths(tmp_path, monkeypatch):
    test_db = tmp_path / "auth_next.db"
    monkeypatch.setattr(cfg, "HRM_DB_PATH", test_db)
    monkeypatch.setattr(db_mod, "HRM_DB_PATH", test_db)
    seed_database(theme_key="software", force_reset=True, preserve_partners=False, db_path=test_db)
    with TestClient(create_app()) as client:
        resp = client.post("/login", data={"username": "admin", "password": "hrm12345",
                                           "next": "https://jahat.example/x"}, follow_redirects=False)
        assert resp.status_code == 303 and resp.headers["location"] == "/"


def test_external_manpower_list_emits_finance_reference(hrm_client: TestClient):
    """CRM membaca `finance_reference`; `finance_ref` hanya nama kolom internal HRM.

    Kolom respons ini tidak pernah diuji terhadap kode asli, hanya terhadap mock CRM
    yang kebetulan memakai nama yang sama dengan pembacanya.
    """
    tok = hrm_client.post("/oauth/token", json={
        "client_id": "kel7_crm", "client_secret": "secret-kel7-crm"}).json()["access_token"]
    headers = {"Authorization": f"Bearer {tok}", "Idempotency-Key": "manpower:test-field-name"}
    created = hrm_client.post("/api/v1/external/manpower-requests", headers=headers, json={
        "requester_system": "CRM", "department_code": "SLS", "cost_center": "CC-100",
        "position_title": "Sales Lapangan", "headcount": 1,
        "estimated_salary": 7000000, "period": "2026-11", "reason": "uji nama field",
    })
    assert created.status_code == 201, created.text

    rows = hrm_client.get("/api/v1/external/manpower-requests",
                          headers={"Authorization": f"Bearer {tok}"}).json()["items"]

    assert rows, "harus ada minimal satu permintaan"
    assert "finance_reference" in rows[0]
    assert "finance_ref" not in rows[0], "nama kolom internal tidak boleh bocor ke kontrak"


def test_integration_partner_preview_keuangan_10_rows(hrm_client):
    """Memastikan halaman /integration dan endpoint preview partner Keuangan mengembalikan katalog & <= 10 baris awal."""
    from mocks.mock_keuangan import app as fin_app

    page = hrm_client.get("/integration")
    assert page.status_code == 200
    assert "preview-partner" in page.text
    assert "preview-rows" in page.text

    p_fin = _free_port()
    s_fin = _start_uvicorn_bg(fin_app, p_fin)
    try:
        keu = next(p for p in hrm_client.get("/api/v1/integration/partners").json() if p["partner_key"] == "keuangan")
        upd = hrm_client.put(
            "/api/v1/integration/partners/keuangan",
            json={
                "base_url": f"http://127.0.0.1:{p_fin}",
                "auth_type": keu["auth_type"],
                "token_endpoint": keu["token_endpoint"],
                "client_id": keu["client_id"],
                "client_secret": keu["client_secret"],
                "api_key_header": keu["api_key_header"],
                "api_key_value": keu["api_key_value"],
                "endpoints": keu["endpoints"],
                "field_mapping": keu["field_mapping"],
                "is_active": True,
            },
        )
        assert upd.status_code == 200

        prev = hrm_client.get("/api/v1/integration/partners/keuangan/preview?period=2026-11&limit=10")
        assert prev.status_code == 200
        body = prev.json()
        assert body["partner_key"] == "keuangan"
        assert body["success"] is True
        assert len(body["data_catalog"]) >= 3
        assert 1 <= len(body["rows"]) <= 10
        assert body["rows"][0]["kategori"] == "Anggaran Cost Center"
    finally:
        s_fin.should_exit = True


def test_external_approval_callback_payroll_rejected_and_approved(hrm_client: TestClient):
    """Memastikan POST /api/v1/external/approvals/{id} menyimpan status REJECTED + alasan & idempoten."""
    gen = hrm_client.post("/api/v1/payroll/generate", json={"period": "2026-11", "sync_external": False})
    assert gen.status_code == 200

    tok_crm = hrm_client.post("/oauth/token", json={"client_id": "kel7_crm", "client_secret": "secret-kel7-crm"}).json()["access_token"]
    forbid = hrm_client.post(
        "/api/v1/external/approvals/1",
        headers={"Authorization": f"Bearer {tok_crm}", "Idempotency-Key": "approval:1:crm"},
        json={"kind": "PAYROLL_ACCRUAL", "reference": "PAY-2026-11", "status": "REJECTED", "reason": "x"},
    )
    assert forbid.status_code == 403

    tok_fin = hrm_client.post("/oauth/token", json={"client_id": "kel2_keuangan", "client_secret": "secret-kel2-keuangan"}).json()["access_token"]
    rej_payload = {
        "approval_id": 1,
        "kind": "PAYROLL_ACCRUAL",
        "reference": "PAY-2026-11",
        "status": "REJECTED",
        "decided_by": "fin-demo",
        "reason": "Biaya terlalu besar",
        "result": None,
    }
    rej = hrm_client.post(
        "/api/v1/external/approvals/1",
        headers={"Authorization": f"Bearer {tok_fin}", "Idempotency-Key": "approval:1:REJECTED"},
        json=rej_payload,
    )
    assert rej.status_code == 200
    assert rej.json()["status"] == "REJECTED"

    # Replay idempoten & konflik payload berbeda
    replay = hrm_client.post(
        "/api/v1/external/approvals/1",
        headers={"Authorization": f"Bearer {tok_fin}", "Idempotency-Key": "approval:1:REJECTED"},
        json=rej_payload,
    )
    assert replay.status_code == 200
    conflict = hrm_client.post(
        "/api/v1/external/approvals/1",
        headers={"Authorization": f"Bearer {tok_fin}", "Idempotency-Key": "approval:1:REJECTED"},
        json={**rej_payload, "status": "APPROVED"},
    )
    assert conflict.status_code == 409

    pr = hrm_client.get("/api/v1/payroll/2026-11").json()
    assert pr["status"] == "REJECTED"
    assert "Biaya terlalu besar" in pr["finance_note"]

    # Callback APPROVED mengembalikan ke SENT_TO_FINANCE (menunggu PAID)
    apr = hrm_client.post(
        "/api/v1/external/approvals/2",
        headers={"Authorization": f"Bearer {tok_fin}", "Idempotency-Key": "approval:2:APPROVED"},
        json={
            "approval_id": 2,
            "kind": "PAYROLL_ACCRUAL",
            "reference": "PAY-2026-11",
            "status": "APPROVED",
            "decided_by": "fin-checker",
            "result": {"finance_ref": "FIN-APR-2"},
        },
    )
    assert apr.status_code == 200
    assert apr.json()["status"] == "SENT_TO_FINANCE"
    pr2 = hrm_client.get("/api/v1/payroll/2026-11").json()
    assert pr2["status"] == "SENT_TO_FINANCE"
    assert "Disetujui Keuangan" in pr2["finance_note"]
