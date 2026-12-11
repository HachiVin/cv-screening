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
    render_action_card,
    render_markdown,
    should_notify,
    sign,
    success_notice,
)
from tests.memory_repo import MemoryRepo
from tests.test_api import KEY, FakeEmbedder, ScriptedClient, make_pdf, post, status, submit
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


NOTICE = Notice(7, "Rina Kartika", "Junior Architect", "Shortlist", 95.0, "alasan")
HR = {"profil": ["2 tahun pengalaman arsitektur"], "alasan": "frasa", "konfirmasi": [],
      "saran": "Jadwalkan wawancara."}  # fmt: skip

# ---------------------------------------------------------------- tanda tangan


def test_signature_matches_dingtalk_algorithm() -> None:
    # Nilai tetap: base64(HMAC-SHA256(secret, "1700000000000" + newline + secret)).
    assert sign(SECRET, 1700000000000) == "wU4VhwifwxOAUkX79iAXN8wLnxM7Sph6BqTR6DeCTVo="


def test_signed_request_accepted_by_fake_server(dingtalk) -> None:
    step = notifier(dingtalk.url).send(NOTICE)
    assert (step.langkah, step.status, step.catatan) == ("notifikasi", "ok", "berhasil")
    [request] = dingtalk.requests
    assert set(request["query"]) == {"access_token", "timestamp", "sign"}
    assert request["body"]["msgtype"] == "actionCard"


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
    notice = success_notice(1, "Rina", "Junior Architect", 50.0, category, flags, HR)
    assert (notice is not None) is expected


def test_plain_reject_is_not_sent(dingtalk) -> None:
    notice = success_notice(1, "Rina", "Junior Architect", 40.0, "Tidak lolos", ROUTINE, HR)
    step = notifier(dingtalk.url).send(notice)
    assert (step.status, step.catatan) == ("dilewati", "kategori tidak dinotifikasi")
    assert dingtalk.requests == []


def test_failure_is_always_sent(dingtalk) -> None:
    notice = failure_notice(3, "CV Budi.pdf", "Junior Architect", "berkas bukan PDF")
    assert notifier(dingtalk.url).send(notice).status == "ok"
    text = dingtalk.requests[0]["body"]["actionCard"]["text"]
    assert "Gagal diproses · CV Budi.pdf" in text and "berkas bukan PDF" in text
    assert dingtalk.requests[0]["body"]["actionCard"]["singleURL"].endswith("/kandidat/3")


# ---------------------------------------------------------------- isi pesan


def test_message_layout_borderline_reject() -> None:
    hr = {"profil": ["5,8 tahun kerja, 0,6 tahun di bidang arsitektur",
                     "Posisi terakhir: Drafter", "S1 Arsitektur, masih kuliah"],
          "alasan": "pengalaman desain & konstruksi 7 bulan, di bawah syarat 24 bulan",
          "konfirmasi": ["Label satu pekerjaan menentukan hasil", "Tahun proyek di luar masa kerja",
                         "Pendidikan belum selesai", "Periode kerja hanya tahun",
                         "Kemungkinan overqualified"],
          "saran": "Cek ulang label pekerjaan Drafter."}  # fmt: skip
    notice = success_notice(5, "Rina Kartika", "Junior Architect", 43.6, "Tidak lolos",
                            [*ROUTINE, BORDERLINE], hr)  # fmt: skip
    message = render_action_card(notice, "http://dashboard.test/")
    card = message["actionCard"]
    assert message["msgtype"] == "actionCard"
    assert card["text"].split("\n\n") == [
        "**Tidak lolos, perlu dicek · Rina Kartika · Skor 43,6**",
        "Junior Architect",
        "- 5,8 tahun kerja, 0,6 tahun di bidang arsitektur\n- Posisi terakhir: Drafter\n"
        "- S1 Arsitektur, masih kuliah",
        "**Kenapa tidak lolos:** pengalaman desain & konstruksi 7 bulan, di bawah syarat 24 bulan",
        "**Perlu dikonfirmasi:**\n- Label satu pekerjaan menentukan hasil\n"
        "- Tahun proyek di luar masa kerja\n- Pendidikan belum selesai\n- +2 lainnya",
        "**Saran:** Cek ulang label pekerjaan Drafter.",
    ]
    assert card["title"] == "Tidak lolos, perlu dicek · Rina Kartika · Skor 43,6"
    assert (card["singleTitle"], card["singleURL"]) == (
        "Buka di dashboard", "http://dashboard.test/kandidat/5")  # fmt: skip
    fallback = render_markdown(notice, "http://dashboard.test/")["markdown"]
    assert fallback["text"] == (card["text"] + "\n\n[Buka di dashboard]"
                                "(http://dashboard.test/kandidat/5)")  # fmt: skip
    assert fallback["title"] == card["title"]


