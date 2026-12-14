"""Router halaman Web UI untuk Sistem HRM Kelompok 12."""
import re
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from hrm_app.auth import (ROLE_LABELS, SESSION_COOKIE, SESSION_TTL_SECONDS,
                          authenticate_user, close_session, create_session,
                          demo_user_for_role, is_local_request, session_for)
from hrm_app.config import DEFAULT_PERIOD
from hrm_app.database import db_session
from hrm_app.services.report_service import build_employee_report

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

web_router = APIRouter(include_in_schema=False)


def _base_context(request: Request, active_page: str, page_title: str) -> dict:
    with db_session() as conn:
        prof = conn.execute("SELECT * FROM company_profile WHERE id = 1").fetchone()
    return {
        "request": request,
        "active_page": active_page,
        "page_title": page_title,
        "company": dict(prof) if prof else {
            "theme_key": "manufaktur",
            "company_name": "PT Panata Jaya Mandiri",
            "industry_label": "Manufaktur Komponen Otomotif & OEM",
        },
        "default_period": DEFAULT_PERIOD,
        "current_user": session_for(request),
    }


def _safe_next(target: str | None) -> str:
    """Hanya izinkan path internal, supaya ?next= tidak dipakai untuk open redirect."""
    parsed = urlparse(target or "/")
    if parsed.scheme or parsed.netloc:  # URL absolut ke domain lain: abaikan
        return "/"
    path = parsed.path or "/"
    return path if path.startswith("/") and not path.startswith("//") else "/"


def _forbidden_page(request: Request, user: dict, allowed_roles: tuple[str, ...]) -> HTMLResponse:
    ctx = _base_context(request, "forbidden", "Akses Ditolak (403)")
    ctx["current_user"] = user
    ctx["required_role_labels"] = [ROLE_LABELS.get(r, r) for r in allowed_roles]
    return templates.TemplateResponse(request, "403.html", ctx, status_code=403)


