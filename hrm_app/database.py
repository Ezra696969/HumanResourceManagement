"""Inisialisasi koneksi dan skema SQLite untuk Sistem HRM Kelompok 12."""
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from hrm_app.config import HRM_DB_PATH


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS company_profile (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    theme_key TEXT NOT NULL,
    company_name TEXT NOT NULL,
    industry_label TEXT NOT NULL,
    description TEXT NOT NULL,
    payroll_cutoff_day INTEGER NOT NULL DEFAULT 25,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS departments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    cost_center TEXT NOT NULL,
    description TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS employees (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_code TEXT NOT NULL UNIQUE,
    full_name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    phone TEXT DEFAULT '',
    department_id INTEGER NOT NULL REFERENCES departments(id),
    position_title TEXT NOT NULL,
    employment_type TEXT NOT NULL DEFAULT 'TETAP',
    integration_role TEXT NOT NULL DEFAULT 'INTERNAL',
    labor_category TEXT NOT NULL DEFAULT 'INDIRECT_LABOR',
    status TEXT NOT NULL DEFAULT 'AKTIF',
    join_date TEXT NOT NULL,
    base_salary INTEGER NOT NULL CHECK (base_salary >= 0),
    fixed_allowance INTEGER NOT NULL DEFAULT 0,
    overtime_rate INTEGER NOT NULL DEFAULT 50000,
    bank_name TEXT DEFAULT 'BCA',
    bank_account TEXT DEFAULT '',
    leave_quota INTEGER NOT NULL DEFAULT 12,
    k3_expiry_date TEXT,
    resign_date TEXT DEFAULT '',
    ptkp_status TEXT NOT NULL DEFAULT 'TK/0',
    npwp TEXT DEFAULT '',
    bpjs_number TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS certifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    cert_name TEXT NOT NULL,
    issuer TEXT NOT NULL,
    issued_date TEXT NOT NULL,
    expiry_date TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'VALID'
);

CREATE TABLE IF NOT EXISTS attendance_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    work_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'HADIR',
    shift_code TEXT NOT NULL DEFAULT 'SHIFT_1',
    regular_hours REAL NOT NULL DEFAULT 8.0,
    overtime_hours REAL NOT NULL DEFAULT 0.0,
    source TEXT NOT NULL DEFAULT 'INTERNAL',
    note TEXT DEFAULT '',
    leave_request_id INTEGER DEFAULT NULL,
    UNIQUE(employee_id, work_date, source)
);