def test_rejected_action_card_falls_back_to_markdown() -> None:
    server = FakeDingTalk(replies=[(200, {"errcode": 40035}), (200, {"errcode": 40035})])
    try:
        step = notifier(server.url).send(NOTICE)
    finally:
        server.close()
    assert [r["body"]["msgtype"] for r in server.requests] == ["actionCard", "actionCard",
                                                              "markdown"]  # fmt: skip
    assert (step.status, step.catatan) == ("ok", "berhasil (markdown cadangan)")


@pytest.mark.parametrize("reply", [(200, {"errcode": 310000}), (503, {})])
def test_signature_or_server_error_has_no_markdown_fallback(reply) -> None:
    server = FakeDingTalk(replies=[reply, reply])
    try:
        step = notifier(server.url).send(NOTICE)
    finally:
        server.close()
    assert step.status == "gagal" and len(server.requests) == 2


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
        assert submit(client, make_pdf(CONTACT_CV))["status"] == "selesai"
        client.app.state.notifications.drain()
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
            body = submit(client, make_pdf(CV))
            client.app.state.notifications.drain()
    finally:
        server.close()
    assert body["status"] == "selesai" and repo.candidates[1]["status"] == "selesai"
    last = repo.steps[1][-1]
    assert (last.langkah, last.status, last.catatan) == ("notifikasi", "gagal", "gagal: HTTP 503")


def test_pipeline_failure_is_notified(ingest_with, dingtalk) -> None:
    repo, client = ingest_with(dingtalk.url)
    with client:
        body = submit(client, b"%PDF-1.4 rusak")
        client.app.state.notifications.drain()
    assert body["status"] == "gagal" and body["alasan"] == "berkas bukan PDF/DOCX yang bisa dibaca"
    [request] = dingtalk.requests
    text = request["body"]["actionCard"]["text"]
    assert "Gagal diproses" in text and "**Kenapa gagal:** Berkas tidak bisa dibaca." in text
    assert "**Saran:** Minta kandidat mengirim ulang CV dalam PDF." in text
    assert "PDF/DOCX" not in text  # alasan teknis tetap untuk n8n, bukan untuk HR
    assert (repo.steps[1][-1].langkah, repo.steps[1][-1].status) == ("notifikasi_gagal", "ok")


# ---------------------------------------------------------------- aturan gagal


@pytest.fixture
def quota_app(dingtalk):
    """App dengan LLM yang selalu 429 (atau tidak, lewat flags), DingTalk palsu, dan batas
    3 percobaan."""
    repo, flags = MemoryRepo(), {"quota": True}
    state = AppState(repo, KEY, lambda d: ScriptedClient(flags["quota"]), FakeEmbedder(), 60,
                     notifier=notifier(dingtalk.url), max_attempts=3)  # fmt: skip
    with TestClient(create_app(state)) as client:
        yield client, repo, flags


