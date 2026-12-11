"""Login lewat form untuk test dashboard (pengganti Basic Auth)."""

from __future__ import annotations

import re

from fastapi.testclient import TestClient

SESSION_SECRET = "rahasia-sesi-uji-rekaan-0123456789"
_TOKEN = re.compile(r'name="csrf_token" value="([^"]+)"')


def form_token(html: str) -> str:
    """Token CSRF pertama di halaman."""
    match = _TOKEN.search(html)
    assert match, "token CSRF tidak ada di halaman"
    return match.group(1)


def login(client: TestClient, user: str, password: str) -> str:
    """Login lewat /login. Setelah itu setiap client.post dengan `data` dict otomatis
    membawa token CSRF sesi (kecuali `data` sudah berisi csrf_token). Kembalikan token."""
    token = form_token(client.get("/login").text)
    response = client.post("/login", data={"username": user, "password": password,
                                           "csrf_token": token, "next": "/"},
                           follow_redirects=False)  # fmt: skip
    assert response.status_code == 303, response.text
    csrf = form_token(client.get("/").text)  # dari form logout di navbar
    original = client.post

    def post(url, *args, data=None, **kwargs):
        if isinstance(data, dict) and "csrf_token" not in data:
            data = {**data, "csrf_token": csrf}
        return original(url, *args, data=data, **kwargs)

    client.post = post  # type: ignore[method-assign]
    return csrf
