"""Test endpoint /ingest dan /health dengan repositori memori dan LLM palsu."""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.main import AppState, create_app
from screening.extract import LlmResponse, QuotaExceededError
from screening.pdf_reader import Block
from screening.schema import Criteria
from tests.memory_repo import MemoryRepo
from tests.test_assess import CV, EXTRACTION, answer

KEY = "kunci-test"
EXTRACTION_JSON = EXTRACTION.model_dump_json(
    exclude={"experiences": {"__all__": {"presisi_mulai", "presisi_selesai"}}}
)


class ScriptedClient:
    """LLM palsu: jawaban ekstraksi lalu penilaian. Bisa diminta melempar 429."""

    calls = 0

    def __init__(self, fail_quota: bool = False) -> None:
        self.fail_quota = fail_quota

    def complete(self, messages: list[dict[str, str]]) -> LlmResponse:
        ScriptedClient.calls += 1
        if self.fail_quota:
            raise QuotaExceededError("kuota habis", retry_after=30)
        is_assess = "pekerjaan" in messages[-1]["content"]
        content = answer() if is_assess else EXTRACTION_JSON
        return LlmResponse(content, "palsu", 10, 10)


class FakeEmbedder:
    def encode(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, float(len(t) % 7)] for t in texts]


def make_pdf(text: str) -> bytes:
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), text, fontsize=10)
        return doc.tobytes()


@pytest.fixture
def setup():
    repo = MemoryRepo()
    flags = {"quota": False}
    ScriptedClient.calls = 0
    state = AppState(repo, KEY, lambda deadline: ScriptedClient(flags["quota"]),
                     FakeEmbedder(), pipeline_timeout=60)  # fmt: skip
    with TestClient(create_app(state)) as client:
        yield client, repo, flags, state


def post(client: TestClient, pdf: bytes, key: str | None = KEY, **form) -> object:
    data = {"lowongan_id": "junior_architect", "sumber": "form", **form}
    headers = {"X-API-Key": key} if key else {}
    return client.post("/ingest", files={"file": ("Rina Kartika CV.pdf", pdf)}, data=data,
                       headers=headers)  # fmt: skip


def submit(client: TestClient, pdf: bytes, **form) -> dict:
    """Kirim CV (harus 202), proses antrean di thread test, kembalikan status akhirnya."""
    response = post(client, pdf, **form)
    assert response.status_code == 202, response.text
    client.app.state.workers.run_until_empty()
    return status(client, response.json()["kandidat_id"])


def status(client: TestClient, kandidat_id: int) -> dict:
    response = client.get(f"/kandidat/{kandidat_id}/status", headers={"X-API-Key": KEY})
    assert response.status_code == 200, response.text
    return response.json()


def test_health(setup) -> None:
    client, *_ = setup
    assert client.get("/health").json() == {"status": "ok", "database": True, "embedding": True}


@pytest.mark.parametrize("key", [None, "salah"])
def test_ingest_requires_api_key(setup, key) -> None:
    client, repo, *_ = setup
    assert post(client, make_pdf(CV), key=key).status_code == 401
    assert repo.candidates == {}


def test_ingest_runs_pipeline_and_stores_personal_data_separately(setup) -> None:
    client, repo, *_ = setup
    response = post(client, make_pdf(CV))
    assert response.status_code == 202, response.text
    assert response.json() == {"kandidat_id": 1, "status": "antre"}
    assert response.headers["location"] == "/kandidat/1/status"
    assert status(client, 1)["status"] == "antre" and 1 not in repo.results  # belum diproses
    assert client.app.state.workers.run_until_empty() == 1
    body = status(client, 1)
    assert body["status"] == "selesai" and body["kategori"] in ("Shortlist", "Perlu ditinjau")
    assert 1 not in repo.queue  # berkas keluar dari antrean bersama penyimpanan hasil
    result = repo.results[1]
    assert "rina@gmail.com" in repo.personal[1]["email"]
    assert "Rina" not in result.masked.masked_text and "rina@" not in result.masked.masked_text
    assert repo.personal[1]["nama_file"] == "Rina Kartika CV.pdf"
    assert result.similarities is not None and len(result.similarities) == 2
    client.app.state.notifications.drain()
    steps = [s.langkah for s in repo.steps[1]]
    assert steps == ["baca_pdf", "samarkan", "deteksi_bahasa", "ekstraksi", "penilaian",
                     "embedding", "skor", "notifikasi"]  # fmt: skip
    assert repo.candidates[1]["bahasa_cv"] in ("en", "id")
    assert repo.steps[1][-1].catatan == "tidak dikonfigurasi"