def notify_steps(repo: MemoryRepo, kandidat_id: int = 1) -> list[tuple[str, str]]:
    return [(s.status, s.catatan) for s in repo.steps.get(kandidat_id, [])
            if s.langkah == "notifikasi_gagal"]  # fmt: skip


def run_queue(client) -> int:
    done = client.app.state.workers.run_until_empty()
    client.app.state.notifications.drain()
    return done


def test_429_requeues_with_retry_after_instead_of_failing(quota_app, dingtalk) -> None:
    client, repo, flags = quota_app
    assert post(client, make_pdf(CV)).status_code == 202
    assert run_queue(client) == 1
    body = status(client, 1)
    assert body["status"] == "antre" and body["percobaan"] == 1
    assert "percobaan 1/3" in body["catatan"] and "30 detik" in body["catatan"]
    assert dingtalk.requests == []  # bukan gagal: tidak ada notifikasi
    assert run_queue(client) == 0  # Retry-After (30 detik) belum lewat
    repo.advance(30)
    flags["quota"] = False
    assert run_queue(client) == 1
    assert status(client, 1)["status"] == "selesai"
    assert [r["body"]["actionCard"]["title"] for r in dingtalk.requests] == [
        "Perlu ditinjau · Rina Kartika · Skor 56,0"
    ]
    assert [s.langkah for s in repo.steps[1]].count("antre_ulang") == 1


def test_429_fails_permanently_after_max_attempts_and_notifies_once(quota_app, dingtalk) -> None:
    client, repo, _ = quota_app
    post(client, make_pdf(CV))
    for _ in range(3):
        run_queue(client)
        repo.advance(30)
    body = status(client, 1)
    assert body["status"] == "gagal" and body["alasan"].startswith("kuota LLM habis (429)")
    [request] = dingtalk.requests
    assert "Layanan penilaian sedang penuh" in request["body"]["actionCard"]["text"]
    assert [st for st, _ in notify_steps(repo)] == ["dilewati", "dilewati", "ok"]
    assert notify_steps(repo)[0][1].startswith("kuota LLM (429) pada percobaan 1/3")
    assert 1 not in repo.queue


def test_request_too_large_is_not_retried(dingtalk) -> None:
    from screening.extract import RequestTooLargeError

    class TooLarge:
        def complete(self, messages):
            raise RequestTooLargeError("413")

    repo = MemoryRepo()
    state = AppState(repo, KEY, lambda d: TooLarge(), FakeEmbedder(), 60,
                     notifier=notifier(dingtalk.url))  # fmt: skip
    with TestClient(create_app(state)) as client:
        assert submit(client, make_pdf(CV))["alasan"].startswith("CV terlalu panjang")
        client.app.state.notifications.drain()
    assert len(dingtalk.requests) == 1


def test_job_taken_too_often_fails(quota_app, dingtalk) -> None:
    client, repo, flags = quota_app
    flags["quota"] = False
    post(client, make_pdf(CV))
    for _ in range(3):  # app "mati" tiga kali saat memproses
        repo.claim_job("worker-mati")
        repo.advance(1)
        repo.recover_stale(0)
    body = submit(client, make_pdf(CV + "\nlain"))  # memicu worker
    assert body["status"] == "selesai"
    assert status(client, 1) == {"kandidat_id": 1, "status": "gagal",
                                 "alasan": "melebihi batas percobaan pemrosesan"}  # fmt: skip


def test_failure_notified_at_most_once_per_candidate(quota_app, dingtalk) -> None:
    client, repo, _ = quota_app
    for _ in range(3):  # gagal, dikirim ulang, gagal lagi
        assert submit(client, b"%PDF-1.4 rusak")["status"] == "gagal"
    client.app.state.notifications.drain()
    assert len(dingtalk.requests) == 1
    assert [status for status, _ in notify_steps(repo)] == ["ok", "dilewati", "dilewati"]
    assert notify_steps(repo)[-1][1] == "sudah pernah dikirim"


