"""Halaman /login dan /logout (app/auth.py berisi aturan sesi, CSRF, dan pembatasan)."""

from __future__ import annotations

import math
import secrets
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from app.auth import (
    GENERIC_ERROR,
    LOGIN_CSRF_COOKIE,
    REVIEWER_COOKIE,
    SESSION_COOKIE,
    SESSION_SECONDS,
    check_credentials,
    require_configured,
    require_csrf,
    require_same_origin,
    safe_next,
    sign_session,
    throttle_key,
)

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
COOKIE_FLAGS = {"httponly": True, "samesite": "strict", "path": "/"}


def _login_page(request: Request, next_path: str, error: str = "", username: str = "",
                status_code: int = 200) -> Response:  # fmt: skip
    """Form login dengan token CSRF baru (cookie + field tersembunyi)."""
    token = secrets.token_urlsafe(32)
    response = templates.TemplateResponse(request, "login.html", {
        "next": next_path, "error": error, "username": username, "csrf_token": token,
    }, status_code=status_code)  # fmt: skip
    response.set_cookie(LOGIN_CSRF_COOKIE, token, max_age=SESSION_SECONDS, **COOKIE_FLAGS)
    return response


@router.get("/login", response_class=HTMLResponse, dependencies=[Depends(require_configured)])
def login_form(request: Request, next: str = "/") -> Response:  # noqa: A002 - nama parameter URL
    """Form login. `next` hanya diterima sebagai path relatif."""
    return _login_page(request, safe_next(next))


@router.post("/login", dependencies=[Depends(require_configured), Depends(require_same_origin)])
async def login_submit(request: Request) -> Response:
    """Periksa CSRF, penguncian, lalu username/password; sukses -> sesi baru + redirect."""
    form = {k: str(v) for k, v in (await request.form()).items()}
    next_path, username = safe_next(form.get("next")), form.get("username", "")
    cookie_token, form_token = (
        request.cookies.get(LOGIN_CSRF_COOKIE, ""),
        form.get("csrf_token", ""),
    )
    if not cookie_token or not secrets.compare_digest(cookie_token, form_token):
        return _login_page(request, next_path, "Sesi form kedaluwarsa. Silakan coba lagi.",
                           username, status_code=403)  # fmt: skip
    state, throttle = request.app.state.deps, request.app.state.login_throttle
    key = throttle_key(request, username)
    remaining = throttle.locked_for(key)
    if remaining > 0:
        minutes = max(1, math.ceil(remaining / 60))
        message = (f"Terlalu banyak percobaan gagal. Login dikunci sementara; coba lagi "
                   f"dalam {minutes} menit.")  # fmt: skip
        return _login_page(request, next_path, message, username, status_code=429)
    if not check_credentials(username, form.get("password", ""), state.dashboard_user,
                             state.dashboard_password):  # fmt: skip
        throttle.fail(key)
        return _login_page(request, next_path, GENERIC_ERROR, username, status_code=401)
    throttle.reset(key)
    value, _ = sign_session(state.session_secret, username, state.clock())
    response = RedirectResponse(next_path, status_code=303)
    response.set_cookie(SESSION_COOKIE, value, max_age=SESSION_SECONDS, **COOKIE_FLAGS)
    response.delete_cookie(LOGIN_CSRF_COOKIE, path="/")
    response.delete_cookie(REVIEWER_COOKIE, path="/")  # nama peninjau hanya untuk sesi ini
    return response


@router.post("/logout", dependencies=[Depends(require_configured), Depends(require_csrf),
                                      Depends(require_same_origin)])  # fmt: skip
def logout() -> Response:
    """Hapus sesi; kembali ke halaman login."""
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(REVIEWER_COOKIE, path="/")
    return response
