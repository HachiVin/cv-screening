"""Mode demo anonim (DEMO_ANONIM=1): tidak ada nama, email, telepon, atau nama perusahaan
asli di HTML, CSV, maupun DingTalk; data di database tidak diubah."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import demo
from app.main import AppState, create_app
from screening.extract import LlmResponse
from screening.notify import DingTalkConfig, DingTalkNotifier
from tests.login_helper import SESSION_SECRET, login
from tests.memory_repo import PERSONAL_TABLE, MemoryRepo
from tests.test_api import EXTRACTION_JSON, KEY, FakeEmbedder, make_pdf
from tests.test_assess import CV, answer

HR = ("hr-uji", "sandi-uji-rekaan")
SECRET_ITEMS = ("Rina", "Kartika", "rina@gmail.com", "0812-3456-7890", "3456",
                "PT Bangun", "Bangun", "Studio Satu")  # fmt: skip
CV_DEMO = CV.replace("rina@gmail.com\n", "rina@gmail.com\nHP 0812-3456-7890\n")


def tricky_answer() -> str:
    """Penilaian yang alasannya menyebut nama perusahaan dan kandidat (harus diganti)."""
    return answer(pekerjaan=[
        {"index": 0, "label": "relevan", "alasan": "supervisi di PT Bangun oleh Rina",
         "kutipan": "supervising construction"},
        {"index": 1, "label": "sebagian", "alasan": "drafter di Studio Satu", "kutipan": "Drafter"},
    ])  # fmt: skip


class Client:
    def complete(self, messages: list[dict[str, str]]) -> LlmResponse:
        is_assess = "pekerjaan" in messages[-1]["content"]
        return LlmResponse(tricky_answer() if is_assess else EXTRACTION_JSON, "palsu", 1, 1)


class Recorder:
    """Pengirim DingTalk palsu: simpan isi pesan."""

    def __init__(self) -> None:
        self.bodies: list[str] = []

    def __call__(self, url: str, body: bytes) -> tuple[int, bytes]:
        self.bodies.append(body.decode("utf-8"))
        return 200, b'{"errcode": 0}'


def make_app(demo_on: bool, recorder: Recorder) -> tuple[TestClient, MemoryRepo]:
    repo = MemoryRepo()
    notifier = DingTalkNotifier(DingTalkConfig("https://contoh.invalid/robot", "rahasia-uji"),
                                post=recorder, sleep=lambda s: None, retry_delay=0)  # fmt: skip
    state = AppState(repo, KEY, lambda deadline: Client(), FakeEmbedder(), pipeline_timeout=60,
                     dashboard_user=HR[0], dashboard_password=HR[1],
                     session_secret=SESSION_SECRET, notifier=notifier,
                     demo=demo_on)  # fmt: skip
    return TestClient(create_app(state)), repo


def submit(client: TestClient, name: str, text: str) -> None:
    response = client.post("/ingest", headers={"X-API-Key": KEY},
                           data={"lowongan_id": "junior_architect", "sumber": "folder"},
                           files={"file": (name, make_pdf(text))})  # fmt: skip
    assert response.status_code == 202, response.text


@pytest.fixture
def demo_app():
    recorder = Recorder()
    client, repo = make_app(True, recorder)
    with client:
        login(client, *HR)
        submit(client, "CV Sample 3.pdf", CV_DEMO)
        submit(client, "lamaran.pdf", CV_DEMO + "Nomor 2\n")
        assert client.app.state.workers.run_until_empty() == 2
        client.app.state.notifications.drain(5)
        yield client, repo, recorder


def assert_clean(text: str) -> None:
    lowered = text.lower()
    found = [item for item in SECRET_ITEMS if item.lower() in lowered]
    assert found == []


def test_html_csv_and_dingtalk_have_no_real_personal_or_company_data(demo_app) -> None:
    client, repo, recorder = demo_app
    index, detail = client.get("/").text, client.get("/kandidat/1").text
    exported = client.get("/ekspor.csv").text
    for text in (index, detail, client.get("/kandidat/2").text, exported, *recorder.bodies):
        assert_clean(text)
    assert "Kandidat 3" in index and "Kandidat #2" in index and "Kandidat 3" in exported
    assert "Perusahaan A" in detail and "Perusahaan B" in detail
    assert "disembunyikan dalam mode demo" in detail
    assert recorder.bodies and all("Kandidat" in json.loads(b)["actionCard"]["title"]
                                   for b in recorder.bodies)  # fmt: skip
    personal = repo.rows[1][PERSONAL_TABLE]  # database tidak diubah
    assert personal["nama"] == ["Rina Kartika"] and "rina@gmail.com" in personal["email"]


def test_without_demo_mode_real_data_is_shown() -> None:
    client, _ = make_app(False, Recorder())
    with client:
        login(client, *HR)
        submit(client, "CV Sample 3.pdf", CV_DEMO)
        client.app.state.workers.run_until_empty()
        detail = client.get("/kandidat/1").text
    assert "Rina Kartika" in detail and "PT Bangun" in detail and "rina@gmail.com" in detail


@pytest.mark.parametrize(("nama_file", "label"), [
    ("CV Sample 4.pdf", "Kandidat 4"), ("cv_sample_12.docx", "Kandidat 12"),
    ("lamaran.pdf", "Kandidat #7"), (None, "Kandidat #7"),
])  # fmt: skip
def test_candidate_label(nama_file, label) -> None:
    assert demo.candidate_label(7, nama_file) == label


def test_company_letters_per_candidate_and_legal_form_variants() -> None:
    mask = demo.DemoMask.build(1, None, {}, [
        {"perusahaan": "PT Bangun Jaya"}, {"perusahaan": "pt  bangun jaya"},
        {"perusahaan": "Studio Satu"}, {"perusahaan": None},
    ])  # fmt: skip
    assert mask.text("Di PT. Bangun Jaya lalu Studio Satu; Bangun Jaya lagi") == (
        "Di Perusahaan A lalu Perusahaan B; Perusahaan A lagi"
    )
    assert mask.text("membangun jayanya") == "membangun jayanya"  # hanya kata utuh
    assert demo.letter(25) == "Z" and demo.letter(26) == "AA"


def test_demo_search_matches_label_only(demo_app) -> None:
    client, *_ = demo_app
    assert "/kandidat/1" in client.get("/?cari=kandidat 3").text
    by_real_name = client.get("/?cari=Rina").text
    assert "/kandidat/1" not in by_real_name and "cocok dengan filter" in by_real_name
    exported = client.get("/ekspor.csv?cari=Rina").text.strip().splitlines()
    assert len(exported) == 1  # hanya header
    assert "Kandidat 3" in client.get("/ekspor.csv?cari=kandidat%203").text


def test_original_cv_hidden_in_demo_mode(demo_app) -> None:
    client, repo, _ = demo_app
    assert repo.has_original_file(1)  # tersimpan, tetapi tidak ditampilkan
    assert "Lihat CV asli" not in client.get("/kandidat/1").text
    assert "/kandidat/1/cv" not in client.get("/kandidat/1").text
    assert client.get("/kandidat/1/cv").status_code == 404
