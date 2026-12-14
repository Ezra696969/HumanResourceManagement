"""Inisialisasi struktur dasar Sistem HRM PT Panata Jaya Mandiri (tanpa data sintetis)."""
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from hrm_app.auth import hash_secret
from hrm_app.database import db_session, init_schema

COMPANY_PROFILE = {
    "theme_key": "manufaktur",
    "company_name": "PT Panata Jaya Mandiri",
    "industry_label": "Manufaktur Komponen Otomotif & OEM",
    "description": (
        "PT Panata Jaya Mandiri adalah perusahaan manufaktur komponen otomotif OEM dengan fokus "
        "pengelolaan upah buruh pabrik per cost center, shift & lembur lini produksi, "
        "gudang bahan baku & penerimaan barang 3-way match (SCM/Keuangan), serta akun pelanggan OEM (CRM)."
    ),
}

DEFAULT_DEPARTMENTS = [
    ("HRD", "Human Resources & People Ops", "CC-100", "Manajemen SDM pabrik, shift kerja, dan payroll."),
    ("PRD", "Produksi Komponen Otomotif", "CC-200", "Lini produksi stamping/CNC otomotif, pencatatan upah buruh pabrik per cost center, dan quality control."),
    ("SCM", "Warehouse, Logistik & Procurement", "CC-300", "Gudang bahan baku otomotif, Goods Receipt (GR) PO 3-way match, dan pengiriman OEM."),
    ("SLS", "B2B Sales & OEM Account (CRM)", "CC-400", "Penjualan komponen otomotif ke customer OEM dan distributor (termin & komisi)."),
    ("FIN", "Finance, Treasury & Cost Accounting", "CC-500", "Three-way match AP (PO/GR/Invoice), aging piutang OEM, dan pembayaran gaji per cost center."),
]

def _build_default_partners() -> list[dict[str, Any]]:
    """Menyusun konfigurasi default mitra dari environment variable (.env)."""
    return [
        {
            "partner_key": "keuangan",
            "partner_name": "Sistem Keuangan & Akuntansi",
            "group_label": "Kelompok 2",
            "base_url": os.environ.get("KEUANGAN_BASE_URL", "http://127.0.0.1:5001").strip().rstrip("/"),
            "auth_type": "OAUTH_BEARER",
            "token_endpoint": "/oauth/token",
            "client_id": os.environ.get("KEUANGAN_CLIENT_ID", "hrm-kel12").strip(),
            "client_secret": os.environ.get("KEUANGAN_CLIENT_SECRET", "").strip(),
            "api_key_header": "X-API-Key",
            "api_key_value": os.environ.get("KEUANGAN_API_KEY", "").strip(),
            "endpoints_json": json.dumps({
                "health": "/healthz",
                "submit_payroll": "/v1/payroll-accruals",
                "check_payroll_status": "/v1/payroll-accruals/{run_id}",
                "check_recruitment_budget": "/v1/budget-reservations",
                "check_budget_remaining": "/v1/budgets/{cost_center}/remaining",
            }),
            "field_mapping_json": json.dumps({
                "batch_code_field": "payroll_run_id",
                "total_amount_field": "total_net_minor",
                "status_field": "status",
                "reference_field": "finance_ref",
                "approved_field": "approved",
                "cost_center_map": {
                    "CC-100": "WH-01",
                    "CC-200": "CC-200",
                    "CC-300": "WH-01",
                    "CC-400": "WH-01",
                    "CC-500": "WH-01",
                },
            }),
        },
        {
            "partner_key": "crm",
            "partner_name": "Sistem CRM (Customer & Sales)",
            "group_label": "Kelompok 7",
            "base_url": os.environ.get("CRM_BASE_URL", "http://127.0.0.1:5002").strip().rstrip("/"),
            "auth_type": "OAUTH_BEARER",
            "token_endpoint": "/oauth/token",
            "client_id": os.environ.get("CRM_CLIENT_ID", "hrm_kel12").strip(),
            "client_secret": os.environ.get("CRM_CLIENT_SECRET", "").strip(),
            "api_key_header": "X-API-Key",
            "api_key_value": os.environ.get("CRM_API_KEY", "").strip(),
            "endpoints_json": json.dumps({
                "health": "/health",
                "get_commissions": "/v1/sales/komisi",
            }),
            "field_mapping_json": json.dumps({
                "period_query_param": "periode",
                "items_key": "items",
                "employee_code_field": "kode_karyawan",
                "commission_field": "total_komisi",
                "deals_count_field": "jumlah_deal",
            }),
        },
        {
            "partner_key": "scm",
            "partner_name": "Sistem SCM (Supply Chain)",
            "group_label": "Kelompok 8",
            "base_url": os.environ.get("SCM_BASE_URL", "http://127.0.0.1:5003").strip().rstrip("/"),
            "auth_type": "OAUTH_BEARER",
            "token_endpoint": "/oauth/token",
            "client_id": os.environ.get("SCM_CLIENT_ID", "hrm_kel12").strip(),
            "client_secret": os.environ.get("SCM_CLIENT_SECRET", "").strip(),
            "api_key_header": "X-API-Key",
            "api_key_value": os.environ.get("SCM_API_KEY", "").strip(),
            "endpoints_json": json.dumps({
                "health": "/health",
                "get_overtime": "/v1/operasional/lembur",
            }),
            "field_mapping_json": json.dumps({
                "period_query_param": "periode",
                "items_key": "items",
                "employee_code_field": "kode_karyawan",
                "overtime_hours_field": "total_jam_lembur",
                "note_field": "catatan",
            }),
        },
    ]