def test_success_after_notified_failure_is_still_notified(quota_app, dingtalk) -> None:
    client, repo, flags = quota_app
    pdf = make_pdf(CV)
    post(client, pdf)
    for _ in range(3):
        run_queue(client)
        repo.advance(30)
    assert status(client, 1)["status"] == "gagal"
    flags["quota"] = False
    assert submit(client, pdf)["status"] == "selesai"
    client.app.state.notifications.drain()
    titles = [r["body"]["actionCard"]["title"] for r in dingtalk.requests]
    assert (
        len(titles) == 2
        and titles[0].startswith("Gagal diproses · ")
        and "Rina Kartika" in titles[1]
    )


# ---------------------------------------------------------------- judul dan baris pesan


def test_borderline_reject_title(dingtalk) -> None:
    flags = [*ROUTINE, BORDERLINE]
    notice = success_notice(5, "Rudi", "Junior Architect", 43.6, "Tidak lolos", flags, HR)
    assert notifier(dingtalk.url).send(notice).status == "ok"
    body = dingtalk.requests[0]["body"]["actionCard"]
    assert body["title"] == "Tidak lolos, perlu dicek · Rudi · Skor 43,6"
    assert body["text"].startswith("**Tidak lolos, perlu dicek · Rudi · Skor 43,6**")


@pytest.mark.parametrize(
    ("category", "title"),
    [
        ("Shortlist", "Shortlist · Wulan · Skor 95,0"),
        ("Perlu ditinjau", "Perlu ditinjau · Wulan · Skor 95,0"),
    ],  # fmt: skip
)
def test_other_titles_unchanged(category: str, title: str) -> None:
    notice = success_notice(4, "Wulan", "Junior Architect", 95.0, category, [], HR)
    assert render_action_card(notice, "http://d")["actionCard"]["title"] == title


def test_failure_title_and_file_line(dingtalk) -> None:
    notice = failure_notice(6, "PDF rusak uji.pdf", "Junior Architect", "berkas bukan PDF")
    assert notifier(dingtalk.url).send(notice).status == "ok"
    body = dingtalk.requests[0]["body"]["actionCard"]
    assert body["title"] == "Gagal diproses · PDF rusak uji.pdf"
    assert body["text"].split("\n\n") == [
        "**Gagal diproses · PDF rusak uji.pdf**", "Junior Architect",
        "**Kenapa gagal:** berkas bukan PDF"]  # fmt: skip
    assert body["singleURL"] == "http://dashboard.test/kandidat/6"
    assert "**Nama:**" not in body["text"] and "belum terbaca" not in body["text"]


TECHNICAL = ("gerbang", "relevan", "sebagian", "ambang", "variasi terukur",
             "komponen terlemah", "poin", "#0", "#1", "s.d.", "soft skill", "Ketersediaan",
             "Pertanyaan", "?")  # fmt: skip


def test_ingest_message_matches_dashboard_text(ingest_with, dingtalk) -> None:
    from app import hr_detail

    repo, client = ingest_with(dingtalk.url)
    with client:
        assert submit(client, make_pdf(CONTACT_CV))["status"] == "selesai"
        client.app.state.notifications.drain()
    detail = repo.get_candidate(1)
    page = hr_detail.detail_extras(detail)
    text = dingtalk.requests[0]["body"]["actionCard"]["text"]
    lines = [x for x in text.split("\n") if x.strip()]
    assert len(lines) <= 14 and len(text) <= 1500
    labels = [c["judul"] for c in page["konfirmasi"]]
    assert all(f"- {label}" in lines for label in labels[:3])
    assert f"**Saran:** {' '.join(page['ringkasan']['tindakan'])}" in lines
    for term in TECHNICAL:
        assert term not in text, term
    for contact in ("rina@gmail.com", "0812", "Melati", "Bandung", "linkedin"):
        assert contact not in text, contact