def test_duplicate_file_is_rejected_without_llm_call(setup) -> None:
    client, repo, *_ = setup
    pdf = make_pdf(CV)
    queued = post(client, pdf)
    assert queued.status_code == 202
    again = post(client, pdf)  # masih di antrean: tetap 409
    assert again.status_code == 409 and again.json()["detail"]["status"] == "antre"
    client.app.state.workers.run_until_empty()
    calls = ScriptedClient.calls
    second = post(client, pdf, sumber="folder")
    assert second.status_code == 409
    assert second.json()["detail"]["kandidat_id"] == 1
    assert ScriptedClient.calls == calls and len(repo.candidates) == 1


def test_failed_candidate_can_be_resubmitted(setup) -> None:
    client, repo, _, state = setup
    state.pipeline_timeout = 0
    pdf = make_pdf(CV)
    first = submit(client, pdf)
    assert first == {"kandidat_id": 1, "status": "gagal",
                     "alasan": "melebihi batas waktu pemrosesan"}  # fmt: skip
    client.app.state.notifications.drain()
    assert repo.steps[1][-1].langkah == "notifikasi_gagal"
    assert 1 not in repo.queue  # gagal permanen: berkas dihapus dari antrean
    state.pipeline_timeout = 60
    assert submit(client, pdf)["status"] == "selesai" and len(repo.candidates) == 1


@pytest.mark.parametrize(
    ("form", "pdf", "code"),
    [
        ({"lowongan_id": "tidak_ada"}, True, 404),
        ({"sumber": "email"}, True, 422),
        ({}, False, 422),
    ],
)
def test_ingest_rejects_bad_input_without_queueing(setup, form, pdf, code) -> None:
    client, repo, *_ = setup
    content = make_pdf(CV) if pdf else b"bukan pdf"
    assert post(client, content, **form).status_code == code
    assert repo.candidates == {} and repo.queue == {}


def test_status_requires_api_key_and_known_candidate(setup) -> None:
    client, *_ = setup
    assert client.get("/kandidat/1/status").status_code == 401
    assert client.get("/kandidat/9/status", headers={"X-API-Key": KEY}).status_code == 404


def test_queue_survives_restart_and_stale_job_is_requeued(setup) -> None:
    """CV yang diambil worker lalu app mati: start berikutnya mengembalikannya ke antrean."""
    client, repo, _, state = setup
    post(client, make_pdf(CV))
    job = repo.claim_job("worker-mati")  # diambil, tetapi tidak pernah selesai
    assert job is not None and repo.candidates[1]["status"] == "sedang diproses"
    repo.advance(state.pipeline_timeout + 61)
    with TestClient(create_app(state)) as restarted:  # startup: recover_stale
        assert status(restarted, 1)["status"] == "antre"
        assert restarted.app.state.workers.run_until_empty() == 1
        assert status(restarted, 1)["status"] == "selesai"


def test_criteria_file_is_valid_json() -> None:
    raw = json.loads(Path("criteria/junior_architect.json").read_text(encoding="utf-8"))
    assert Criteria.model_validate(raw).lowongan


def test_cv_without_detectable_name_gets_flag(setup) -> None:
    client, *_ = setup
    text = "PROFILE\nrina.k@gmail.com\n" + "Drafter yang membuat gambar kerja di PT Rekaan.\n" * 8
    assert "nama tidak terdeteksi" in submit(client, make_pdf(text))["tanda"]


def test_ocr_pages_get_flag_and_trace_note(setup) -> None:
    client, repo, _, state = setup
    lines = ["Rina Kartika", *["Drafter di PT Rekaan, membuat gambar kerja."] * 8]
    state.ocr = lambda page, page_no: [
        Block(72, 72 + i * 14, 500, 84 + i * 14, text, page_no) for i, text in enumerate(lines)
    ]
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 50, 50), False)
    pix.clear_with(200)
    with pymupdf.open() as doc:
        doc.new_page().insert_image(pymupdf.Rect(50, 50, 300, 300), pixmap=pix)
        pdf = doc.tobytes()
    assert "dibaca lewat OCR, perlu dicek (halaman 1)" in submit(client, pdf)["tanda"]