CREATE TABLE IF NOT EXISTS leave_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    leave_type TEXT NOT NULL DEFAULT 'TAHUNAN',
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    days_count INTEGER NOT NULL CHECK (days_count > 0),
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING',
    reviewed_by TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS manpower_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_code TEXT NOT NULL UNIQUE,
    requester_system TEXT NOT NULL DEFAULT 'INTERNAL',
    department_id INTEGER NOT NULL REFERENCES departments(id),
    position_title TEXT NOT NULL,
    headcount INTEGER NOT NULL DEFAULT 1,
    estimated_salary INTEGER NOT NULL DEFAULT 0,
    period TEXT NOT NULL DEFAULT '2026-11',
    reason TEXT NOT NULL,
    finance_budget_status TEXT NOT NULL DEFAULT 'BELUM_CEK',
    finance_ref TEXT DEFAULT '',
    hiring_status TEXT NOT NULL DEFAULT 'OPEN',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS applicants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    manpower_request_id INTEGER NOT NULL REFERENCES manpower_requests(id) ON DELETE CASCADE,
    full_name TEXT NOT NULL,
    email TEXT NOT NULL,
    phone TEXT DEFAULT '',
    skills TEXT DEFAULT '',
    stage TEXT NOT NULL DEFAULT 'APPLIED',
    hired_employee_code TEXT DEFAULT '',
    offered_salary INTEGER NOT NULL DEFAULT 0,
    start_date TEXT DEFAULT '',
    ptkp_status TEXT NOT NULL DEFAULT 'TK/0',
    bank_name TEXT DEFAULT '',
    bank_account TEXT DEFAULT '',
    npwp TEXT DEFAULT '',
    bpjs_number TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS payroll_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_code TEXT NOT NULL UNIQUE,
    period TEXT NOT NULL UNIQUE,
    total_employees INTEGER NOT NULL DEFAULT 0,
    total_gross INTEGER NOT NULL DEFAULT 0,
    total_deductions INTEGER NOT NULL DEFAULT 0,
    total_net INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'DRAFT',
    finance_batch_ref TEXT DEFAULT '',
    finance_note TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS payroll_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    payroll_run_id INTEGER NOT NULL REFERENCES payroll_runs(id) ON DELETE CASCADE,
    employee_id INTEGER NOT NULL REFERENCES employees(id),
    base_salary INTEGER NOT NULL DEFAULT 0,
    fixed_allowance INTEGER NOT NULL DEFAULT 0,
    shift_allowance INTEGER NOT NULL DEFAULT 0,
    overtime_hours REAL NOT NULL DEFAULT 0.0,
    overtime_pay INTEGER NOT NULL DEFAULT 0,
    crm_commission INTEGER NOT NULL DEFAULT 0,
    crm_deals_count INTEGER NOT NULL DEFAULT 0,
    other_bonus INTEGER NOT NULL DEFAULT 0,
    tax_pph21 INTEGER NOT NULL DEFAULT 0,
    bpjs_deduction INTEGER NOT NULL DEFAULT 0,
    absent_deduction INTEGER NOT NULL DEFAULT 0,
    gross_salary INTEGER NOT NULL DEFAULT 0,
    net_salary INTEGER NOT NULL DEFAULT 0,
    ptkp_status TEXT NOT NULL DEFAULT 'TK/0',
    ter_category TEXT NOT NULL DEFAULT 'A',
    ter_rate_pct REAL NOT NULL DEFAULT 0.0,
    taxable_gross INTEGER NOT NULL DEFAULT 0,
    bpjs_kes_emp INTEGER NOT NULL DEFAULT 0,
    bpjs_jht_emp INTEGER NOT NULL DEFAULT 0,
    bpjs_jp_emp INTEGER NOT NULL DEFAULT 0,
    bpjs_kes_comp INTEGER NOT NULL DEFAULT 0,
    bpjs_jht_comp INTEGER NOT NULL DEFAULT 0,
    bpjs_jp_comp INTEGER NOT NULL DEFAULT 0,
    bpjs_jkk_comp INTEGER NOT NULL DEFAULT 0,
    bpjs_jkm_comp INTEGER NOT NULL DEFAULT 0,
    bpjs_company_total INTEGER NOT NULL DEFAULT 0,
    prorate_factor REAL NOT NULL DEFAULT 1.0,
    payment_status TEXT NOT NULL DEFAULT 'UNPAID',
    payment_note TEXT DEFAULT '',
    note TEXT DEFAULT '',
    UNIQUE(payroll_run_id, employee_id)
);

CREATE TABLE IF NOT EXISTS bonus_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_code TEXT NOT NULL UNIQUE,
    period TEXT NOT NULL UNIQUE,
    total_employees INTEGER NOT NULL DEFAULT 0,
    total_kpi_bonus INTEGER NOT NULL DEFAULT 0,
    total_target_bonus INTEGER NOT NULL DEFAULT 0,
    total_attendance_bonus INTEGER NOT NULL DEFAULT 0,
    total_bonus INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'DRAFT',
    finance_check_status TEXT NOT NULL DEFAULT 'BELUM_CEK',
    finance_remaining_total INTEGER NOT NULL DEFAULT 0,
    finance_check_detail_json TEXT NOT NULL DEFAULT '{}',
    finance_note TEXT DEFAULT '',
    verified_at TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bonus_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bonus_run_id INTEGER NOT NULL REFERENCES bonus_runs(id) ON DELETE CASCADE,
    employee_id INTEGER NOT NULL REFERENCES employees(id),
    kpi_score INTEGER NOT NULL DEFAULT 0,
    kpi_grade TEXT NOT NULL DEFAULT '-',
    kpi_rate_pct REAL NOT NULL DEFAULT 0.0,
    kpi_followup_note TEXT DEFAULT '',
    kpi_bonus INTEGER NOT NULL DEFAULT 0,
    crm_deals_count INTEGER NOT NULL DEFAULT 0,
    crm_commission_ref INTEGER NOT NULL DEFAULT 0,
    scm_overtime_hours REAL NOT NULL DEFAULT 0.0,
    target_bonus INTEGER NOT NULL DEFAULT 0,
    alpha_days INTEGER NOT NULL DEFAULT 0,
    present_days INTEGER NOT NULL DEFAULT 0,
    leave_days INTEGER NOT NULL DEFAULT 0,
    attendance_bonus INTEGER NOT NULL DEFAULT 0,
    total_bonus INTEGER NOT NULL DEFAULT 0,
    note TEXT DEFAULT '',
    UNIQUE(bonus_run_id, employee_id)
);