def _build_default_inbound_clients() -> list[tuple[str, str, str, str]]:
    """Menyusun daftar client OAuth inbound awal dari environment variable (.env)."""
    return [
        ("kel2_keuangan", os.environ.get("HRM_INBOUND_KEUANGAN_SECRET", "").strip(), "Kelompok 2 - Keuangan", "write"),
        ("kel7_crm", os.environ.get("HRM_INBOUND_CRM_SECRET", "").strip(), "Kelompok 7 - CRM", "read,write"),
        ("kel8_scm", os.environ.get("HRM_INBOUND_SCM_SECRET", "").strip(), "Kelompok 8 - SCM", "read,write"),
    ]


def infer_labor_category(position_title: str, integration_role: str = "INTERNAL") -> str:
    """Menentukan kategori tenaga kerja manufaktur: DIRECT_LABOR, INDIRECT_LABOR, atau COMMERCIAL_SALES."""
    if integration_role == "CRM_SALES":
        return "COMMERCIAL_SALES"
    title = (position_title or "").lower()
    direct_kw = ("operator", "buruh", "helper", "stamping", "cnc", "assembl")
    leader_kw = ("supervisor", "manager", "kepala", "lead")
    if any(k in title for k in direct_kw) and not any(k in title for k in leader_kw):
        return "DIRECT_LABOR"
    return "INDIRECT_LABOR"


def _apply_env_base_url_overrides(conn) -> None:
    """Timpa base_url dan kredensial partner dari environment variable (.env) bila terisi."""
    env_specs = (
        ("keuangan", "KEUANGAN_BASE_URL", "KEUANGAN_CLIENT_ID", "KEUANGAN_CLIENT_SECRET", "KEUANGAN_API_KEY"),
        ("crm", "CRM_BASE_URL", "CRM_CLIENT_ID", "CRM_CLIENT_SECRET", "CRM_API_KEY"),
        ("scm", "SCM_BASE_URL", "SCM_CLIENT_ID", "SCM_CLIENT_SECRET", "SCM_API_KEY"),
    )
    for partner_key, url_env, cid_env, csec_env, key_env in env_specs:
        url = os.environ.get(url_env, "").strip().rstrip("/")
        if url:
            conn.execute("UPDATE integration_partners SET base_url = ? WHERE partner_key = ?", (url, partner_key))
        cid = os.environ.get(cid_env, "").strip()
        if cid:
            conn.execute("UPDATE integration_partners SET client_id = ? WHERE partner_key = ?", (cid, partner_key))
        csec = os.environ.get(csec_env, "").strip()
        if csec:
            conn.execute("UPDATE integration_partners SET client_secret = ? WHERE partner_key = ?", (csec, partner_key))
        api_key = os.environ.get(key_env, "").strip()
        if api_key:
            conn.execute("UPDATE integration_partners SET api_key_value = ? WHERE partner_key = ?", (api_key, partner_key))


