"""Login dashboard: HTTP Basic Auth dari DASHBOARD_USER dan DASHBOARD_PASSWORD (.env).

- Berlaku untuk semua halaman dashboard dan /ekspor.csv. /ingest memakai API key,
  /health tetap terbuka.
- Bila salah satu variabel kosong, dashboard menjawab 503 (tidak pernah terbuka
  tanpa login).
- Username dan password dibandingkan lewat hash SHA-256 dengan
  `secrets.compare_digest`, keduanya selalu dihitung, supaya aman dari timing attack
  (termasuk panjang nilai).
- Basic Auth dikirim browser secara otomatis, jadi POST dari situs lain bisa ikut
  membawa login (CSRF). POST dashboard menolak Origin/Referer dari host lain.
"""

from __future__ import annotations

import hashlib
import secrets
from typing import Annotated
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPBasic, HTTPBasicCredentials

REALM = 'Basic realm="CV Screening", charset="UTF-8"'
_basic = HTTPBasic(auto_error=False)


def _same(given: str, expected: str) -> bool:
    """Perbandingan waktu-konstan; panjang nilai juga tidak bocor."""
    a = hashlib.sha256(given.encode("utf-8")).digest()
    b = hashlib.sha256(expected.encode("utf-8")).digest()
    return secrets.compare_digest(a, b)


def require_dashboard_login(
    request: Request, credentials: Annotated[HTTPBasicCredentials | None, Depends(_basic)]
) -> str:
    """Kembalikan username yang login; 503 bila belum dikonfigurasi, 401 bila salah."""
    state = request.app.state.deps
    user, password = state.dashboard_user, state.dashboard_password
    if not user or not password:
        raise HTTPException(503, "login belum dikonfigurasi")
    if credentials is None:
        raise HTTPException(401, "perlu login", headers={"WWW-Authenticate": REALM})
    user_ok = _same(credentials.username, user)
    password_ok = _same(credentials.password, password)
    if not (user_ok & password_ok):  # & (bukan and): keduanya selalu dihitung
        raise HTTPException(401, "username atau password salah",
                            headers={"WWW-Authenticate": REALM})  # fmt: skip
    return credentials.username


def require_same_origin(request: Request) -> None:
    """Tolak POST dashboard yang Origin/Referer-nya dari host lain (CSRF)."""
    host = request.headers.get("host", "")
    for header in ("origin", "referer"):
        value = request.headers.get(header)
        if value and value != "null" and urlparse(value).netloc != host:
            raise HTTPException(403, "permintaan dari situs lain ditolak")
        if value == "null":
            raise HTTPException(403, "permintaan dari situs lain ditolak")
