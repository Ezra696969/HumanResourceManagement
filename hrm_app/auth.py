"""Mekanisme autentikasi token Bearer (gaya OAuth2 client_credentials) dan pencatatan log inbound."""
import hashlib
import hmac
import os
import secrets
import time
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse, RedirectResponse

from hrm_app.config import TOKEN_TTL_SECONDS
from hrm_app.database import db_session

# Sesi UI operator disimpan di memori: cukup untuk satu proses demo, dan
# hilang saat server restart (pengguna tinggal login ulang). Sesi browser ini
# terpisah dari token mitra yang kini persisten di tabel access_tokens.
ACTIVE_SESSIONS: dict[str, dict[str, Any]] = {}
SESSION_COOKIE = "hrm_session"
SESSION_TTL_SECONDS = 8 * 60 * 60

# Path yang memang harus terbuka: mitra memakai Bearer, bukan sesi browser.
PUBLIC_PREFIXES = ("/api/v1/external/", "/oauth/token", "/login", "/logout",
                   "/static/", "/docs", "/redoc", "/openapi.json")


def record_integration_log(
    direction: str,
    partner_key: str,
    method: str,
    url_or_path: str,
    status_code: int,
    latency_ms: int = 0,
    request_summary: str = "",
    response_summary: str = "",
    success: bool = True,
) -> None:
    """Menyimpan jejak audit pertukaran data inbound/outbound ke tabel integration_logs."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO integration_logs (
                timestamp, direction, partner_key, method, url_or_path,
                status_code, latency_ms, request_summary, response_summary, success
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now,
                direction,
                partner_key,
                method,
                url_or_path,
                status_code,
                latency_ms,
                request_summary[:500],
                response_summary[:500],
                1 if success else 0,
            ),
        )


def hash_secret(secret: str) -> str:
    """Hash kredensial masuk yang hanya perlu diverifikasi. Format: scrypt$<salt_hex>$<hash_hex>."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(secret.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_secret(secret: str, stored: str) -> bool:
    """Terima hash scrypt; nilai lama non-hash (data seed sebelum migrasi) dibandingkan apa adanya."""
    if not stored.startswith("scrypt$"):
        return hmac.compare_digest(stored.encode("utf-8"), secret.encode("utf-8"))
    _, salt_hex, digest_hex = stored.split("$", 2)
    digest = hashlib.scrypt(secret.encode("utf-8"), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1)
    return hmac.compare_digest(digest.hex(), digest_hex)


def issue_access_token(client_id: str, client_secret: str, grant_type: str | None = None) -> dict[str, Any]:
    """Memvalidasi client_id & client_secret pada tabel api_clients dan menerbitkan Bearer token.
    Kolom client_secret menyimpan hash scrypt; plaintext hanya dikirim sekali saat client dibuat."""
    if grant_type != "client_credentials":

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="grant_type harus 'client_credentials'",
        )
    with db_session() as conn:
        row = conn.execute(
            "SELECT client_id, client_secret, partner_name, allowed_scopes, is_active "
            "FROM api_clients WHERE client_id = ?",
            (client_id,),
        ).fetchone()

    if not row or not row["is_active"]:
        record_integration_log(
            "INBOUND", client_id or "anonim", "POST", "/oauth/token",
            401, 0, f"client_id={client_id}", "Kredensial tidak terdaftar atau nonaktif", False,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Kredensial client tidak valid atau nonaktif",
        )

    if not verify_secret(client_secret, row["client_secret"]):
        record_integration_log(
            "INBOUND", client_id, "POST", "/oauth/token",
            401, 0, f"client_id={client_id}", "client_secret salah", False,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="client_secret salah",
        )

    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    expires_at = time.time() + TOKEN_TTL_SECONDS
    with db_session() as conn:
        conn.execute(
            "INSERT INTO access_tokens (token_hash, client_id, expires_at) VALUES (?, ?, ?)",
            (token_hash, row["client_id"], expires_at),
        )
    record_integration_log(
        "INBOUND", row["client_id"], "POST", "/oauth/token",
        200, 1, f"client_id={client_id}", "Token Bearer berhasil diterbitkan", True,
    )
    return {
        "access_token": token,
        "token_type": "Bearer",
        "expires_in": TOKEN_TTL_SECONDS,
        "scope": row["allowed_scopes"],
        "client_id": row["client_id"],
    }