def seed_database(
    theme_key: str = "manufaktur",
    force_reset: bool = False,
    preserve_partners: bool = True,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Menyiapkan akun operator, profil perusahaan, 5 departemen, dan konfigurasi mitra dari env tanpa data sintetis."""
    init_schema(db_path)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with db_session(db_path) as conn:
        demo_accounts = (
            (
                os.environ.get("HRM_UI_USERNAME", "admin"),
                os.environ.get("HRM_UI_PASSWORD", "hrm12345"),
                "HR Manager (Approver)",
                "HR_MANAGER",
                "",
            ),
            (
                os.environ.get("HRM_STAFF_USERNAME", "hrstaff"),
                os.environ.get("HRM_STAFF_PASSWORD", "hrstaff123"),
                "Staf HR Admin",
                "HR_ADMIN",
                "",
            ),
            (
                os.environ.get("HRM_EMPLOYEE_USERNAME", "karyawan"),
                os.environ.get("HRM_EMPLOYEE_PASSWORD", "karyawan123"),
                "Karyawan (Portal Mandiri)",
                "EMPLOYEE",
                os.environ.get("HRM_EMPLOYEE_CODE", "EMP-003"),
            ),
        )
        for uname, upass, dname, role, ecode in demo_accounts:
            conn.execute(
                """
                INSERT OR IGNORE INTO users (username, password_hash, display_name, role, employee_code, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (uname, hash_secret(upass), dname, role, ecode, now),
            )
        conn.execute("UPDATE users SET role = 'HR_MANAGER' WHERE COALESCE(role, '') = ''")

        existing_profile = conn.execute("SELECT theme_key FROM company_profile WHERE id = 1").fetchone()
        if not existing_profile or force_reset:
            conn.execute("DELETE FROM company_profile")
            conn.execute(
                """
                INSERT INTO company_profile (id, theme_key, company_name, industry_label, description, payroll_cutoff_day, updated_at)
                VALUES (1, ?, ?, ?, ?, 25, ?)
                """,
                (
                    COMPANY_PROFILE["theme_key"],
                    COMPANY_PROFILE["company_name"],
                    COMPANY_PROFILE["industry_label"],
                    COMPANY_PROFILE["description"],
                    now,
                ),
            )

        if conn.execute("SELECT COUNT(*) FROM departments").fetchone()[0] == 0:
            for code, name, cc, desc in DEFAULT_DEPARTMENTS:
                conn.execute(
                    "INSERT INTO departments (code, name, cost_center, description) VALUES (?, ?, ?, ?)",
                    (code, name, cc, desc),
                )

        existing_partners = conn.execute("SELECT COUNT(*) FROM integration_partners").fetchone()[0]
        if existing_partners == 0 or not preserve_partners:
            if not preserve_partners:
                conn.execute("DELETE FROM integration_partners")
            for p in _build_default_partners():
                conn.execute(
                    """
                    INSERT OR REPLACE INTO integration_partners (
                        partner_key, partner_name, group_label, base_url, auth_type, token_endpoint,
                        client_id, client_secret, api_key_header, api_key_value,
                        endpoints_json, field_mapping_json, is_active, last_health_status, last_checked_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'UNKNOWN', '')
                    """,
                    (
                        p["partner_key"], p["partner_name"], p["group_label"], p["base_url"],
                        p["auth_type"], p["token_endpoint"], p["client_id"], p["client_secret"],
                        p["api_key_header"], p["api_key_value"], p["endpoints_json"], p["field_mapping_json"],
                    ),
                )

        if conn.execute("SELECT COUNT(*) FROM api_clients").fetchone()[0] == 0:
            for cid, csec, pname, scopes in _build_default_inbound_clients():
                if not csec:
                    continue
                conn.execute(
                    """
                    INSERT INTO api_clients (client_id, client_secret, partner_name, allowed_scopes, is_active, created_at)
                    VALUES (?, ?, ?, ?, 1, ?)
                    """,
                    (cid, hash_secret(csec), pname, scopes, now),
                )

        conn.execute(
            "UPDATE api_clients SET allowed_scopes = 'read,write' "
            "WHERE client_id = 'kel7_crm' AND allowed_scopes = 'read'"
        )

        _apply_env_base_url_overrides(conn)

    return {"seeded": not bool(existing_profile), "theme_key": "manufaktur", "company_name": COMPANY_PROFILE["company_name"]}
