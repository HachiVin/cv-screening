"""Login dashboard dengan form dan sesi cookie bertanda tangan (sejak batch UI).

- Akun HR satu: DASHBOARD_USER dan DASHBOARD_PASSWORD (.env). Tanda tangan sesi memakai
  SESSION_SECRET (.env). Bila salah satu kosong, dashboard dan /login menjawab 503
  (tidak pernah terbuka tanpa login).
- Sesi: cookie `cvs_sesi` berisi username, waktu kedaluwarsa (8 jam), dan token CSRF,
  ditandatangani HMAC-SHA256. HttpOnly, SameSite=Strict. Kedaluwarsa dicek di server dari
  isi cookie, bukan hanya dari Max-Age browser.
- Username dan password dibandingkan lewat hash SHA-256 dengan `secrets.compare_digest`,
  keduanya selalu dihitung (aman dari timing attack, termasuk panjang nilai).
- Percobaan login dibatasi: 5 kali gagal dalam 15 menit per IP + username -> dikunci
  sampai percobaan gagal tertua lewat 15 menit. Selama dikunci, password benar pun
  ditolak. Pesan gagal tetap umum ("username atau password salah").
- CSRF: semua form POST membawa `csrf_token` yang dicocokkan dengan token di sesi; form
  login (sebelum ada sesi) memakai cookie CSRF terpisah (double submit). POST dashboard
  juga menolak Origin/Referer dari host lain.
- /ingest dan endpoint API lain memakai API key; /health terbuka.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlparse

from fastapi import HTTPException, Request, Response

SESSION_COOKIE = "cvs_sesi"
LOGIN_CSRF_COOKIE = "cvs_login_csrf"
REVIEWER_COOKIE = "cvs_peninjau"  # nama peninjau terakhir; dihapus saat login dan logout
SESSION_SECONDS = 8 * 3600
MAX_FAILURES = 5
LOCK_WINDOW = 15 * 60
GENERIC_ERROR = "Username atau password salah."
NOT_CONFIGURED = "login belum dikonfigurasi"


class LoginRequired(Exception):
    """Belum login atau sesi kedaluwarsa: arahkan ke /login?next=<path>."""

    def __init__(self, next_path: str) -> None:
        super().__init__(next_path)
        self.next_path = next_path


@dataclass(frozen=True)
class Session:
    """Isi sesi yang sudah diverifikasi."""

    user: str
    csrf: str
    expires: float


def _same(given: str, expected: str) -> bool:
    """Perbandingan waktu-konstan; panjang nilai juga tidak bocor."""
    a = hashlib.sha256(given.encode("utf-8")).digest()
    b = hashlib.sha256(expected.encode("utf-8")).digest()
    return secrets.compare_digest(a, b)


def check_credentials(username: str, password: str, user: str, expected_password: str) -> bool:
    """Username dan password cocok? Keduanya selalu dihitung."""
    user_ok = _same(username, user)
    password_ok = _same(password, expected_password)
    return bool(user_ok & password_ok)  # & (bukan and): keduanya selalu dihitung


def _mac(secret: str, body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def sign_session(secret: str, user: str, now: float) -> tuple[str, Session]:
    """Nilai cookie sesi baru (payload.tanda_tangan) dan isinya."""
    session = Session(user, secrets.token_urlsafe(32), now + SESSION_SECONDS)
    payload = json.dumps({"u": session.user, "c": session.csrf, "e": session.expires})
    body = base64.urlsafe_b64encode(payload.encode("utf-8")).rstrip(b"=")
    return f"{body.decode()}.{_mac(secret, body)}", session


def read_session(secret: str, value: str | None, now: float) -> Session | None:
    """Isi sesi bila tanda tangan sah dan belum kedaluwarsa; selain itu None."""
    if not value or value.count(".") != 1:
        return None
    body, mac = value.split(".")
    if not secrets.compare_digest(mac, _mac(secret, body.encode())):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        session = Session(str(data["u"]), str(data["c"]), float(data["e"]))
    except (ValueError, KeyError, TypeError):
        return None
    return session if now < session.expires else None


_UNSAFE_NEXT = re.compile(r"[\x00-\x1f\\]")


def safe_next(value: str | None) -> str:
    """Tujuan setelah login: hanya path relatif di situs ini (cegah open redirect)."""
    if not value or not value.startswith("/") or value.startswith("//"):
        return "/"
    if _UNSAFE_NEXT.search(value) or urlparse(value).netloc or urlparse(value).scheme:
        return "/"
    return value


class LoginThrottle:
    """Hitung percobaan gagal per (IP, username) dalam jendela 15 menit."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self._failures: dict[tuple[str, str], deque[float]] = {}
        self._lock = threading.Lock()

    def locked_for(self, key: tuple[str, str]) -> float:
        """Detik sisa penguncian (0 = tidak dikunci)."""
        with self._lock:
            times = self._prune(key)
            if len(times) < MAX_FAILURES:
                return 0.0
            return times[0] + LOCK_WINDOW - self.clock()

    def fail(self, key: tuple[str, str]) -> None:
        with self._lock:
            self._prune(key).append(self.clock())

    def reset(self, key: tuple[str, str]) -> None:
        with self._lock:
            self._failures.pop(key, None)

    def _prune(self, key: tuple[str, str]) -> deque[float]:
        times = self._failures.setdefault(key, deque())
        while times and self.clock() - times[0] >= LOCK_WINDOW:
            times.popleft()
        return times