def verify_bearer_token(request: Request) -> dict[str, Any]:
    """Dependency FastAPI untuk memproteksi endpoint eksternal antar-kelompok."""
    auth_header = request.headers.get("Authorization", "")
    path = str(request.url.path)
    method = request.method

    if not auth_header.startswith("Bearer "):
        record_integration_log(
            "INBOUND", "anonim", method, path, 401, 0,
            "Header Authorization kosong", "Token Bearer tidak ditemukan", False,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token tidak ada. Kirim header Authorization: Bearer <token>",
        )

    raw_token = auth_header[len("Bearer "):].strip()
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT t.client_id, t.expires_at, c.partner_name, c.allowed_scopes, c.is_active
            FROM access_tokens t JOIN api_clients c ON c.client_id = t.client_id
            WHERE t.token_hash = ?
            """,
            (token_hash,),
        ).fetchone()
        if row and (row["expires_at"] < time.time() or not row["is_active"]):
            conn.execute("DELETE FROM access_tokens WHERE token_hash = ?", (token_hash,))
            row = None
    if not row:
        record_integration_log(
            "INBOUND", "unknown_token", method, path, 401, 0,
            "Bearer token ditolak", "Token tidak valid atau kedaluwarsa", False,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token tidak valid atau kedaluwarsa",
        )

    return {
        "client_id": row["client_id"],
        "partner_name": row["partner_name"],
        "scopes": row["allowed_scopes"],
        "exp": row["expires_at"],
    }


def get_current_partner(token_info: dict[str, Any] = Depends(verify_bearer_token)) -> dict[str, Any]:
    """Mengembalikan identitas partner terautentikasi."""
    return token_info

def require_scope(required: str):
    """Factory dependency: token Bearer wajib memiliki scope tertentu (read/write)."""
    def _check(request: Request, token_info: dict[str, Any] = Depends(verify_bearer_token)) -> dict[str, Any]:
        granted = {s.strip() for s in str(token_info.get("scopes") or "").split(",") if s.strip()}
        if required not in granted:
            record_integration_log(
                "INBOUND", token_info.get("client_id", "unknown"), request.method, str(request.url.path), 403, 0,
                f"wajib scope {required}", f"Scope token: {sorted(granted)}", False,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Token tidak memiliki scope '{required}' yang diwajibkan endpoint ini.",
            )
        return token_info
    return _check



# ---------------------------------------------------------------------------
# Login UI & RBAC 3 Peran (HR_MANAGER, HR_ADMIN, EMPLOYEE)
# ---------------------------------------------------------------------------
VALID_ROLES = ("HR_MANAGER", "HR_ADMIN", "EMPLOYEE")
ROLE_LABELS = {
    "HR_MANAGER": "HR Manager",
    "HR_ADMIN": "HR Admin",
    "EMPLOYEE": "Karyawan",
}


def authenticate_user(username: str, password: str) -> dict[str, Any] | None:
    """Cocokkan kredensial pengguna dengan tabel users, atau login mandiri menggunakan kode karyawan."""
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT username, password_hash, display_name,
                   COALESCE(NULLIF(role, ''), 'HR_MANAGER') AS role,
                   COALESCE(employee_code, '') AS employee_code
            FROM users WHERE username = ?
            """,
            (username,),
        ).fetchone()
        if row:
            if not verify_secret(password, row["password_hash"]):
                return None
            return _session_user(row)

        emp = conn.execute(
            """
            SELECT employee_code, full_name
            FROM employees
            WHERE UPPER(employee_code) = UPPER(?) AND status != 'NONAKTIF'
            """,
            (username,),
        ).fetchone()
    emp_pw = os.environ.get("HRM_EMPLOYEE_PASSWORD", "karyawan123")
    if not emp or not hmac.compare_digest(password.encode("utf-8"), emp_pw.encode("utf-8")):
        return None
    return {
        "username": emp["employee_code"],
        "display_name": emp["full_name"] or emp["employee_code"],
        "role": "EMPLOYEE",
        "role_label": ROLE_LABELS["EMPLOYEE"],
        "employee_code": emp["employee_code"],
    }


