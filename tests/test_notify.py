"""Test notifikasi DingTalk dengan server DingTalk palsu (HTTP lokal sungguhan)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from app.main import AppState, create_app
from screening.notify import (
    DingTalkConfig,
    DingTalkNotifier,
    Notice,
    RateLimiter,
    failure_notice,
    main_reason,
    render_markdown,
    should_notify,
    sign,
    success_notice,
)
from tests.memory_repo import MemoryRepo
from tests.test_api import KEY, FakeEmbedder, ScriptedClient, make_pdf, post
from tests.test_assess import CV

SECRET = "SECtest-rahasia"
TOKEN = "token-rahasia-123"
BORDERLINE = "gerbang di ambang batas: gerbang pengalaman menjadi Perlu ditinjau bila ..."
ROUTINE = [
    "Ketersediaan bergabung segera (Available join ASAP): konfirmasi saat wawancara",
    "konfirmasi soft skill saat wawancara: visionary, creative",
]
CONTACT_CV = CV.replace(
    "rina@gmail.com",
    "rina@gmail.com | 0812-3456-7890 | Jl. Melati No. 5, Bandung | linkedin.com/in/rinakartika",
)


class FakeDingTalk:
    """Server palsu: memeriksa tanda tangan seperti DingTalk dan mencatat pesan."""

    def __init__(self, replies: list[tuple[int, dict]] | None = None) -> None:
        self.replies = list(replies or [])
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers["Content-Length"]))
                query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                outer.requests.append({"query": query, "body": json.loads(body)})
                status, reply = outer.replies.pop(0) if outer.replies else (200, outer.check(query))
                data = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/robot/send?access_token={TOKEN}"

    @staticmethod
    def check(query: dict) -> dict:
        """Hitung ulang tanda tangan secara mandiri (bukan memakai screening.notify.sign)."""
        timestamp, signature = query["timestamp"][0], query["sign"][0]
        expected = base64.b64encode(
            hmac.new(SECRET.encode(), f"{timestamp}\n{SECRET}".encode(), hashlib.sha256).digest()
        ).decode()
        ok = signature == expected and query["access_token"] == [TOKEN]
        return {"errcode": 0, "errmsg": "ok"} if ok else {"errcode": 310000, "errmsg": "sign"}

    def close(self) -> None:
        self.server.shutdown()


@pytest.fixture
def dingtalk():
    server = FakeDingTalk()
    yield server
    server.close()


def notifier(url: str, secret: str = SECRET) -> DingTalkNotifier:
    config = DingTalkConfig(url, secret, "http://dashboard.test")
    return DingTalkNotifier(config, sleep=lambda s: None, retry_delay=0)


NOTICE = Notice(7, "Rina Kartika", "Junior Architect", "Shortlist", 95.0, [], "alasan")

# ---------------------------------------------------------------- tanda tangan


def test_signature_matches_dingtalk_algorithm() -> None:
    # Nilai tetap: base64(HMAC-SHA256(secret, "1700000000000" + newline + secret)).
    assert sign(SECRET, 1700000000000) == "wU4VhwifwxOAUkX79iAXN8wLnxM7Sph6BqTR6DeCTVo="


def test_signed_request_accepted_by_fake_server(dingtalk) -> None:
    step = notifier(dingtalk.url).send(NOTICE)
    assert (step.langkah, step.status, step.catatan) == ("notifikasi", "ok", "berhasil")
    [request] = dingtalk.requests
    assert set(request["query"]) == {"access_token", "timestamp", "sign"}
    assert request["body"]["msgtype"] == "markdown"


def test_wrong_secret_is_rejected_and_retried_once(dingtalk) -> None:
    step = notifier(dingtalk.url, secret="salah").send(NOTICE)
    assert step.status == "gagal" and step.catatan == "gagal: errcode 310000"
    assert len(dingtalk.requests) == 2  # kirim + satu kali coba ulang


# ---------------------------------------------------------------- pemilihan


@pytest.mark.parametrize(
    ("category", "flags", "expected"),
    [
        ("Shortlist", [], True),
        ("Perlu ditinjau", ROUTINE, True),
        ("Tidak lolos", ROUTINE, False),
        ("Tidak lolos", ["status pendidikan: masih kuliah"], False),
        ("Tidak lolos", [*ROUTINE, BORDERLINE], True),
    ],
)
def test_category_selection(category: str, flags: list[str], expected: bool) -> None:
    assert should_notify(category, flags) is expected
    notice = success_notice(1, "Rina", "Junior Architect", 50.0, category, flags, ["a"])
    assert (notice is not None) is expected


def test_plain_reject_is_not_sent(dingtalk) -> None:
    notice = success_notice(1, "Rina", "Junior Architect", 40.0, "Tidak lolos", ROUTINE, ["a"])
    step = notifier(dingtalk.url).send(notice)
    assert (step.status, step.catatan) == ("dilewati", "kategori tidak dinotifikasi")
    assert dingtalk.requests == []


def test_failure_is_always_sent(dingtalk) -> None:
    notice = failure_notice(3, "CV Budi.pdf", "Junior Architect", "berkas bukan PDF")
    assert notifier(dingtalk.url).send(notice).status == "ok"
    text = dingtalk.requests[0]["body"]["markdown"]["text"]
    assert "Gagal diproses" in text and "berkas bukan PDF" in text and "/kandidat/3" in text


def test_main_reason_prefers_failed_gate() -> None:
    reasons = ["gerbang jurusan: Lolos (sesuai)", "gerbang pengalaman: Gugur (7 bulan)",
               "komponen terlemah pengalaman: 15/100"]  # fmt: skip
    assert main_reason(reasons) == "gerbang pengalaman: Gugur (7 bulan)"
    assert main_reason([reasons[0], reasons[2]]) == "komponen terlemah pengalaman: 15/100"


# ---------------------------------------------------------------- isi pesan


def test_message_content_without_routine_flags_or_contacts() -> None:
    flags = [*ROUTINE, BORDERLINE, "status pendidikan: masih kuliah (Architecture)"]
    reasons = ["gerbang jurusan: Lolos (x)", "gerbang pengalaman: Gugur (relevan 7 bulan)"]
    notice = success_notice(5, "Rina Kartika", "Junior Architect", 43.6, "Tidak lolos", flags,
                            reasons)  # fmt: skip
    message = render_markdown(notice, "http://dashboard.test/")
    text = message["markdown"]["text"]
    for part in ("Rina Kartika", "Junior Architect", "Tidak lolos", "43.6", BORDERLINE,
                 "status pendidikan: masih kuliah", "gerbang pengalaman: Gugur",
                 "(http://dashboard.test/kandidat/5)"):  # fmt: skip
        assert part in text
    assert "soft skill" not in text and "Ketersediaan" not in text
    assert "Rina Kartika" in message["markdown"]["title"]


def test_contact_patterns_are_scrubbed_as_last_resort() -> None:
    notice = failure_notice(9, "CV Rina 0812-3456-7890 rina@gmail.com.pdf", "Junior Architect",
                            "lihat linkedin.com/in/rina")  # fmt: skip
    text = render_markdown(notice, "http://dashboard.test")["markdown"]["text"]
    assert "0812" not in text and "rina@gmail.com" not in text and "linkedin" not in text
    assert "http://dashboard.test/kandidat/9" in text  # tautan dashboard tetap utuh


# ---------------------------------------------------------------- coba ulang dan batas


def test_retry_once_then_success() -> None:
    server = FakeDingTalk(replies=[(500, {})])
    try:
        step = notifier(server.url).send(NOTICE)
    finally:
        server.close()
    assert (step.status, step.catatan) == ("ok", "berhasil setelah coba ulang")
    assert len(server.requests) == 2


def test_unreachable_server_records_code_only() -> None:
    url = f"http://127.0.0.1:9/robot/send?access_token={TOKEN}"  # port 9: tidak ada server
    step = notifier(url).send(NOTICE)
    assert step.status == "gagal" and step.catatan.startswith("gagal: ")
    assert TOKEN not in step.catatan and SECRET not in step.catatan and "http" not in step.catatan


def test_not_configured_is_skipped() -> None:
    for config in (DingTalkConfig(), DingTalkConfig("https://x", ""), DingTalkConfig("", "s")):
        step = DingTalkNotifier(config).send(NOTICE)
        assert (step.status, step.catatan) == ("dilewati", "tidak dikonfigurasi")


def test_config_repr_hides_secrets() -> None:
    text = repr(DingTalkConfig(f"https://oapi.dingtalk.com/robot/send?access_token={TOKEN}",
                               SECRET))  # fmt: skip
    assert TOKEN not in text and SECRET not in text


def test_rate_limiter_allows_20_per_minute() -> None:
    now, sleeps = [0.0], []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    limiter = RateLimiter(clock=lambda: now[0], sleep=sleep)
    for _ in range(20):
        assert limiter.acquire() == 0.0
        now[0] += 1.0
    assert limiter.acquire() == pytest.approx(40.0)  # kiriman pertama keluar jendela di t=60
    assert sleeps == [pytest.approx(40.0)]


# ---------------------------------------------------------------- lewat /ingest


@pytest.fixture
def ingest_with(dingtalk):
    def make(url: str):
        repo = MemoryRepo()
        state = AppState(repo, KEY, lambda d: ScriptedClient(), FakeEmbedder(), 60,
                         notifier=notifier(url))  # fmt: skip
        return repo, TestClient(create_app(state))

    return make


def test_ingest_sends_notification_without_contacts(ingest_with, dingtalk) -> None:
    repo, client = ingest_with(dingtalk.url)
    with client:
        response = post(client, make_pdf(CONTACT_CV))
        client.app.state.notifications.drain()
    assert response.status_code == 200
    [request] = dingtalk.requests
    text = json.dumps(request["body"], ensure_ascii=False)
    assert "Rina Kartika" in text and "/kandidat/1" in text
    for contact in ("rina@gmail.com", "0812", "3456", "Melati", "Bandung", "linkedin"):
        assert contact not in text, contact
    assert repo.steps[1][-1].catatan == "berhasil"


def test_send_failure_does_not_fail_ingest(ingest_with) -> None:
    server = FakeDingTalk(replies=[(500, {}), (503, {})])
    repo, client = ingest_with(server.url)
    try:
        with client:
            response = post(client, make_pdf(CV))
            client.app.state.notifications.drain()
    finally:
        server.close()
    assert response.status_code == 200 and repo.candidates[1]["status"] == "selesai"
    last = repo.steps[1][-1]
    assert (last.langkah, last.status, last.catatan) == ("notifikasi", "gagal", "gagal: HTTP 503")


def test_pipeline_failure_is_notified(ingest_with, dingtalk) -> None:
    repo, client = ingest_with(dingtalk.url)
    with client:
        response = post(client, b"%PDF-1.4 rusak")
        client.app.state.notifications.drain()
    assert response.status_code == 422
    [request] = dingtalk.requests
    text = request["body"]["markdown"]["text"]
    assert "Gagal diproses" in text and "berkas bukan PDF/DOCX yang bisa dibaca" in text
    assert (repo.steps[1][-1].langkah, repo.steps[1][-1].status) == ("notifikasi_gagal", "ok")


# ---------------------------------------------------------------- aturan gagal


@pytest.fixture
def quota_app(dingtalk):
    """App dengan LLM yang selalu 429 (atau tidak, lewat flags) dan DingTalk palsu."""
    repo, flags = MemoryRepo(), {"quota": True}
    state = AppState(repo, KEY, lambda d: ScriptedClient(flags["quota"]), FakeEmbedder(), 60,
                     notifier=notifier(dingtalk.url))  # fmt: skip
    with TestClient(create_app(state)) as client:
        yield client, repo, flags


def notify_steps(repo: MemoryRepo, kandidat_id: int = 1) -> list[tuple[str, str]]:
    return [(s.status, s.catatan) for s in repo.steps.get(kandidat_id, [])
            if s.langkah == "notifikasi_gagal"]  # fmt: skip


def test_429_notified_only_on_last_attempt(quota_app, dingtalk) -> None:
    client, repo, _ = quota_app
    pdf = make_pdf(CV)
    for attempt in (1, 2):
        assert post(client, pdf, percobaan=attempt, maks_percobaan=3).status_code == 429
        client.app.state.notifications.drain()
        assert dingtalk.requests == []
    assert post(client, pdf, percobaan=3, maks_percobaan=3).status_code == 429
    client.app.state.notifications.drain()
    [request] = dingtalk.requests
    assert "kuota LLM habis" in request["body"]["markdown"]["text"]
    assert [status for status, _ in notify_steps(repo)] == ["dilewati", "dilewati", "ok"]
    assert notify_steps(repo)[0][1].startswith("429 pada percobaan 1/3")


def test_429_without_attempt_fields_counts_as_last(quota_app, dingtalk) -> None:
    client, _, _ = quota_app
    assert post(client, make_pdf(CV)).status_code == 429
    client.app.state.notifications.drain()
    assert len(dingtalk.requests) == 1


def test_failure_notified_at_most_once_per_candidate(quota_app, dingtalk) -> None:
    client, repo, _ = quota_app
    pdf = make_pdf(CV)
    for _ in range(3):  # 429 berulang, tiap kiriman dianggap percobaan terakhir
        assert post(client, pdf).status_code == 429
    client.app.state.notifications.drain()
    assert len(dingtalk.requests) == 1
    assert [status for status, _ in notify_steps(repo)] == ["ok", "dilewati", "dilewati"]
    assert notify_steps(repo)[-1][1] == "sudah pernah dikirim"


def test_broken_pdf_notified_immediately_even_on_first_attempt(quota_app, dingtalk) -> None:
    client, _, _ = quota_app
    response = post(client, b"%PDF-1.4 rusak", percobaan=1, maks_percobaan=3)
    client.app.state.notifications.drain()
    assert response.status_code == 422 and len(dingtalk.requests) == 1


def test_success_after_notified_failure_is_still_notified(quota_app, dingtalk) -> None:
    client, repo, flags = quota_app
    pdf = make_pdf(CV)
    assert post(client, pdf).status_code == 429
    flags["quota"] = False
    assert post(client, pdf).status_code == 200
    client.app.state.notifications.drain()
    titles = [r["body"]["markdown"]["title"] for r in dingtalk.requests]
    assert (
        len(titles) == 2
        and titles[0].startswith("CV gagal diproses: ")
        and "Rina Kartika" in titles[1]
    )


@pytest.mark.parametrize(("attempt", "maximum"), [(0, 3), (4, 3), (1, 11), (-1, 1)])
def test_invalid_attempt_fields_rejected(quota_app, attempt: int, maximum: int) -> None:
    client, repo, _ = quota_app
    response = post(client, make_pdf(CV), percobaan=attempt, maks_percobaan=maximum)
    assert response.status_code == 422 and repo.candidates == {}


# ---------------------------------------------------------------- judul dan baris pesan


def test_borderline_reject_title(dingtalk) -> None:
    flags = [*ROUTINE, BORDERLINE]
    notice = success_notice(5, "Rudi", "Junior Architect", 43.6, "Tidak lolos", flags, ["a"])
    assert notifier(dingtalk.url).send(notice).status == "ok"
    body = dingtalk.requests[0]["body"]["markdown"]
    assert body["title"] == "CV Tidak lolos, perlu dicek: Rudi"
    assert body["text"].startswith("#### CV Tidak lolos, perlu dicek: Rudi")


@pytest.mark.parametrize(
    ("category", "title"),
    [("Shortlist", "CV Shortlist: Wulan"), ("Perlu ditinjau", "CV Perlu ditinjau: Wulan")],
)
def test_other_titles_unchanged(category: str, title: str) -> None:
    notice = success_notice(4, "Wulan", "Junior Architect", 95.0, category, [], ["a"])
    assert render_markdown(notice, "http://d")["markdown"]["title"] == title


def test_failure_title_and_file_line(dingtalk) -> None:
    notice = failure_notice(6, "PDF rusak uji.pdf", "Junior Architect", "berkas bukan PDF")
    assert notifier(dingtalk.url).send(notice).status == "ok"
    body = dingtalk.requests[0]["body"]["markdown"]
    assert body["title"] == "CV gagal diproses: PDF rusak uji.pdf"
    assert "- **Berkas:** PDF rusak uji.pdf" in body["text"]
    assert "**Nama:**" not in body["text"] and "belum terbaca" not in body["text"]


def test_ingest_message_carries_top_interview_questions(ingest_with, dingtalk) -> None:
    from screening.interview import jobs_from_stored, suggest_questions, top_questions

    repo, client = ingest_with(dingtalk.url)
    with client:
        assert post(client, make_pdf(CONTACT_CV)).status_code == 200
        client.app.state.notifications.drain()
    detail = repo.get_candidate(1)
    jobs = jobs_from_stored(detail["ekstraksi"], detail["penilaian"])
    names = {k.id: k.nama for k in detail["kriteria"].kompetensi}
    values = {c["id"]: c["nilai"] for c in detail["penilaian"]["kompetensi"]}
    expected = top_questions(suggest_questions(detail["skor"]["tanda"], jobs, names, values))
    assert expected, detail["skor"]["tanda"]  # kandidat uji punya tanda khusus
    text = dingtalk.requests[0]["body"]["markdown"]["text"]
    assert "Pertanyaan wawancara yang disarankan" in text
    for i, question in enumerate(expected, 1):
        assert f"{i}. {question}" in text
