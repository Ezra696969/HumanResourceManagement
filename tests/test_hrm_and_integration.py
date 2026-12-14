"""Pengujian unit, API, UI routes, dan integrasi End-to-End HRM <-> Keuangan/CRM/SCM."""
import os
import re
import socket
import threading
import time
from datetime import datetime

import pytest
import uvicorn
from fastapi.testclient import TestClient

os.environ["MOCK_STATE_DIR"] = ""  # tes tidak boleh menyentuh data simulator yang dipakai demo

import hrm_app.config as cfg
import hrm_app.database as db_mod

from hrm_app.main import create_app
from hrm_app.seed_data import infer_labor_category, seed_database
from hrm_app.services.integration_service import _OUTBOUND_TOKEN_CACHE
from mocks.mock_crm import app as crm_app
from mocks.mock_keuangan import COST_CENTER_BUDGETS, app as fin_app, reset_mock_state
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


def _seed_test_manufacturing_records(db_path) -> None:
    """Mengisi data uji manufaktur khusus pytest (tidak dipakai di startup produksi)."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    test_employees = [
        ("EMP-001", "Hendra Gunawan", "hendra.gunawan@panatajayamandiri.co.id", "081240002001", "HRD", "HR & Industrial Relations Manager", "TETAP", "INTERNAL", "AKTIF", "2022-04-01", 11500000, 2000000, 70000, "BCA", "5310011221", None, "Pengelola hubungan industrial & payroll pabrik"),
        ("EMP-002", "Budi Santoso", "budi.santoso@panatajayamandiri.co.id", "081240002002", "PRD", "Supervisor Lini Produksi Otomotif", "TETAP", "SCM_OPS", "AKTIF", "2022-08-12", 9500000, 1800000, 65000, "BRI", "0038122331", "2028-06-30", "Pengawas target output OEM"),
        ("EMP-003", "Slamet Riyadi", "slamet.riyadi@panatajayamandiri.co.id", "081240002003", "PRD", "Operator Mesin Stamping & CNC Senior", "TETAP", "SCM_OPS", "AKTIF", "2023-03-01", 6800000, 1200000, 50000, "BRI", "0038199442", "2029-12-31", "Buruh pabrik lini otomotif"),
        ("EMP-004", "Agus Setiawan", "agus.setiawan@panatajayamandiri.co.id", "081240002004", "SCM", "Kepala Gudang Bahan Baku & Receiving", "TETAP", "SCM_OPS", "AKTIF", "2023-01-20", 8200000, 1500000, 55000, "Mandiri", "1410088123", "2025-06-30", "Penanggung jawab stok gudang"),
        ("EMP-005", "Rina Marlina", "rina.marlina@panatajayamandiri.co.id", "081240002005", "SLS", "OEM Key Account Sales Lead", "TETAP", "CRM_SALES", "AKTIF", "2023-07-01", 8800000, 1500000, 55000, "BCA", "5310044112", None, "Penjualan kontrak komponen OEM"),
        ("EMP-006", "Doni Saputra", "doni.saputra@panatajayamandiri.co.id", "081240002006", "SLS", "OEM & Distributor Account Executive", "KONTRAK", "CRM_SALES", "AKTIF", "2024-05-10", 7200000, 1200000, 48000, "BNI", "0441234561", None, "Akuisisi distributor area Jawa"),
        ("EMP-007", "Taufik Hidayat", "taufik.h@panatajayamandiri.co.id", "081240002007", "PRD", "Quality Control (IATF/ISO) Inspector", "TETAP", "INTERNAL", "AKTIF", "2024-02-01", 7500000, 1300000, 52000, "BCA", "5310099812", "2026-01-15", "Inspeksi mutu komponen"),
        ("EMP-008", "Maya Sari", "maya.sari@panatajayamandiri.co.id", "081240002008", "FIN", "Payroll & Cost Center Accounting Staff", "TETAP", "FINANCE", "AKTIF", "2023-10-15", 8000000, 1200000, 50000, "Mandiri", "1410055612", None, "Rekonsiliasi upah per cost center"),
    ]
    with db_mod.db_session(db_path) as conn:
        dept_map = {r["code"]: r["id"] for r in conn.execute("SELECT id, code FROM departments").fetchall()}
        emp_ids = {}
        for ec, fn, em, ph, dc, pos, et, ir, st, jd, bs, al, otr, bn, ba, k3, nt in test_employees:
            cur = conn.execute(
                """
                INSERT INTO employees (
                    employee_code, full_name, email, phone, department_id, position_title,
                    employment_type, integration_role, labor_category, status, join_date, base_salary,
                    fixed_allowance, overtime_rate, bank_name, bank_account, leave_quota, k3_expiry_date, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 12, ?, ?, ?)
                """,
                (ec, fn, em, ph, dept_map[dc], pos, et, ir, infer_labor_category(pos, ir), st, jd, bs, al, otr, bn, ba, k3, nt, now),
            )
            emp_ids[ec] = int(cur.lastrowid)

        for day_idx, wd in enumerate(("2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06")):
            for ec, eid in emp_ids.items():
                st, reg, ot, nt = "HADIR", 8.0, 0.0, "Kehadiran reguler"
                if ec == "EMP-002" and day_idx in (1, 3):
                    ot, nt = 2.0, "Lembur target produksi"
                elif ec == "EMP-007" and day_idx == 4:
                    st, reg, nt = "ALPHA", 0.0, "Tanpa keterangan"
                conn.execute(
                    "INSERT INTO attendance_logs (employee_id, work_date, status, shift_code, regular_hours, overtime_hours, source, note) VALUES (?, ?, ?, 'SHIFT_1', ?, ?, 'INTERNAL', ?)",
                    (eid, wd, st, reg, ot, nt),
                )

        conn.execute(
            "INSERT INTO leave_requests (employee_id, leave_type, start_date, end_date, days_count, reason, status, reviewed_by, created_at) VALUES (?, 'TAHUNAN', '2026-11-19', '2026-11-20', 2, 'Acara keluarga', 'PENDING', '', ?)",
            (emp_ids["EMP-005"], now),
        )
        mr_cur = conn.execute(
            "INSERT INTO manpower_requests (request_code, requester_system, department_id, position_title, headcount, estimated_salary, period, reason, finance_budget_status, hiring_status, created_at) VALUES ('MR-2026-001', 'SCM', ?, 'Operator Gudang & Receiving Material Otomotif', 2, 6500000, '2026-11', 'Lonjakan batch komponen otomotif', 'BELUM_CEK', 'OPEN', ?)",
            (dept_map["SCM"], now),
        )
        conn.execute(
            "INSERT INTO applicants (manpower_request_id, full_name, email, phone, skills, stage, created_at) VALUES (?, 'Wahyu Prasetyo', 'wahyu.p@mail.id', '081377889900', 'Gudang, Forklift', 'INTERVIEW', ?)",
            (int(mr_cur.lastrowid), now),
        )


@pytest.fixture()
def hrm_client(tmp_path, monkeypatch):
    test_db = tmp_path / "test_hrm.db"
    monkeypatch.setattr(cfg, "HRM_DB_PATH", test_db)
    monkeypatch.setattr(db_mod, "HRM_DB_PATH", test_db)
    for env_key in (
        "KEUANGAN_BASE_URL", "CRM_BASE_URL", "SCM_BASE_URL",
        "KEUANGAN_API_KEY", "CRM_API_KEY", "SCM_API_KEY",
    ):
        monkeypatch.delenv(env_key, raising=False)
    monkeypatch.setenv("KEUANGAN_CLIENT_ID", "hrm-kel12")
    monkeypatch.setenv("KEUANGAN_CLIENT_SECRET", "demo")
    monkeypatch.setenv("CRM_CLIENT_ID", "hrm_kel12")
    monkeypatch.setenv("CRM_CLIENT_SECRET", "rahasia-hrm-ke-crm")
    monkeypatch.setenv("SCM_CLIENT_ID", "hrm_kel12")
    monkeypatch.setenv("SCM_CLIENT_SECRET", "rahasia-hrm-ke-scm")
    monkeypatch.setenv("HRM_INBOUND_KEUANGAN_SECRET", "secret-kel2-keuangan")
    monkeypatch.setenv("HRM_INBOUND_CRM_SECRET", "secret-kel7-crm")
    monkeypatch.setenv("HRM_INBOUND_SCM_SECRET", "secret-kel8-scm")
    _OUTBOUND_TOKEN_CACHE.clear()
    reset_mock_state()
    seed_database(force_reset=True, preserve_partners=False, db_path=test_db)
    _seed_test_manufacturing_records(test_db)
    app = create_app()
    with TestClient(app) as client:
        # Semua halaman dan API internal butuh sesi operator (lihat login.html).
        client.post("/login", data={"username": "admin", "password": "hrm12345"})
        yield client


def test_clean_startup_has_zero_synthetic_data_and_no_theme_switch(tmp_path, monkeypatch):
    clean_db = tmp_path / "clean_empty.db"
    monkeypatch.setattr(cfg, "HRM_DB_PATH", clean_db)
    monkeypatch.setattr(db_mod, "HRM_DB_PATH", clean_db)
    seed_database(force_reset=True, preserve_partners=False, db_path=clean_db)
    with TestClient(create_app()) as client:
        client.post("/login", data={"username": "admin", "password": "hrm12345"})
        assert len(client.get("/api/v1/departments").json()) == 5
        assert client.get("/api/v1/employees").json() == []
        assert client.get("/api/v1/attendance").json() == []
        assert client.get("/api/v1/leaves").json() == []
        assert client.get("/api/v1/manpower-requests").json() == []
        assert client.get("/api/v1/applicants").json() == []
        assert client.post("/api/v1/system/switch-theme", json={"theme_key": "manufaktur"}).status_code == 404


def test_all_web_pages_render_200(hrm_client: TestClient):
    emoji_re = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")
    for route in ("/", "/employees", "/attendance", "/recruitment", "/bonus", "/payroll", "/integration"):
        resp = hrm_client.get(route)
        assert resp.status_code == 200, f"Gagal merender {route}"
        assert "pg-sidebar" in resp.text
        assert "pg-topbar" in resp.text
        assert "theme-switcher" not in resp.text
        assert "Tema studi kasus" not in resp.text
        assert "Mode Adaptif" not in resp.text
        assert "Mock Server" not in resp.text
        assert "Edit Adapter" not in resp.text
        assert 'id="dark-mode-toggle"' in resp.text
        assert 'role="switch"' in resp.text
        assert not emoji_re.search(resp.text), f"Masih ada emoji di {route}"
        if route == "/bonus":
            assert 'id="bon-period" type="month"' in resp.text
            assert "Generate Bonus" not in resp.text
        if route == "/payroll":
            assert "Generate Payroll" not in resp.text


def test_employee_monthly_report_follows_role(hrm_client: TestClient):
    emps = {e["employee_code"]: e for e in hrm_client.get("/api/v1/employees").json()}

    def page(code: str, period: str = "2026-11") -> str:
        resp = hrm_client.get(f"/employees/{emps[code]['id']}/report", params={"period": period})
        assert resp.status_code == 200, resp.text
        return resp.text

    with db_mod.db_session() as conn:
        conn.execute("DELETE FROM attendance_logs")
        for day, status, ot, source, note in (
            ("2026-11-02", "HADIR", 3, "INTERNAL", ""),
            ("2026-11-03", "TERLAMBAT", 0, "INTERNAL", "Macet <b>tol</b>"),
            ("2026-11-04", "ALPHA", 0, "INTERNAL", ""),
            ("2026-11-02", "HADIR", 2, "SCM_SYNC", "Lembur stamping"),
        ):
            conn.execute(
                "INSERT INTO attendance_logs (employee_id, work_date, status, overtime_hours, source, note)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (emps["EMP-003"]["id"], day, status, ot, source, note),
            )

    operator = page("EMP-003")
    assert "Masuk 2 dari 21 hari kerja." in operator
    assert "Output produksi dibanding target" in operator
    # Lembur SCM menggantikan lembur manual, sama seperti payroll: 2 jam, bukan 5 atau 3.
    assert '<td class="result">2 jam</td>' in operator
    assert "Macet &lt;b&gt;tol&lt;/b&gt;" in operator
    assert "Jumlah deal" not in operator

    assert "Jumlah deal" in page("EMP-005")
    assert "Selisih stok opname" in page("EMP-004")
    assert "Jumlah inspeksi" in page("EMP-007")
    assert "Pengajuan cuti yang diputuskan" in page("EMP-001")
    assert "Payroll yang disiapkan" in page("EMP-008")
    assert "Belum ada catatan absensi pada Januari 2026." in page("EMP-003", "2026-01")

    # Cuti yang diputuskan lewat akun HR Manager ikut terhitung di laporan manajer HR.
    leave = hrm_client.post("/api/v1/leaves", json={
        "employee_id": emps["EMP-007"]["id"], "leave_type": "TAHUNAN", "start_date": "2026-11-19",
        "end_date": "2026-11-19", "reason": "Uji laporan",
    }).json()
    before = int(re.search(r">(\d+) pengajuan<", page("EMP-001")).group(1))
    assert hrm_client.patch(f"/api/v1/leaves/{leave['id']}", json={"status": "APPROVED"}).status_code == 200
    assert int(re.search(r">(\d+) pengajuan<", page("EMP-001")).group(1)) == before + 1

    emp_id = emps["EMP-003"]["id"]
    assert hrm_client.get("/employees/99999/report").status_code == 404
    assert hrm_client.get(f"/employees/{emp_id}/report?period=2026-13").status_code == 400
    # HR Admin boleh membuka laporan; Karyawan mendapat 403 karena halaman ini khusus HR.
    hrm_client.get("/logout")
    emp_login = hrm_client.post("/login", data={"username": "karyawan", "password": "karyawan123"}, follow_redirects=False)
    assert emp_login.status_code == 303 and emp_login.headers["location"] == "/portal"
    assert hrm_client.get(f"/employees/{emp_id}/report").status_code == 403
    hrm_client.get("/logout")
    hrm_client.post("/login", data={"username": "hrstaff", "password": "hrstaff123"})
    resp = hrm_client.get(f"/employees/{emp_id}/report")
    assert resp.status_code == 200
    assert "Catatan atasan" in resp.text

    hrm_client.get("/logout")
    resp = hrm_client.get(f"/employees/{emp_id}/report", follow_redirects=False)
    assert resp.status_code == 303 and "/login" in resp.headers["location"]


def test_simulator_state_survives_restart(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from mocks.state_store import persist_state

    monkeypatch.setenv("MOCK_STATE_DIR", str(tmp_path))

    def start() -> tuple[TestClient, dict]:
        app, state = FastAPI(), {"items": ["awal"], "mode": {"enabled": True}}
        persist_state(app, "uji", state)

        @app.post("/ubah")
        def ubah():
            state["items"].append("baru")
            state["mode"]["enabled"] = False

        @app.get("/")
        def lihat():
            return state

        return TestClient(app), state

    client, _ = start()
    client.get("/")
    assert list(tmp_path.iterdir()) == []  # membuka halaman saja tidak menulis apa pun
    client.post("/ubah")
    _, restarted = start()
    assert restarted == {"items": ["awal", "baru"], "mode": {"enabled": False}}

    (tmp_path / "simulator_uji.json").write_text("{rusak", encoding="utf-8")
    _, fallback = start()
    assert fallback == {"items": ["awal"], "mode": {"enabled": True}}


def test_ngrok_partner_url_update_and_reseed_preserves_custom_url(hrm_client: TestClient, monkeypatch):
    partners = hrm_client.get("/api/v1/integration/partners").json()
    crm = next(p for p in partners if p["partner_key"] == "crm")
    scm = next(p for p in partners if p["partner_key"] == "scm")
    assert scm["base_url"] == "http://127.0.0.1:5003"

    upd = hrm_client.put(
        "/api/v1/integration/partners/crm",
        json={
            "base_url": "https://crm-custom.ngrok-free.app",
            "auth_type": crm["auth_type"],
            "token_endpoint": crm["token_endpoint"],
            "client_id": crm["client_id"],
            "client_secret": "",
            "api_key_header": crm["api_key_header"],
            "api_key_value": "",
            "endpoints": crm["endpoints"],
            "field_mapping": crm["field_mapping"],
            "is_active": True,
        },
    )
    assert upd.status_code == 200

    # auth_type selain OAUTH_BEARER (API_KEY/NONE) ditolak (envelope validasi repo: 400)
    for bad_auth in ("API_KEY", "NONE"):
        rejected = hrm_client.put(
            "/api/v1/integration/partners/crm",
            json={
                "base_url": crm["base_url"],
                "auth_type": bad_auth,
                "token_endpoint": crm["token_endpoint"],
                "client_id": crm["client_id"],
                "client_secret": "",
                "api_key_header": crm["api_key_header"],
                "api_key_value": "",
                "endpoints": crm["endpoints"],
                "field_mapping": crm["field_mapping"],
                "is_active": True,
            },
        )
        assert rejected.status_code == 400, bad_auth

    seed_database(preserve_partners=True, db_path=cfg.HRM_DB_PATH)
    partners_after = hrm_client.get("/api/v1/integration/partners").json()
    crm_after = next(p for p in partners_after if p["partner_key"] == "crm")
    assert crm_after["base_url"] == "https://crm-custom.ngrok-free.app"

    monkeypatch.setenv("SCM_BASE_URL", "https://scm-env.ngrok-free.dev")
    seed_database(preserve_partners=True, db_path=cfg.HRM_DB_PATH)
    scm_after = next(p for p in hrm_client.get("/api/v1/integration/partners").json() if p["partner_key"] == "scm")
    assert scm_after["base_url"] == "https://scm-env.ngrok-free.dev"
def test_inbound_oauth_and_external_endpoints(hrm_client: TestClient):
    # Tanpa token -> 401
    assert hrm_client.get("/api/v1/external/employees").status_code == 401

    # Secret salah -> 401
    bad_tok = hrm_client.post("/oauth/token", json={"grant_type": "client_credentials", "client_id": "kel7_crm", "client_secret": "salah"})
    assert bad_tok.status_code == 401

    # grant_type wajib client_credentials: salah/kosong/tidak dikirim -> 400
    wrong_grant = hrm_client.post("/oauth/token", json={"grant_type": "password", "client_id": "kel7_crm", "client_secret": "secret-kel7-crm"})
    assert wrong_grant.status_code == 400
    empty_grant = hrm_client.post("/oauth/token", json={"grant_type": "", "client_id": "kel7_crm", "client_secret": "secret-kel7-crm"})
    assert empty_grant.status_code == 400
    missing_grant = hrm_client.post("/oauth/token", json={"client_id": "kel7_crm", "client_secret": "secret-kel7-crm"})
    assert missing_grant.status_code == 400

    # Token valid -> 200
    tok_resp = hrm_client.post("/oauth/token", json={"grant_type": "client_credentials", "client_id": "kel7_crm", "client_secret": "secret-kel7-crm"})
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
    tok = hrm_client.post("/oauth/token", json={"grant_type": "client_credentials", "client_id": "kel8_scm", "client_secret": "secret-kel8-scm"})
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


def _add_applicant(client: TestClient, mr_id: int, name: str, email: str) -> int:
    resp = client.post(
        "/api/v1/applicants",
        json={"manpower_request_id": mr_id, "full_name": name, "email": email, "phone": "0812", "skills": "Gudang"},
    )
    assert resp.status_code == 201
    return resp.json()["id"]


ONBOARDING_DATA = {
    "offered_salary": 6_800_000,
    "start_date": "2026-11-16",
    "hire_bank_name": "BRI",
    "hire_bank_account": "0038123456",
    "npwp": "09.254.294.3-407.000",
    "bpjs_number": "0001234567890",
}


def test_employee_leave_and_auto_onboarding(hrm_client: TestClient):
    mrs = hrm_client.get("/api/v1/manpower-requests").json()
    mr_id = mrs[0]["id"]  # headcount = 2
    app_id = _add_applicant(hrm_client, mr_id, "Bintang Pratama", "bintang.pratama@example.com")

    # Guard 1: anggaran Keuangan belum disetujui -> tidak bisa HIRED
    blocked = hrm_client.patch(f"/api/v1/applicants/{app_id}/stage", json={"stage": "HIRED"})
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "BUDGET_NOT_APPROVED"

    with db_mod.db_session() as conn:
        conn.execute("UPDATE manpower_requests SET finance_budget_status = 'APPROVED' WHERE id = ?", (mr_id,))

    # Guard 2: data offering belum lengkap -> peringatan, karyawan tidak diaktifkan
    incomplete = hrm_client.patch(f"/api/v1/applicants/{app_id}/stage", json={"stage": "HIRED"})
    assert incomplete.status_code == 422
    body = incomplete.json()
    assert body["error"]["code"] == "ONBOARDING_DATA_INCOMPLETE"
    assert "offered_salary" in body["detail"]["missing"]
    assert "tidak bisa diaktifkan" in body["error"]["message"]

    hire = hrm_client.patch(f"/api/v1/applicants/{app_id}/stage", json={"stage": "HIRED", **ONBOARDING_DATA})
    assert hire.status_code == 200
    new_code = hire.json()["hired_employee_code"]
    assert new_code.startswith("EMP-")

    emps = hrm_client.get("/api/v1/employees").json()
    created_emp = next(e for e in emps if e["employee_code"] == new_code)
    assert created_emp["full_name"] == "Bintang Pratama"
    assert created_emp["base_salary"] == 6_800_000  # gaji aktual offering, bukan estimasi MR
    assert created_emp["join_date"] == "2026-11-16"
    assert created_emp["npwp"] and created_emp["bpjs_number"]

    # Pelamar yang sudah HIRED tidak bisa dimundurkan tahapnya
    assert hrm_client.patch(f"/api/v1/applicants/{app_id}/stage", json={"stage": "REJECTED"}).status_code == 409

    # Guard 3: kuota headcount (2) -> pelamar kedua lolos, ketiga ditolak
    second = _add_applicant(hrm_client, mr_id, "Citra Lestari", "citra.lestari@example.com")
    third = _add_applicant(hrm_client, mr_id, "Dodi Firmansyah", "dodi.f@example.com")
    assert hrm_client.patch(f"/api/v1/applicants/{second}/stage", json={"stage": "HIRED", **ONBOARDING_DATA}).status_code == 200
    full = hrm_client.patch(f"/api/v1/applicants/{third}/stage", json={"stage": "HIRED", **ONBOARDING_DATA})
    assert full.status_code == 409
    assert full.json()["error"]["code"] == "HEADCOUNT_FULL"

    # Cuti: jumlah hari dihitung server (Selasa-Rabu = 2 hari kerja), lalu tercatat di absensi
    lv = hrm_client.post(
        "/api/v1/leaves",
        json={
            "employee_id": created_emp["id"],
            "leave_type": "TAHUNAN",
            "start_date": "2026-11-24",
            "end_date": "2026-11-25",
            "days_count": 5,
            "reason": "Urusan keluarga",
        },
    )
    assert lv.status_code == 201
    assert lv.json()["days_count"] == 2

    overlap = hrm_client.post(
        "/api/v1/leaves",
        json={"employee_id": created_emp["id"], "leave_type": "SAKIT", "start_date": "2026-11-25",
              "end_date": "2026-11-26", "reason": "Demam"},
    )
    assert overlap.status_code == 409

    dec = hrm_client.patch(f"/api/v1/leaves/{lv.json()['id']}", json={"status": "APPROVED", "reviewed_by": "HR"})
    assert dec.status_code == 200
    assert dec.json()["attendance_days_written"] == 2

    emps_after = hrm_client.get("/api/v1/employees").json()
    emp_after = next(e for e in emps_after if e["id"] == created_emp["id"])
    assert emp_after["leave_quota"] == 10

    att = [a for a in hrm_client.get("/api/v1/attendance?period=2026-11").json() if a["employee_id"] == created_emp["id"]]
    assert {a["work_date"]: a["status"] for a in att} == {"2026-11-24": "CUTI", "2026-11-25": "CUTI"}


def test_payroll_prorata_for_mid_month_join_and_resign(hrm_client: TestClient):
    emps = {e["employee_code"]: e for e in hrm_client.get("/api/v1/employees").json()}
    # EMP-008 keluar 13 Nov 2026 -> tetap dibayar prorata 10 dari 21 hari kerja
    res = hrm_client.delete(f"/api/v1/employees/{emps['EMP-008']['id']}?resign_date=2026-11-13")
    assert res.status_code == 200
    # Karyawan baru masuk 16 Nov 2026 -> 11 dari 21 hari kerja
    new_emp = hrm_client.post("/api/v1/employees", json={
        "full_name": "Eko Prasetyo", "email": "eko.p@example.com", "department_id": emps["EMP-003"]["department_id"],
        "position_title": "Operator Mesin Press", "join_date": "2026-11-16", "base_salary": 6_300_000,
        "fixed_allowance": 1_050_000,
    })
    assert new_emp.status_code == 201
    # Karyawan dengan tanggal masuk bulan depan belum ikut payroll November
    assert hrm_client.post("/api/v1/employees", json={
        "full_name": "Fajar Nugroho", "email": "fajar.n@example.com", "department_id": emps["EMP-003"]["department_id"],
        "position_title": "Operator CNC", "join_date": "2026-12-01", "base_salary": 6_300_000,
    }).status_code == 201

    run = hrm_client.post("/api/v1/payroll/generate", json={"period": "2026-11", "sync_external": False}).json()["payroll_run"]
    items = {i["employee_code"]: i for i in run["items"]}
    assert "EMP-008" in items
    assert items["EMP-008"]["base_salary"] == round(8_000_000 * 10 / 21)
    assert "keluar 2026-11-13" in items["EMP-008"]["note"]
    new_code = new_emp.json()["employee_code"]
    assert items[new_code]["base_salary"] == round(6_300_000 * 11 / 21)
    assert items[new_code]["fixed_allowance"] == round(1_050_000 * 11 / 21)
    assert "Prorata 11/21" in items[new_code]["note"]
    assert items["EMP-001"]["base_salary"] == 11_500_000  # karyawan penuh tidak diprorata
    assert all(i["full_name"] != "Fajar Nugroho" for i in run["items"])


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
        tok_fin = hrm_client.post("/oauth/token", json={"grant_type": "client_credentials", "client_id": "kel2_keuangan", "client_secret": "secret-kel2-keuangan"}).json()["access_token"]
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
    import requests
    from cloud_entry import create_cloud_app

    test_db = tmp_path / "cloud_hrm.db"
    monkeypatch.setattr(cfg, "HRM_DB_PATH", test_db)
    monkeypatch.setattr(db_mod, "HRM_DB_PATH", test_db)
    port = _free_port()
    monkeypatch.setenv("PORT", str(port))
    _OUTBOUND_TOKEN_CACHE.clear()

    cloud_app = create_cloud_app()
    server = _start_uvicorn_bg(cloud_app, port)
    try:
        base = f"http://127.0.0.1:{port}"
        health = requests.get(f"{base}/health", timeout=5)
        assert health.status_code == 200
        assert health.json()["company_name"] == "PT Panata Jaya Mandiri"
        assert requests.get(f"{base}/", timeout=5).status_code == 200

        session = requests.Session()
        login = session.post(f"{base}/login", data={"username": "admin", "password": "hrm12345"}, timeout=5)
        assert login.status_code == 200
        for mock_path in ("/mock/keuangan/", "/mock/crm/", "/mock/scm/"):
            assert session.get(f"{base}{mock_path}", timeout=5).status_code == 404
    finally:
        server.should_exit = True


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

    # 2. Cek daftar karyawan eksternal manufaktur (k3_valid/k3_expiry_date ikut) serta alias role=sales

    emp_page = hrm_client.get("/employees")
    assert emp_page.status_code == 200
    assert "openCertModal" not in emp_page.text
    assert "cert-modal" not in emp_page.text

    tok = hrm_client.post("/oauth/token", json={"grant_type": "client_credentials", "client_id": "kel8_scm", "client_secret": "secret-kel8-scm"}).json()["access_token"]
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
        partners = {p["partner_key"]: p for p in hrm_client.get("/api/v1/integration/partners").json()}
        for key, port in (("keuangan", p_fin), ("crm", p_crm), ("scm", p_scm)):
            p = partners[key]
            fmap = {**p["field_mapping"], "cost_center_map": {}} if key == "keuangan" else p["field_mapping"]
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
                    "field_mapping": fmap,
                    "is_active": True,
                },
            )
            assert r.status_code == 200

        # H8: Sisa anggaran CC-300 awal 150.000.000 IDR
        rem = hrm_client.get("/api/v1/budgets/CC-300/remaining?period=2026-11")
        assert rem.status_code == 200
        assert rem.json()["remaining_minor"] == 150_000_000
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
        assert rem_after_over["remaining_minor"] == 150_000_000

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
        assert rem_after_mr1["remaining_minor"] == 150_000_000 - 13_000_000

        # H6 Total mismatch langsung ke Mock Keuangan -> 422 PAYROLL_TOTAL_MISMATCH
        fin_tok = requests.post(
            f"http://127.0.0.1:{p_fin}/oauth/token",
            json={"grant_type": "client_credentials", "client_id": "hrm-kel12", "client_secret": "demo"},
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
                "total_gross_minor": 10_000_000,
                "total_deductions_minor": 500_000,
                "total_net_minor": 9_500_000,
                "lines": [{"employee_code": "EMP-001", "cost_center": "CC-100", "gross_salary_minor": 10_000_000, "net_salary_minor": 9_000_000}],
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
        assert rem_released["remaining_minor"] == 150_000_000

        # H4 & H7: Callback FAILED -> tetap SENT_TO_FINANCE, idempotent replay -> 200, conflict -> 409
        cb_tok = hrm_client.post("/oauth/token", json={"grant_type": "client_credentials", "client_id": "kel2_keuangan", "client_secret": "secret-kel2-keuangan"}).json()["access_token"]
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
            "/oauth/token", json={"grant_type": "client_credentials", "client_id": "kel7_crm", "client_secret": "secret-kel7-crm"}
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
        assert rem.json()["remaining_minor"] == 300_000_000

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
        assert sent_emp7["absent_deduction_minor"] == local_emp7["absent_deduction"]
        assert all(
            line["gross_salary_minor"] == line["net_salary_minor"] + line["tax_pph21_minor"] + line["bpjs_deduction_minor"] + line["absent_deduction_minor"]
            for line in sent_lines
        )
        assert all(line["cost_center"] in {"WH-01", "PRD-01"} for line in sent_lines)
        assert posted["total_gross"] == sum(line["gross_salary_minor"] for line in sent_lines)
        assert posted["total_deductions"] == sum(line["tax_pph21_minor"] + line["bpjs_deduction_minor"] + line["absent_deduction_minor"] for line in sent_lines)
        assert posted["total_net"] == sum(line["net_salary_minor"] for line in sent_lines)
        # Satuan bersama: Rp1 = 1, jadi total di Keuangan sama dengan total payroll di HRM
        local_run = hrm_client.get("/api/v1/payroll/2026-11").json()
        assert posted["total_net"] == local_run["total_net"]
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

    token = hrm_client.post("/oauth/token", json={"grant_type": "client_credentials", "client_id": "kel-test-hash", "client_secret": "rahasia-uji-123"})
    assert token.status_code == 200


def test_external_log_summary_only_shows_callers_own_traffic(hrm_client: TestClient):
    tok_crm = hrm_client.post("/oauth/token", json={
        "grant_type": "client_credentials", "client_id": "kel7_crm", "client_secret": "secret-kel7-crm"}).json()["access_token"]
    tok_scm = hrm_client.post("/oauth/token", json={
        "grant_type": "client_credentials", "client_id": "kel8_scm", "client_secret": "secret-kel8-scm"}).json()["access_token"]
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


def test_quick_login_only_works_on_server_computer(hrm_client: TestClient):
    def visitor(base_url="http://localhost:5000", client=("127.0.0.1", 50000)) -> TestClient:
        return TestClient(hrm_client.app, base_url=base_url, client=client, follow_redirects=False)

    for role, target in (("HR_MANAGER", "/"), ("HR_ADMIN", "/"), ("EMPLOYEE", "/portal")):
        local = visitor()
        assert "Masuk sekali klik" in local.get("/login").text
        resp = local.post("/login/cepat", data={"role": role}, headers={"Origin": "http://localhost:5000"})
        assert (resp.status_code, resp.headers["location"]) == (303, target)
        assert local.get("/api/v1/auth/me").json()["role"] == role
    emp_pick = visitor()
    r_pick = emp_pick.post("/login/cepat", data={"role": "EMPLOYEE", "employee_code": "EMP-005"}, headers={"Origin": "http://localhost:5000"})
    assert (r_pick.status_code, r_pick.headers["location"]) == (303, "/portal")
    assert emp_pick.get("/api/v1/auth/me").json()["employee_code"] == "EMP-005"
    assert visitor().post("/login/cepat", data={"role": "SUPER"}).status_code == 400

    ngrok = "https://contoh.ngrok-free.dev"
    outside = (
        (visitor(), {"X-Forwarded-For": "203.0.113.9"}),
        (visitor(), {"X-Forwarded-For": "127.0.0.1"}),
        (visitor(base_url=ngrok), {}),
        (visitor(client=("192.168.1.20", 50000)), {}),
        (visitor(), {"Origin": "https://situs-lain.example"}),
    )
    for client, headers in outside:
        resp = client.post("/login/cepat", data={"role": "HR_MANAGER"}, headers=headers)
        assert resp.status_code == 403, headers
        assert "set-cookie" not in resp.headers
        assert client.get("/api/v1/auth/me").status_code == 401
    assert "Masuk sekali klik" not in visitor(base_url=ngrok).get("/login").text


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
        "grant_type": "client_credentials", "client_id": "kel7_crm", "client_secret": "secret-kel7-crm"}).json()["access_token"]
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

    tok_crm = hrm_client.post("/oauth/token", json={"grant_type": "client_credentials", "client_id": "kel7_crm", "client_secret": "secret-kel7-crm"}).json()["access_token"]
    forbid = hrm_client.post(
        "/api/v1/external/approvals/1",
        headers={"Authorization": f"Bearer {tok_crm}", "Idempotency-Key": "approval:1:crm"},
        json={"kind": "PAYROLL_ACCRUAL", "reference": "PAY-2026-11", "status": "REJECTED", "reason": "x"},
    )
    assert forbid.status_code == 403

    tok_fin = hrm_client.post("/oauth/token", json={"grant_type": "client_credentials", "client_id": "kel2_keuangan", "client_secret": "secret-kel2-keuangan"}).json()["access_token"]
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


def _approve_bonus_via_callback(client: TestClient, period: str) -> dict:
    """Mensimulasikan Finance Manager (Kel. 2) menyetujui tiap reservasi bonus lewat callback."""
    tok = client.post(
        "/oauth/token", json={"grant_type": "client_credentials", "client_id": "kel2_keuangan", "client_secret": "secret-kel2-keuangan"},
    ).json()["access_token"]
    run = client.get(f"/api/v1/bonus/{period}").json()
    for idx, cc in enumerate(run["finance_check_detail"]["cost_centers"], start=1):
        resp = client.post(
            f"/api/v1/external/approvals/{cc.get('approval_id') or idx}",
            headers={"Authorization": f"Bearer {tok}", "Idempotency-Key": f"approval:{cc['reservation_ref']}:APPROVED"},
            json={"kind": "BUDGET_RESERVATION", "reference": cc["reservation_ref"], "status": "APPROVED",
                  "decided_by": "Finance Manager"},
        )
        assert resp.status_code == 200, resp.text
    return client.get(f"/api/v1/bonus/{period}").json()


def test_bonus_system_1_to_3_and_finance_verification(hrm_client: TestClient):
    """Menguji Sistem Bonus (Opsi 1-3), verifikasi Keuangan, penerapan ke Payroll, dan guard budget kurang."""
    p_fin, p_crm, p_scm = _free_port(), _free_port(), _free_port()
    s_fin = _start_uvicorn_bg(fin_app, p_fin)
    s_crm = _start_uvicorn_bg(crm_app, p_crm)
    s_scm = _start_uvicorn_bg(scm_app, p_scm)
    try:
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
                    "client_secret": "",
                    "api_key_header": p["api_key_header"],
                    "api_key_value": "",
                    "endpoints": p["endpoints"],
                    "field_mapping": p["field_mapping"],
                    "is_active": True,
                },
            )
            assert r.status_code == 200

        assert hrm_client.get("/bonus").status_code == 200
        init_get = hrm_client.get("/api/v1/bonus/2026-11")
        assert init_get.status_code == 200
        assert init_get.json()["exists"] is False

        # Cuti EMP-005 (19-20 Nov) disetujui -> tidak dapat bonus kehadiran
        leaves = hrm_client.get("/api/v1/leaves").json()
        lv5 = next(lv for lv in leaves if lv["employee_code"] == "EMP-005")
        assert hrm_client.patch(f"/api/v1/leaves/{lv5['id']}", json={"status": "APPROVED"}).status_code == 200

        gen = hrm_client.post("/api/v1/bonus/generate", json={"period": "2026-11", "sync_external": True})
        assert gen.status_code == 200
        run = gen.json()["bonus_run"]
        assert run["batch_code"] == "BON-2026-11"
        assert run["status"] == "DRAFT"

        items = run["items"]
        emp1 = next(i for i in items if i["employee_code"] == "EMP-001")
        emp3 = next(i for i in items if i["employee_code"] == "EMP-003")
        emp5 = next(i for i in items if i["employee_code"] == "EMP-005")
        emp7 = next(i for i in items if i["employee_code"] == "EMP-007")

        # Belum dinilai atasan = 0 (tidak lagi otomatis 80 / grade B)
        assert emp1["kpi_score"] == 0
        assert emp1["kpi_grade"] == "-"
        assert emp1["kpi_bonus"] == 0
        assert run["kpi_unscored_count"] == len(items)
        assert emp5["crm_deals_count"] > 0
        assert emp5["crm_commission_ref"] > 0
        assert emp5["target_bonus"] == emp5["crm_commission_ref"]
        assert emp3["scm_overtime_hours"] > 0
        assert emp3["target_bonus"] > 0
        assert emp1["attendance_bonus"] == 500_000
        assert emp7["attendance_bonus"] == 0  # ada Alpha
        assert emp5["attendance_bonus"] == 0  # sedang cuti
        assert emp5["leave_days"] == 2

        upd = hrm_client.patch(
            f"/api/v1/bonus/2026-11/items/{emp1['id']}/kpi",
            json={"kpi_score": 95},
        )
        assert upd.status_code == 200
        upd_run = upd.json()
        assert upd_run["finance_check_status"] == "BELUM_CEK"
        upd_emp1 = next(i for i in upd_run["items"] if i["employee_code"] == "EMP-001")
        assert upd_emp1["kpi_grade"] == "A"
        assert upd_emp1["kpi_rate_pct"] == 20.0
        assert upd_emp1["kpi_bonus"] == round(emp1["base_salary"] * 0.20)
        assert upd_emp1["total_bonus"] == upd_emp1["kpi_bonus"] + upd_emp1["target_bonus"] + 500_000

        # KPI di bawah minimal wajib diberi tindak lanjut sebelum diajukan ke Keuangan
        low = hrm_client.patch(f"/api/v1/bonus/2026-11/items/{emp7['id']}/kpi", json={"kpi_score": 60})
        assert low.json()["kpi_followup_missing"] == [emp7["full_name"]]
        blocked = hrm_client.post("/api/v1/bonus/2026-11/verify-finance")
        assert blocked.status_code == 400
        assert "tindak lanjut" in blocked.json()["error"]["message"]
        fu = hrm_client.patch(
            f"/api/v1/bonus/2026-11/items/{emp7['id']}/kpi",
            json={"kpi_score": 60, "followup_note": "Coaching mingguan dengan supervisor QC selama 1 bulan"},
        )
        assert fu.json()["kpi_followup_missing"] == []

        # Pengajuan ke Keuangan: dana dikunci, menunggu persetujuan (bukan sekadar cek saldo)
        ver = hrm_client.post("/api/v1/bonus/2026-11/request-approval")
        assert ver.status_code == 200
        ver_body = ver.json()
        assert ver_body["approved"] is False
        assert ver_body["pending"] is True
        assert ver_body["bonus_run"]["status"] == "PENDING_FINANCE_APPROVAL"
        # Kontrak bersama: `*_minor` adalah integer rupiah (Rp1 = 1), tanpa pengali
        from mocks.mock_keuangan import BUDGET_REQUESTS
        sent = {b["request_code"]: b["amount_minor"] for b in BUDGET_REQUESTS if b["request_code"].startswith("BON-")}
        for cc in ver_body["bonus_run"]["finance_check_detail"]["cost_centers"]:
            assert sent[cc["reservation_ref"]] == cc["needed_amount"]
        assert sum(sent.values()) == ver_body["bonus_run"]["total_bonus"]
        assert ver_body["bonus_run"]["finance_check_status"] == "PENDING_APPROVAL"

        # Selama belum disetujui, bonus belum ikut payroll
        pay_pending = hrm_client.post("/api/v1/payroll/generate", json={"period": "2026-11", "sync_external": False})
        assert all(i["other_bonus"] == 0 for i in pay_pending.json()["payroll_run"]["items"])

        approved_run = _approve_bonus_via_callback(hrm_client, "2026-11")
        assert approved_run["status"] == "VERIFIED_FINANCE"
        assert approved_run["finance_check_status"] == "APPROVED"

        pay_gen = hrm_client.post("/api/v1/payroll/generate", json={"period": "2026-11", "sync_external": True})
        assert pay_gen.status_code == 200
        pay_emp1 = next(i for i in pay_gen.json()["payroll_run"]["items"] if i["employee_code"] == "EMP-001")
        assert pay_emp1["other_bonus"] == upd_emp1["total_bonus"]
        pay_emp5 = next(i for i in pay_gen.json()["payroll_run"]["items"] if i["employee_code"] == "EMP-005")
        assert pay_emp5["crm_commission"] == emp5["crm_commission_ref"]
        assert pay_emp5["other_bonus"] == emp5["kpi_bonus"] + emp5["attendance_bonus"]
        assert hrm_client.get("/api/v1/bonus/2026-11").json()["status"] == "APPLIED_TO_PAYROLL"

        sub = hrm_client.post("/api/v1/payroll/2026-11/submit-finance")
        assert sub.status_code == 200
        assert sub.json()["status"] == "SENT_TO_FINANCE"

        gen12 = hrm_client.post("/api/v1/bonus/generate", json={"period": "2026-12", "sync_external": False})
        assert gen12.status_code == 200
        emp1_12 = next(i for i in gen12.json()["bonus_run"]["items"] if i["employee_code"] == "EMP-001")
        hrm_client.patch(f"/api/v1/bonus/2026-12/items/{emp1_12['id']}/kpi", json={"kpi_score": 95})
        COST_CENTER_BUDGETS["WH-01"]["allocated_minor"] = 100_000
        COST_CENTER_BUDGETS["CC-100"]["allocated_minor"] = 100_000
        ver12 = hrm_client.post("/api/v1/bonus/2026-12/verify-finance")
        assert ver12.status_code == 200
        ver12_body = ver12.json()
        assert ver12_body["approved"] is False
        assert ver12_body["bonus_run"]["status"] == "BUDGET_INSUFFICIENT"
        assert ver12_body["bonus_run"]["finance_check_status"] == "INSUFFICIENT"
    finally:
        reset_mock_state()
        s_fin.should_exit = True
        s_crm.should_exit = True
        s_scm.should_exit = True


def test_manufacturing_labor_categories_shifts_and_3track_bonus(hrm_client: TestClient):
    """Menguji klasifikasi Direct/Indirect/Sales, shift pabrik 1/2/3, tunjangan shift, dan bonus 3 jalur."""
    all_emps = hrm_client.get("/api/v1/employees").json()
    by_code = {e["employee_code"]: e for e in all_emps}
    assert by_code["EMP-003"]["labor_category"] == "DIRECT_LABOR"
    assert by_code["EMP-001"]["labor_category"] == "INDIRECT_LABOR"
    assert by_code["EMP-002"]["labor_category"] == "INDIRECT_LABOR"
    assert by_code["EMP-004"]["labor_category"] == "INDIRECT_LABOR"
    assert by_code["EMP-005"]["labor_category"] == "COMMERCIAL_SALES"
    assert by_code["EMP-006"]["labor_category"] == "COMMERCIAL_SALES"

    direct_only = hrm_client.get("/api/v1/employees?labor_category=DIRECT_LABOR").json()
    assert [e["employee_code"] for e in direct_only] == ["EMP-003"]

    dash = hrm_client.get("/api/v1/dashboard").json()
    lbd = {x["labor_category"]: x for x in dash["labor_category_breakdown"]}
    assert lbd["DIRECT_LABOR"]["total_employees"] == 1
    assert lbd["COMMERCIAL_SALES"]["total_employees"] == 2
    assert lbd["INDIRECT_LABOR"]["total_employees"] == 5

    assert hrm_client.post("/api/v1/attendance", json={
        "employee_id": by_code["EMP-003"]["id"], "work_date": "2026-11-10",
        "status": "HADIR", "shift_code": "SHIFT_2", "regular_hours": 8.0, "overtime_hours": 0.0,
    }).status_code == 201
    assert hrm_client.post("/api/v1/attendance", json={
        "employee_id": by_code["EMP-003"]["id"], "work_date": "2026-11-11",
        "status": "HADIR", "shift_code": "SHIFT_3", "regular_hours": 8.0, "overtime_hours": 0.0,
    }).status_code == 201
    assert hrm_client.post("/api/v1/attendance", json={
        "employee_id": by_code["EMP-005"]["id"], "work_date": "2026-11-10",
        "status": "HADIR", "shift_code": "SHIFT_3", "regular_hours": 8.0, "overtime_hours": 0.0,
    }).status_code == 201

    pg = hrm_client.post("/api/v1/payroll/generate", json={"period": "2026-11", "sync_external": False})
    assert pg.status_code == 200
    p_items = {it["employee_code"]: it for it in pg.json()["payroll_run"]["items"]}
    assert p_items["EMP-003"]["shift_allowance"] == 95_000
    assert p_items["EMP-005"]["shift_allowance"] == 0

    p_fin, p_crm, p_scm = _free_port(), _free_port(), _free_port()
    s_fin = _start_uvicorn_bg(fin_app, p_fin)
    s_crm = _start_uvicorn_bg(crm_app, p_crm)
    s_scm = _start_uvicorn_bg(scm_app, p_scm)
    try:
        partners = {p["partner_key"]: p for p in hrm_client.get("/api/v1/integration/partners").json()}
        for key, port in (("keuangan", p_fin), ("crm", p_crm), ("scm", p_scm)):
            p = partners[key]
            assert hrm_client.put(
                f"/api/v1/integration/partners/{key}",
                json={
                    "base_url": f"http://127.0.0.1:{port}",
                    "auth_type": p["auth_type"],
                    "token_endpoint": p["token_endpoint"],
                    "client_id": p["client_id"],
                    "client_secret": "",
                    "api_key_header": p["api_key_header"],
                    "api_key_value": "",
                    "endpoints": p["endpoints"],
                    "field_mapping": p["field_mapping"],
                    "is_active": True,
                },
            ).status_code == 200

        b_gen = hrm_client.post("/api/v1/bonus/generate", json={"period": "2026-11", "sync_external": True})
        assert b_gen.status_code == 200
        b_run = b_gen.json()["bonus_run"]
        assert len(b_run["labor_category_summary"]) == 3
        b_items = {it["employee_code"]: it for it in b_run["items"]}
        assert b_items["EMP-003"]["target_bonus"] > 0
        assert b_items["EMP-001"]["target_bonus"] == 0
        assert b_items["EMP-005"]["target_bonus"] > 0

        assert hrm_client.post("/api/v1/bonus/2026-11/verify-finance").json()["pending"] is True
        assert _approve_bonus_via_callback(hrm_client, "2026-11")["status"] == "VERIFIED_FINANCE"
        pg2 = hrm_client.post("/api/v1/payroll/generate", json={"period": "2026-11", "sync_external": True})
        assert pg2.status_code == 200
        p2_emp3 = next(i for i in pg2.json()["payroll_run"]["items"] if i["employee_code"] == "EMP-003")
        assert p2_emp3["shift_allowance"] == 95_000
        assert p2_emp3["other_bonus"] == b_items["EMP-003"]["total_bonus"]
        assert hrm_client.post("/api/v1/payroll/2026-11/submit-finance").status_code == 200
    finally:
        reset_mock_state()
        s_fin.should_exit = True
        s_crm.should_exit = True
        s_scm.should_exit = True


def test_scm_daily_overtime_no_double_count_and_per_employee_payment(hrm_client: TestClient):
    """Lembur SCM disimpan per tanggal, lembur manual diabaikan bila ada SCM, dan status bayar per karyawan."""
    emps = {e["employee_code"]: e for e in hrm_client.get("/api/v1/employees").json()}
    # Lembur manual 3 jam untuk EMP-003 yang juga punya data lembur di SCM (6 jam)
    assert hrm_client.post("/api/v1/attendance", json={
        "employee_id": emps["EMP-003"]["id"], "work_date": "2026-11-09", "status": "HADIR",
        "regular_hours": 8.0, "overtime_hours": 3.0,
    }).status_code == 201

    p_fin, p_crm, p_scm = _free_port(), _free_port(), _free_port()
    servers = [_start_uvicorn_bg(fin_app, p_fin), _start_uvicorn_bg(crm_app, p_crm), _start_uvicorn_bg(scm_app, p_scm)]
    try:
        partners = {p["partner_key"]: p for p in hrm_client.get("/api/v1/integration/partners").json()}
        for key, port in (("keuangan", p_fin), ("crm", p_crm), ("scm", p_scm)):
            p = partners[key]
            assert hrm_client.put(f"/api/v1/integration/partners/{key}", json={
                "base_url": f"http://127.0.0.1:{port}", "auth_type": p["auth_type"],
                "token_endpoint": p["token_endpoint"], "client_id": p["client_id"], "client_secret": "",
                "api_key_header": p["api_key_header"], "api_key_value": "", "endpoints": p["endpoints"],
                "field_mapping": p["field_mapping"], "is_active": True,
            }).status_code == 200

        run = hrm_client.post("/api/v1/payroll/generate", json={"period": "2026-11", "sync_external": True}).json()["payroll_run"]
        emp3 = next(i for i in run["items"] if i["employee_code"] == "EMP-003")
        assert emp3["overtime_hours"] == 6.0  # hanya SCM, 3 jam manual tidak ikut
        assert "diabaikan" in emp3["note"]

        scm_rows = [a for a in hrm_client.get("/api/v1/attendance?period=2026-11").json()
                    if a["source"] == "SCM_SYNC" and a["employee_code"] == "EMP-003"]
        assert sorted(a["work_date"] for a in scm_rows) == ["2026-11-04", "2026-11-11", "2026-11-18"]

        assert hrm_client.post("/api/v1/payroll/2026-11/submit-finance").status_code == 200
        tok = hrm_client.post("/oauth/token", json={"grant_type": "client_credentials", "client_id": "kel2_keuangan", "client_secret": "secret-kel2-keuangan"}).json()["access_token"]
        lines = [{"employee_code": i["employee_code"], "payment_status": "FAILED" if i["employee_code"] == "EMP-006" else "PAID"}
                 for i in run["items"]]
        cb = hrm_client.post(
            "/api/v1/external/payroll/PAY-2026-11/payment-callback",
            headers={"Authorization": f"Bearer {tok}", "Idempotency-Key": "payment:payroll:PAY-2026-11:partial"},
            json={"status": "PAID", "note": "1 rekening ditolak bank", "lines": lines},
        )
        assert cb.status_code == 200
        assert cb.json()["status"] == "PARTIAL_PAID"
        assert cb.json()["payment_summary"]["failed"] == 1

        items = {i["employee_code"]: i for i in hrm_client.get("/api/v1/payroll/2026-11").json()["items"]}
        assert items["EMP-006"]["payment_status"] == "FAILED"
        assert items["EMP-001"]["payment_status"] == "PAID"
        # Slip karyawan yang sudah dibayar tetap terbit; yang gagal transfer ditahan sendiri
        assert hrm_client.get(f"/api/v1/payroll/payslip/{items['EMP-001']['id']}").status_code == 200
        assert hrm_client.get(f"/api/v1/payroll/payslip/{items['EMP-006']['id']}").status_code == 422
        # Batch PARTIAL_PAID terkunci dari hitung ulang
        assert hrm_client.post("/api/v1/payroll/generate", json={"period": "2026-11", "sync_external": False}).status_code == 400

        retry = hrm_client.post(
            "/api/v1/external/payroll/PAY-2026-11/payment-callback",
            headers={"Authorization": f"Bearer {tok}", "Idempotency-Key": "payment:payroll:PAY-2026-11:retry-emp6"},
            json={"status": "PAID", "lines": [{"employee_code": "EMP-006", "payment_status": "PAID"}]},
        )
        assert retry.json()["status"] == "PAID"
    finally:
        for srv in servers:
            srv.should_exit = True


def test_pph21_ter_pp58_and_full_bpjs_calculation(hrm_client: TestClient):
    """Memastikan PPh 21 TER PP 58/2023 (A/B/C) & BPJS lengkap (karyawan vs perusahaan) akurat & kompatibel dengan Keuangan."""
    from hrm_app.services.tax_bpjs import calculate_tax_and_bpjs

    # 1. Uji unit kalkulator resmi: TK/0 (TER A), K/1 (TER B), K/3 (TER C) + cap BPJS & JKK pabrik
    res_a = calculate_tax_and_bpjs(15_000_000, 15_000_000, ptkp_status="TK/0", labor_category="DIRECT_LABOR")
    assert res_a["bpjs_kes_emp"] == 120_000  # cap Rp 12 jt * 1%
    assert res_a["bpjs_jht_emp"] == 300_000  # 2% * 15 jt (tanpa cap)
    assert res_a["bpjs_jp_emp"] == 105_474   # cap Rp 10.547.400 * 1%
    assert res_a["bpjs_deduction"] == 120_000 + 300_000 + 105_474
    assert res_a["bpjs_kes_comp"] == 480_000  # cap 12 jt * 4%
    assert res_a["bpjs_jht_comp"] == 555_000  # 3.7% * 15 jt
    assert res_a["bpjs_jp_comp"] == 210_948   # cap 10.547.400 * 2%
    assert res_a["bpjs_jkk_comp"] == round(15_000_000 * 0.0089)  # risiko pabrik 0.89%
    assert res_a["bpjs_jkm_comp"] == 45_000   # 0.30% * 15 jt
    assert res_a["ter_category"] == "A"
    assert res_a["taxable_gross"] == 15_000_000 + 480_000 + res_a["bpjs_jkk_comp"] + 45_000
    assert res_a["tax_pph21"] == round(res_a["taxable_gross"] * res_a["ter_rate_pct"] / 100.0)

    res_b = calculate_tax_and_bpjs(10_000_000, 10_000_000, ptkp_status="K/1", labor_category="INDIRECT_LABOR")
    assert res_b["ter_category"] == "B"
    assert res_b["bpjs_jkk_comp"] == 24_000  # risiko kantor/indirect 0.24%

    res_c = calculate_tax_and_bpjs(10_000_000, 10_000_000, ptkp_status="K/3", labor_category="COMMERCIAL_SALES")
    assert res_c["ter_category"] == "C"
    assert res_c["tax_pph21"] <= res_b["tax_pph21"]

    # 2. Uji integrasi Payroll + kontrak Keuangan
    depts = {d["code"]: d["id"] for d in hrm_client.get("/api/v1/departments").json()}
    created = hrm_client.post("/api/v1/employees", json={
        "employee_code": "EMP-TER1", "full_name": "Karyawan TER C", "email": "terc@panata.co.id",
        "department_id": depts["PRD"], "position_title": "Operator Mesin Press", "labor_category": "DIRECT_LABOR",
        "join_date": "2026-01-01", "base_salary": 12_000_000, "fixed_allowance": 3_000_000,
        "ptkp_status": "K/3", "bank_name": "BCA", "bank_account": "1234567890",
    })
    assert created.status_code == 201 and created.json()["ptkp_status"] == "K/3"

    pg = hrm_client.post("/api/v1/payroll/generate", json={"period": "2026-11", "sync_external": False})
    assert pg.status_code == 200
    it = next(i for i in pg.json()["payroll_run"]["items"] if i["employee_code"] == "EMP-TER1")
    assert it["ptkp_status"] == "K/3"
    assert it["ter_category"] == "C"
    assert it["bpjs_deduction"] == it["bpjs_kes_emp"] + it["bpjs_jht_emp"] + it["bpjs_jp_emp"]
    assert it["bpjs_company_total"] == (
        it["bpjs_kes_comp"] + it["bpjs_jht_comp"] + it["bpjs_jp_comp"] + it["bpjs_jkk_comp"] + it["bpjs_jkm_comp"]
    )
    assert it["bpjs_company_total"] > 0

    p_fin = _free_port()
    s_fin = _start_uvicorn_bg(fin_app, p_fin)
    try:
        keu = next(p for p in hrm_client.get("/api/v1/integration/partners").json() if p["partner_key"] == "keuangan")
        assert hrm_client.put("/api/v1/integration/partners/keuangan", json={
            "base_url": f"http://127.0.0.1:{p_fin}", "auth_type": keu["auth_type"],
            "token_endpoint": keu["token_endpoint"], "client_id": keu["client_id"], "client_secret": "",
            "api_key_header": keu["api_key_header"], "api_key_value": "", "endpoints": keu["endpoints"],
            "field_mapping": keu["field_mapping"], "is_active": True,
        }).status_code == 200
        sub = hrm_client.post("/api/v1/payroll/2026-11/submit-finance")
        assert sub.status_code == 200
    finally:
        reset_mock_state()
        s_fin.should_exit = True


def test_rbac_three_roles_and_employee_portal(tmp_path, monkeypatch):
    """Memastikan RBAC 3 peran (HR_MANAGER, HR_ADMIN, EMPLOYEE) dan fitur Portal Karyawan tanpa panggilan eksternal."""
    test_db = tmp_path / "rbac.db"
    monkeypatch.setattr(cfg, "HRM_DB_PATH", test_db)
    monkeypatch.setattr(db_mod, "HRM_DB_PATH", test_db)
    seed_database(force_reset=True, preserve_partners=False, db_path=test_db)
    _seed_test_manufacturing_records(test_db)
    app = create_app()

    with (
        TestClient(app) as mgr,
        TestClient(app) as staff,
        TestClient(app) as emp_user,
        TestClient(app) as emp_sales,
    ):
        assert mgr.post("/login", data={"username": "admin", "password": "hrm12345"}).status_code == 200
        assert staff.post("/login", data={"username": "hrstaff", "password": "hrstaff123"}).status_code == 200
        emp_login = emp_user.post("/login", data={"username": "karyawan", "password": "karyawan123"}, follow_redirects=False)
        assert emp_login.status_code == 303 and emp_login.headers["location"] == "/portal"
        sales_login = emp_sales.post("/login", data={"username": "emp-005", "password": "karyawan123"}, follow_redirects=False)
        assert sales_login.status_code == 303 and sales_login.headers["location"] == "/portal"

        # 1. Pemisahan wewenang RBAC: HR_ADMIN & EMPLOYEE diblokir sesuai batas perannya
        assert staff.get("/api/v1/employees").status_code == 200
        assert staff.get("/").status_code == 200
        assert staff.get("/payroll").status_code == 403
        assert staff.get("/bonus").status_code == 403
        assert staff.get("/integration").status_code == 403
        assert staff.get("/portal").status_code == 403
        assert mgr.get("/portal").status_code == 403
        assert mgr.get("/api/v1/portal/dashboard").status_code == 403

        for hr_path in ("/employees", "/attendance", "/recruitment", "/bonus", "/payroll", "/integration"):
            assert emp_user.get(hr_path).status_code == 403
        for hr_api in ("/api/v1/employees", "/api/v1/payroll/2026-11", "/api/v1/bonus/2026-11", "/api/v1/integration/partners"):
            assert emp_user.get(hr_api).status_code == 403
        assert emp_user.get("/", follow_redirects=False).headers["location"] == "/portal"

        # 2. Portal Karyawan (/portal & /api/v1/portal/dashboard) — 100% lokal tanpa panggilan keluar
        assert emp_user.get("/portal").status_code == 200
        dash = emp_user.get("/api/v1/portal/dashboard?period=2026-11")
        assert dash.status_code == 200
        d = dash.json()
        assert d["profile"]["employee_code"] == "EMP-003"
        assert d["bonus"]["track"] == "ops"
        assert len(d["bonus"]["kpi_tiers"]) == 4
        assert d["payroll"]["fixed_structure"]["base_salary"] == d["profile"]["base_salary"]
        assert emp_sales.get("/api/v1/portal/dashboard?period=2026-11").json()["profile"]["employee_code"] == "EMP-005"

        # 3. Pengajuan cuti mandiri oleh karyawan -> approval oleh HR Manager -> kuota & absensi terupdate
        quota_before = d["leaves"]["quota_remaining"]
        lv = emp_user.post("/api/v1/portal/leaves", json={
            "leave_type": "TAHUNAN", "start_date": "2026-11-23", "end_date": "2026-11-24", "reason": "Urusan keluarga",
        })
        assert lv.status_code == 201
        lv_id = lv.json()["id"]
        assert emp_user.patch(f"/api/v1/leaves/{lv_id}", json={"status": "APPROVED"}).status_code == 403
        assert staff.patch(f"/api/v1/leaves/{lv_id}", json={"status": "APPROVED"}).status_code == 403
        assert mgr.patch(f"/api/v1/leaves/{lv_id}", json={"status": "APPROVED"}).status_code == 200

        d_after_lv = emp_user.get("/api/v1/portal/dashboard?period=2026-11").json()
        assert d_after_lv["leaves"]["quota_remaining"] == quota_before - 2
        assert d_after_lv["attendance"]["summary"]["counts"]["CUTI"] >= 2

        # 4. Bonus, Surat Peringatan (SP1 & tindak lanjut KPI), dan Slip Gaji
        bgen = mgr.post("/api/v1/bonus/generate", json={"period": "2026-11", "sync_external": False})
        assert bgen.status_code == 200
        emp3_b = next(i for i in bgen.json()["bonus_run"]["items"] if i["employee_code"] == "EMP-003")
        assert mgr.patch(
            f"/api/v1/bonus/2026-11/items/{emp3_b['id']}/kpi",
            json={"kpi_score": 65, "followup_note": "Coaching SOP mesin CNC"},
        ).status_code == 200

        emps = {e["employee_code"]: e for e in mgr.get("/api/v1/employees").json()}
        sp = mgr.post("/api/v1/warnings", json={
            "employee_id": emps["EMP-003"]["id"],
            "sp_level": "SP1",
            "issued_date": "2026-11-26",
            "valid_until": "2027-05-26",
            "reason": "Evaluasi kedisiplinan shift",
            "description": "Peringatan pertama terkait keterlambatan berulang.",
        })
        assert sp.status_code == 201
        sp_id = sp.json()["id"]

        pg = mgr.post("/api/v1/payroll/generate", json={"period": "2026-11", "sync_external": False})
        assert pg.status_code == 200
        p_items = {i["employee_code"]: i for i in pg.json()["payroll_run"]["items"]}

        # Sebelum dibayar: slip gaji terkunci 422; milik karyawan lain ditolak 403
        locked = emp_user.get(f"/api/v1/portal/payslip/{p_items['EMP-003']['id']}")
        assert locked.status_code == 422
        assert locked.json()["error"]["code"] == "PAYSLIP_NOT_PAID"
        assert emp_user.get(f"/api/v1/portal/payslip/{p_items['EMP-001']['id']}").status_code == 403

        with db_mod.db_session(test_db) as conn:
            conn.execute("UPDATE payroll_runs SET status = 'PAID' WHERE period = '2026-11'")
            conn.execute("UPDATE payroll_items SET payment_status = 'PAID'")

        slip_ok = emp_user.get(f"/api/v1/portal/payslip/{p_items['EMP-003']['id']}")
        assert slip_ok.status_code == 200
        assert slip_ok.json()["employee_code"] == "EMP-003"

        # Konfirmasi Surat Peringatan oleh karyawan
        d_full = emp_user.get("/api/v1/portal/dashboard?period=2026-11").json()
        assert len(d_full["warnings"]["formal_letters"]) == 1
        assert len(d_full["warnings"]["kpi_disciplinary_notes"]) == 1
        assert d_full["warnings"]["active_count"] == 2
        ack = emp_user.post(f"/api/v1/portal/warnings/{sp_id}/acknowledge")
        assert ack.status_code == 200 and ack.json()["acknowledged_at"] != ""

        # Pastikan tidak ada panggilan outbound ke divisi lain sama sekali
        with db_mod.db_session(test_db) as conn:
            outbound_cnt = conn.execute(
                "SELECT COUNT(*) FROM integration_logs WHERE direction = 'OUTBOUND'"
            ).fetchone()[0]
        assert outbound_cnt == 0