def _session_user(row: Any) -> dict[str, Any] | None:
    role = row["role"] if row["role"] else "HR_MANAGER"
    if role not in VALID_ROLES:
        return None
    return {
        "username": row["username"],
        "display_name": row["display_name"] or row["username"],
        "role": role,
        "role_label": ROLE_LABELS.get(role, role),
        "employee_code": row["employee_code"],
    }


def is_local_request(request: Request) -> bool:
    """True hanya bila browser berjalan di komputer yang sama dengan server HRM.

    Permintaan lewat ngrok, Railway, atau proxy lain selalu membawa header penerus atau nama host
    luar, jadi tidak dianggap lokal walaupun masuk dari 127.0.0.1.
    """
    local_hosts = ("localhost", "127.0.0.1", "::1")
    client_host = request.client.host if request.client else ""
    if client_host not in ("127.0.0.1", "::1") or request.url.hostname not in local_hosts:
        return False
    if any(h in request.headers for h in ("x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "forwarded")):
        return False
    origin = request.headers.get("origin")
    return origin is None or urlparse(origin).hostname in local_hosts


def demo_user_for_role(role: str, employee_code: str = "") -> dict[str, Any] | None:
    """Akun demo untuk peran tersebut (atau karyawan tertentu), untuk tombol masuk cepat di komputer server."""
    if role not in VALID_ROLES:
        return None
    with db_session() as conn:
        if role == "EMPLOYEE" and employee_code.strip():
            emp = conn.execute(
                """
                SELECT employee_code, full_name
                FROM employees
                WHERE UPPER(employee_code) = UPPER(?) AND status != 'NONAKTIF'
                """,
                (employee_code.strip(),),
            ).fetchone()
            if emp:
                return {
                    "username": emp["employee_code"],
                    "display_name": emp["full_name"] or emp["employee_code"],
                    "role": "EMPLOYEE",
                    "role_label": ROLE_LABELS["EMPLOYEE"],
                    "employee_code": emp["employee_code"],
                }
        row = conn.execute(
            """
            SELECT username, display_name, role, COALESCE(employee_code, '') AS employee_code
            FROM users WHERE role = ? ORDER BY rowid LIMIT 1
            """,
            (role,),
        ).fetchone()
    return _session_user(row) if row else None


def require_roles(*allowed_roles: str):
    """Dependency FastAPI: memastikan pengguna UI/API internal memiliki peran RBAC yang diizinkan."""
    allowed = tuple(allowed_roles)

    def _check(request: Request) -> dict[str, Any]:
        user = session_for(request)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Login diperlukan",
            )
        if user.get("role") not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Akses ditolak: peran '{user.get('role_label') or user.get('role')}' "
                    f"tidak diizinkan untuk aksi ini (wajib: {', '.join(allowed)})."
                ),
            )
        return user

    return _check


def create_session(user: dict[str, Any]) -> str:
    token = secrets.token_urlsafe(32)
    ACTIVE_SESSIONS[token] = {**user, "exp": time.time() + SESSION_TTL_SECONDS}
    return token


def session_for(request: Request) -> dict[str, Any] | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    info = ACTIVE_SESSIONS.get(token)
    if not info:
        return None
    if info["exp"] < time.time():
        ACTIVE_SESSIONS.pop(token, None)
        return None
    return info


def close_session(request: Request) -> None:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        ACTIVE_SESSIONS.pop(token, None)


def require_login(request: Request):
    """Middleware: halaman web tanpa sesi diarahkan ke /login, API menjawab 401."""
    path = request.url.path
    if path == "/health" or path.startswith(PUBLIC_PREFIXES):
        return None
    if session_for(request):
        return None
    if path.startswith("/api/"):
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"error": {"code": "UNAUTHORIZED", "message": "Login diperlukan",
                               "request_id": getattr(request.state, "request_id", "")}},
        )
    target = path if path not in ("/", "") else "/"
    return RedirectResponse(url=f"/login?next={target}", status_code=status.HTTP_303_SEE_OTHER)