CREATE TABLE IF NOT EXISTS integration_partners (
    partner_key TEXT PRIMARY KEY,
    partner_name TEXT NOT NULL,
    group_label TEXT NOT NULL,
    base_url TEXT NOT NULL,
    auth_type TEXT NOT NULL DEFAULT 'OAUTH_BEARER',
    token_endpoint TEXT DEFAULT '/oauth/token',
    client_id TEXT DEFAULT '',
    client_secret TEXT DEFAULT '',
    api_key_header TEXT DEFAULT 'X-API-Key',
    api_key_value TEXT DEFAULT '',
    endpoints_json TEXT NOT NULL,
    field_mapping_json TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    last_health_status TEXT DEFAULT 'UNKNOWN',
    last_checked_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS api_clients (
    client_id TEXT PRIMARY KEY,
    client_secret TEXT NOT NULL,
    partner_name TEXT NOT NULL,
    allowed_scopes TEXT NOT NULL DEFAULT 'read,write',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS access_tokens (
    token_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL REFERENCES api_clients(client_id) ON DELETE CASCADE,
    expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'HR_MANAGER',
    employee_code TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS integration_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    direction TEXT NOT NULL,
    partner_key TEXT NOT NULL,
    method TEXT NOT NULL,
    url_or_path TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    request_summary TEXT DEFAULT '',
    response_summary TEXT DEFAULT '',
    success INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS warning_letters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    letter_number TEXT NOT NULL UNIQUE,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    sp_level TEXT NOT NULL DEFAULT 'SP1',
    issued_date TEXT NOT NULL,
    valid_until TEXT DEFAULT '',
    reason TEXT NOT NULL,
    description TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'AKTIF',
    issued_by TEXT DEFAULT '',
    acknowledged_at TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS idempotency_records (
    idempotency_key TEXT PRIMARY KEY,
    endpoint TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    """Membuka koneksi SQLite dengan row_factory dict-like dan foreign keys aktif."""
    target = Path(db_path) if db_path else HRM_DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def db_session(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """Context manager koneksi SQLite dengan commit otomatis saat sukses."""
    conn = get_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_schema(db_path: Path | None = None) -> None:
    """Membuat seluruh tabel skema HRM jika belum tersedia."""
    with db_session(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(manpower_requests)").fetchall()}
        if "period" not in cols:
            conn.execute("ALTER TABLE manpower_requests ADD COLUMN period TEXT NOT NULL DEFAULT '2026-11'")
        emp_cols = {r["name"] for r in conn.execute("PRAGMA table_info(employees)").fetchall()}
        if "k3_expiry_date" not in emp_cols:
            conn.execute("ALTER TABLE employees ADD COLUMN k3_expiry_date TEXT")
        if "labor_category" not in emp_cols:
            conn.execute("ALTER TABLE employees ADD COLUMN labor_category TEXT NOT NULL DEFAULT 'INDIRECT_LABOR'")
            conn.execute(
                "UPDATE employees SET labor_category = 'COMMERCIAL_SALES' WHERE integration_role = 'CRM_SALES'"
            )
            conn.execute(
                """
                UPDATE employees
                SET labor_category = 'DIRECT_LABOR'
                WHERE (LOWER(position_title) LIKE '%operator%' OR LOWER(position_title) LIKE '%buruh%' OR LOWER(position_title) LIKE '%helper%')
                  AND LOWER(position_title) NOT LIKE '%supervisor%'
                  AND LOWER(position_title) NOT LIKE '%manager%'
                  AND LOWER(position_title) NOT LIKE '%kepala%'
                  AND LOWER(position_title) NOT LIKE '%lead%'
                """
            )
        att_cols = {r["name"] for r in conn.execute("PRAGMA table_info(attendance_logs)").fetchall()}
        if "shift_code" not in att_cols:
            conn.execute("ALTER TABLE attendance_logs ADD COLUMN shift_code TEXT NOT NULL DEFAULT 'SHIFT_1'")
        pay_cols = {r["name"] for r in conn.execute("PRAGMA table_info(payroll_items)").fetchall()}
        if "shift_allowance" not in pay_cols:
            conn.execute("ALTER TABLE payroll_items ADD COLUMN shift_allowance INTEGER NOT NULL DEFAULT 0")
        # Kolom tambahan revisi logika (prorata, status bayar per karyawan, tindak lanjut KPI, onboarding).
        for table, col, ddl in (
            ("employees", "resign_date", "TEXT DEFAULT ''"),
            ("employees", "ptkp_status", "TEXT NOT NULL DEFAULT 'TK/0'"),
            ("employees", "npwp", "TEXT DEFAULT ''"),
            ("employees", "bpjs_number", "TEXT DEFAULT ''"),
            ("attendance_logs", "leave_request_id", "INTEGER DEFAULT NULL"),
            ("applicants", "offered_salary", "INTEGER NOT NULL DEFAULT 0"),
            ("applicants", "start_date", "TEXT DEFAULT ''"),
            ("applicants", "ptkp_status", "TEXT NOT NULL DEFAULT 'TK/0'"),
            ("applicants", "bank_name", "TEXT DEFAULT ''"),
            ("applicants", "bank_account", "TEXT DEFAULT ''"),
            ("applicants", "npwp", "TEXT DEFAULT ''"),
            ("applicants", "bpjs_number", "TEXT DEFAULT ''"),
            ("payroll_items", "ptkp_status", "TEXT NOT NULL DEFAULT 'TK/0'"),
            ("payroll_items", "ter_category", "TEXT NOT NULL DEFAULT 'A'"),
            ("payroll_items", "ter_rate_pct", "REAL NOT NULL DEFAULT 0.0"),
            ("payroll_items", "taxable_gross", "INTEGER NOT NULL DEFAULT 0"),
            ("payroll_items", "bpjs_kes_emp", "INTEGER NOT NULL DEFAULT 0"),
            ("payroll_items", "bpjs_jht_emp", "INTEGER NOT NULL DEFAULT 0"),
            ("payroll_items", "bpjs_jp_emp", "INTEGER NOT NULL DEFAULT 0"),
            ("payroll_items", "bpjs_kes_comp", "INTEGER NOT NULL DEFAULT 0"),
            ("payroll_items", "bpjs_jht_comp", "INTEGER NOT NULL DEFAULT 0"),
            ("payroll_items", "bpjs_jp_comp", "INTEGER NOT NULL DEFAULT 0"),
            ("payroll_items", "bpjs_jkk_comp", "INTEGER NOT NULL DEFAULT 0"),
            ("payroll_items", "bpjs_jkm_comp", "INTEGER NOT NULL DEFAULT 0"),
            ("payroll_items", "bpjs_company_total", "INTEGER NOT NULL DEFAULT 0"),
            ("payroll_items", "prorate_factor", "REAL NOT NULL DEFAULT 1.0"),
            ("payroll_items", "payment_status", "TEXT NOT NULL DEFAULT 'UNPAID'"),
            ("payroll_items", "payment_note", "TEXT DEFAULT ''"),
            ("bonus_items", "kpi_followup_note", "TEXT DEFAULT ''"),
            ("bonus_items", "leave_days", "INTEGER NOT NULL DEFAULT 0"),
            ("users", "role", "TEXT NOT NULL DEFAULT 'HR_MANAGER'"),
            ("users", "employee_code", "TEXT DEFAULT ''"),
        ):
            existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if col not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
        conn.execute("UPDATE users SET role = 'HR_MANAGER' WHERE COALESCE(role, '') = ''")
        # Batch lama yang sudah PAID: tandai seluruh barisnya PAID agar slip gaji tetap terbit.
        conn.execute(
            """
            UPDATE payroll_items SET payment_status = 'PAID'
            WHERE payment_status = 'UNPAID'
              AND payroll_run_id IN (SELECT id FROM payroll_runs WHERE status = 'PAID')
            """
        )
        # Data lama menyimpan secret plaintext. Hash sekali di tempat agar verifikasi baru berlaku.
        from hrm_app.auth import hash_secret  # impor lokal: auth mengimpor database

        legacy = conn.execute(
            "SELECT client_id, client_secret FROM api_clients WHERE client_secret NOT LIKE 'scrypt$%'"
        ).fetchall()
        for row in legacy:
            conn.execute(
                "UPDATE api_clients SET client_secret = ? WHERE client_id = ?",
                (hash_secret(row["client_secret"]), row["client_id"]),
            )