def _check_page_role(request: Request, *allowed_roles: str):
    user = session_for(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if user.get("role") not in allowed_roles:
        return _forbidden_page(request, user, allowed_roles)
    return None


@web_router.get("/login", response_class=HTMLResponse)
def page_login(request: Request, next: str = "/"):
    user = session_for(request)
    if user:
        target = "/portal" if user.get("role") == "EMPLOYEE" and _safe_next(next) in ("/", "") else _safe_next(next)
        return RedirectResponse(url=target, status_code=303)
    return _login_page(request, next)


def _login_page(request: Request, next: str, error: str | None = None, status_code: int = 200) -> HTMLResponse:
    local = is_local_request(request)
    demo_employees = []
    if local:
        with db_session() as conn:
            demo_employees = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT employee_code, full_name, position_title
                    FROM employees
                    WHERE status != 'NONAKTIF'
                    ORDER BY employee_code
                    """
                ).fetchall()
            ]
    return templates.TemplateResponse(
        request, "login.html",
        {
            "request": request,
            "error": error,
            "next": _safe_next(next),
            "quick_login": local,
            "demo_employees": demo_employees,
        },
        status_code=status_code,
    )


def _start_session(user: dict, next: str) -> RedirectResponse:
    target = _safe_next(next)
    if user.get("role") == "EMPLOYEE" and target in ("/", ""):
        target = "/portal"
    response = RedirectResponse(url=target, status_code=303)
    response.set_cookie(SESSION_COOKIE, create_session(user), httponly=True,
                        samesite="lax", max_age=SESSION_TTL_SECONDS)
    return response


@web_router.post("/login", response_class=HTMLResponse)
def submit_login(request: Request, username: str = Form(""), password: str = Form(""), next: str = Form("/")):
    user = authenticate_user(username.strip(), password)
    if not user:
        return _login_page(request, next, "Username atau password salah.", 401)
    return _start_session(user, next)


@web_router.post("/login/cepat", response_class=HTMLResponse)
def submit_quick_login(request: Request, role: str = Form(""), employee_code: str = Form("")):
    """Masuk sekali klik untuk demo. Hanya di komputer server; lewat ngrok tetap wajib sandi."""
    if not is_local_request(request):
        return _login_page(request, "/", "Masuk cepat hanya bisa di komputer yang menjalankan HRM.", 403)
    user = demo_user_for_role(role, employee_code)
    if not user:
        return _login_page(request, "/", "Akun untuk peran itu belum ada.", 400)
    close_session(request)
    return _start_session(user, "/portal" if user.get("role") == "EMPLOYEE" else "/")


@web_router.post("/logout")
@web_router.get("/logout")
def logout(request: Request):
    close_session(request)
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    return response


@web_router.get("/", response_class=HTMLResponse)
def page_dashboard(request: Request):
    user = session_for(request)
    if user and user.get("role") == "EMPLOYEE":
        return RedirectResponse(url="/portal", status_code=303)
    denied = _check_page_role(request, "HR_MANAGER", "HR_ADMIN")
    if denied:
        return denied
    return templates.TemplateResponse(request, "dashboard.html", _base_context(request, "dashboard", "Dashboard Eksekutif HRM"))


@web_router.get("/portal", response_class=HTMLResponse)
def page_employee_portal(request: Request):
    denied = _check_page_role(request, "EMPLOYEE")
    if denied:
        return denied
    return templates.TemplateResponse(request, "portal.html", _base_context(request, "portal", "Portal Mandiri Karyawan"))


@web_router.get("/employees", response_class=HTMLResponse)
def page_employees(request: Request):
    denied = _check_page_role(request, "HR_MANAGER", "HR_ADMIN")
    if denied:
        return denied
    return templates.TemplateResponse(request, "employees.html", _base_context(request, "employees", "Karyawan & Organisasi"))


@web_router.get("/employees/{employee_id}/report", response_class=HTMLResponse)
def page_employee_report(request: Request, employee_id: int, period: str = DEFAULT_PERIOD):
    """Laporan kinerja bulanan satu karyawan, siap dicetak atau disimpan sebagai PDF."""
    denied = _check_page_role(request, "HR_MANAGER", "HR_ADMIN")
    if denied:
        return denied
    if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", period):
        raise HTTPException(status_code=400, detail="Periode harus berformat YYYY-MM.")
    report = build_employee_report(employee_id, period)
    if not report:
        raise HTTPException(status_code=404, detail="Karyawan tidak ditemukan.")
    context = _base_context(request, "employees", "Laporan Kinerja Bulanan")
    return templates.TemplateResponse(request, "employee_report.html", {**context, "r": report})


@web_router.get("/attendance", response_class=HTMLResponse)
def page_attendance(request: Request):
    denied = _check_page_role(request, "HR_MANAGER", "HR_ADMIN")
    if denied:
        return denied
    return templates.TemplateResponse(request, "attendance.html", _base_context(request, "attendance", "Absensi, Lembur & Cuti"))


@web_router.get("/recruitment", response_class=HTMLResponse)
def page_recruitment(request: Request):
    denied = _check_page_role(request, "HR_MANAGER", "HR_ADMIN")
    if denied:
        return denied
    return templates.TemplateResponse(request, "recruitment.html", _base_context(request, "recruitment", "Rekrutmen & Manpower"))


@web_router.get("/bonus", response_class=HTMLResponse)
def page_bonus(request: Request):
    denied = _check_page_role(request, "HR_MANAGER")
    if denied:
        return denied
    return templates.TemplateResponse(
        request, "bonus.html", _base_context(request, "bonus", "Sistem Bonus & Insentif (Manufaktur)")
    )


@web_router.get("/payroll", response_class=HTMLResponse)
def page_payroll(request: Request):
    denied = _check_page_role(request, "HR_MANAGER")
    if denied:
        return denied
    return templates.TemplateResponse(request, "payroll.html", _base_context(request, "payroll", "Penggajian (Payroll) Terintegrasi"))


@web_router.get("/integration", response_class=HTMLResponse)
def page_integration(request: Request):
    denied = _check_page_role(request, "HR_MANAGER")
    if denied:
        return denied
    return templates.TemplateResponse(request, "integration.html", _base_context(request, "integration", "Integration Hub & Audit Log"))