def throttle_key(request: Request, username: str) -> tuple[str, str]:
    return (request.client.host if request.client else "-", username.strip().casefold())


def require_configured(request: Request) -> None:
    """503 bila akun HR atau SESSION_SECRET belum diisi."""
    state = request.app.state.deps
    if not (state.dashboard_user and state.dashboard_password and state.session_secret):
        raise HTTPException(503, NOT_CONFIGURED)


def current_session(request: Request) -> Session | None:
    state = request.app.state.deps
    return read_session(state.session_secret, request.cookies.get(SESSION_COOKIE), state.clock())


def require_dashboard_login(request: Request) -> str:
    """Username yang login. Tanpa sesi sah -> LoginRequired (dialihkan ke /login)."""
    require_configured(request)
    session = current_session(request)
    if session is None:
        query = f"?{request.url.query}" if request.url.query else ""
        raise LoginRequired(request.url.path + query)
    request.state.user, request.state.csrf = session.user, session.csrf
    return session.user


async def require_csrf(request: Request) -> None:
    """POST dashboard: token CSRF di form harus sama dengan token di sesi."""
    session = current_session(request)
    token = str((await request.form()).get("csrf_token") or "")
    if session is None or not token or not secrets.compare_digest(token, session.csrf):
        raise HTTPException(403, "token CSRF tidak valid; muat ulang halaman lalu coba lagi")


def require_same_origin(request: Request) -> None:
    """Tolak POST dashboard yang Origin/Referer-nya dari host lain (lapisan tambahan)."""
    host = request.headers.get("host", "")
    for header in ("origin", "referer"):
        value = request.headers.get(header)
        if value == "null" or (value and urlparse(value).netloc != host):
            raise HTTPException(403, "permintaan dari situs lain ditolak")


def remember_reviewer(response: Response, name: str) -> Response:
    """Simpan nama peninjau terakhir untuk mengisi form berikutnya di sesi ini."""
    if name.strip():
        response.set_cookie(REVIEWER_COOKIE, quote(name.strip()[:80]), max_age=SESSION_SECONDS,
                            httponly=True, samesite="strict", path="/")  # fmt: skip
    return response


def last_reviewer(request: Request) -> str:
    """Nama peninjau terakhir di sesi ini ("" bila belum ada)."""
    return unquote(request.cookies.get(REVIEWER_COOKIE, ""))[:80]
