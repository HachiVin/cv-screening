"""Login form, sesi cookie, penguncian, logout, kedaluwarsa, CSRF, dan open redirect."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.auth import LOCK_WINDOW, MAX_FAILURES, SESSION_SECONDS, safe_next
from app.main import AppState, create_app
from tests.login_helper import SESSION_SECRET, form_token, login
from tests.memory_repo import MemoryRepo
from tests.test_api import KEY

USER, PASSWORD = "hr-uji", "sandi-uji-rekaan"


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def app():
    clock = Clock()
    state = AppState(MemoryRepo(), KEY, lambda d: None, None, 60, dashboard_user=USER,
                     dashboard_password=PASSWORD, session_secret=SESSION_SECRET,
                     clock=clock)  # fmt: skip
    with TestClient(create_app(state)) as client:
        yield client, clock


def attempt(client: TestClient, username: str, password: str, next_path: str = "/"):
    token = form_token(client.get("/login").text)
    return client.post("/login", data={"username": username, "password": password,
                                       "csrf_token": token, "next": next_path},
                       follow_redirects=False)  # fmt: skip


def test_correct_login_sets_strict_httponly_session(app) -> None:
    client, _ = app
    response = attempt(client, USER, PASSWORD)
    assert response.status_code == 303 and response.headers["location"] == "/"
    cookie = next(c for c in response.headers.get_list("set-cookie") if c.startswith("cvs_sesi="))
    lowered = cookie.lower()
    assert "httponly" in lowered and "samesite=strict" in lowered
    assert f"max-age={SESSION_SECONDS}" in lowered
    page = client.get("/")
    assert page.status_code == 200 and USER in page.text and 'action="/logout"' in page.text


@pytest.mark.parametrize(("username", "password"), [
    (USER, "salah"), ("orang-lain", PASSWORD), ("", ""),
])  # fmt: skip
def test_wrong_login_gives_generic_message(app, username: str, password: str) -> None:
    client, _ = app
    response = attempt(client, username, password)
    assert response.status_code == 401
    assert "Username atau password salah." in response.text
    assert "cvs_sesi" not in client.cookies
    assert client.get("/", follow_redirects=False).status_code == 303


def test_lockout_after_five_failures_per_ip_and_username(app) -> None:
    client, clock = app
    for _ in range(MAX_FAILURES):
        assert attempt(client, USER, "salah").status_code == 401
    locked = attempt(client, USER, PASSWORD)  # password benar pun ditolak
    assert locked.status_code == 429 and "dikunci sementara" in locked.text
    assert "15 menit" in locked.text
    assert attempt(client, "akun-lain", "salah").status_code == 401  # kunci per username
    clock.now += LOCK_WINDOW
    assert attempt(client, USER, PASSWORD).status_code == 303


def test_failures_outside_window_do_not_lock(app) -> None:
    client, clock = app
    for _ in range(MAX_FAILURES - 1):
        attempt(client, USER, "salah")
    clock.now += LOCK_WINDOW
    attempt(client, USER, "salah")
    assert attempt(client, USER, PASSWORD).status_code == 303


def test_logout_needs_csrf_and_ends_session(app) -> None:
    client, _ = app
    csrf = login(client, USER, PASSWORD)
    bad = client.post("/logout", data={"csrf_token": "salah"}, follow_redirects=False)
    assert bad.status_code == 403 and client.get("/").status_code == 200
    response = client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/login"
    assert client.get("/", follow_redirects=False).status_code == 303


def test_session_expires_after_eight_hours(app) -> None:
    client, clock = app
    login(client, USER, PASSWORD)
    clock.now += SESSION_SECONDS - 1
    assert client.get("/").status_code == 200
    clock.now += 2
    response = client.get("/kriteria", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/login?next=%2Fkriteria"


def test_tampered_session_is_rejected(app) -> None:
    client, _ = app
    login(client, USER, PASSWORD)
    value = client.cookies["cvs_sesi"]
    body, mac = value.split(".")
    client.cookies.clear()
    client.cookies.set("cvs_sesi", f"{body}x.{mac}")  # isi diubah, tanda tangan lama
    assert client.get("/", follow_redirects=False).status_code == 303


def test_csrf_required_on_every_post(app) -> None:
    client, _ = app
    no_cookie = TestClient(client.app).post(
        "/login",
        data={"username": USER, "password": PASSWORD, "csrf_token": "tebakan"},
        follow_redirects=False,
    )
    assert no_cookie.status_code == 403  # form login tanpa cookie CSRF
    login(client, USER, PASSWORD)
    body = {"keputusan": "setuju", "oleh": "Rani", "alasan": "cocok"}
    for token in ("", "salah"):
        response = client.post("/kandidat/1/keputusan", data={**body, "csrf_token": token})
        assert response.status_code == 403
        hapus = {"konfirmasi_id": "1", "oleh": "Rani", "alasan": "x", "csrf_token": token}
        assert client.post("/kandidat/1/hapus", data=hapus).status_code == 403


def test_redirect_back_to_requested_page(app) -> None:
    client, _ = app
    response = client.get("/kriteria?x=1", follow_redirects=False)
    assert response.headers["location"] == "/login?next=%2Fkriteria%3Fx%3D1"
    page = client.get(response.headers["location"])
    assert 'name="next" value="/kriteria?x=1"' in page.text
    assert attempt(client, USER, PASSWORD, "/kriteria?x=1").headers["location"] == "/kriteria?x=1"


@pytest.mark.parametrize("target", [
    "https://evil.test/", "//evil.test", "/\\evil.test", "\\\\evil.test", "javascript:alert(1)",
    "evil.test", "/%0d%0aSet-Cookie:x", "/\tx", "",
])  # fmt: skip
def test_open_redirect_blocked(app, target: str) -> None:
    client, _ = app
    response = attempt(client, USER, PASSWORD, target)
    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith("/") and not location.startswith("//") and "evil" not in location
    assert safe_next(target) in ("/", "/%0d%0aSet-Cookie:x")


def test_production_state_wires_session_secret_and_notifier(monkeypatch) -> None:
    """Regresi: field baru di AppState pernah menggeser argumen posisi (notifier masuk ke
    session_secret) sehingga app gagal start. Field setelah pipeline_timeout kini kw-only."""
    from types import SimpleNamespace

    import screening.config as config
    import screening.db as db
    import screening.embed as embed
    from app import main
    from screening.notify import DingTalkConfig, DingTalkNotifier

    class Repo:
        def __init__(self, url: str) -> None: ...
        def apply_schema(self, path) -> None: ...
        def load_criteria_dir(self, path) -> list:
            return []

    settings = SimpleNamespace(
        database_url="x", criteria_dir="x", groq_tpm=1000, groq_rpm=10, ingest_api_key="k",
        pipeline_timeout=60, llm_cache_dir=None, inbox_dir=None, dashboard_user="u",
        dashboard_password="p", session_secret="rahasia-rekaan", retention_days=None,
        worker_count=0, max_attempts=5, demo_anonymous=True)  # fmt: skip
    monkeypatch.setattr(config, "load_app_settings", lambda: settings)
    monkeypatch.setattr(
        config, "load_settings", lambda: SimpleNamespace(groq_api_key="g", llm_model="m")
    )
    monkeypatch.setattr(config, "load_dingtalk_config", lambda: DingTalkConfig())
    monkeypatch.setattr(db, "PostgresRepository", Repo)
    monkeypatch.setattr(embed, "embedding_available", lambda: False)
    monkeypatch.setattr(main, "backfill_languages", lambda repo: 0)
    monkeypatch.setattr(main, "default_ocr", lambda: None)
    state = main._production_state()
    assert state.session_secret == "rahasia-rekaan" and state.dashboard_user == "u"
    assert isinstance(state.notifier, DingTalkNotifier) and state.demo is True
    with pytest.raises(TypeError):
        AppState(MemoryRepo(), KEY, lambda d: None, None, 60, None)  # posisi ke-6 ditolak
