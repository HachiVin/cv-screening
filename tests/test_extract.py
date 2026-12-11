"""Test ekstraksi tanpa memanggil LLM sungguhan (respons palsu)."""

import json
from dataclasses import replace
from datetime import date
from pathlib import Path

import httpx2
import openai
import pytest
from pydantic import ValidationError

from screening import extract
from screening.extract import (
    ExtractionError,
    GroqClient,
    LlmResponse,
    PiiLeakError,
    QuotaExceededError,
    extract_cv,
    extract_with_cache,
)
from screening.pii import mask_pii
from screening.schema import CvExtraction, Experience

CV = """Rina Kartika
rina@gmail.com | +62 812-3456-7890
PENGALAMAN
Drafter di PT Contoh Jaya
Okt 2021 - Saat ini
Menggambar detail konstruksi.
PENDIDIKAN
Sarjana Arsitektur, Universitas Contoh (2016 - 2020)
"""

VALID = {
    "education": [
        {
            "jenjang": "S1",
            "jurusan": "Arsitektur",
            "institusi": "Universitas Contoh",
            "tahun_mulai": 2016,
            "tahun_selesai": 2020,
            "status": "lulus",
            "kutipan": "Sarjana Arsitektur, Universitas Contoh",
        }
    ],
    "experiences": [
        {
            "jabatan": "Drafter",
            "perusahaan": "PT Contoh Jaya",
            "jenis": "tidak_diketahui",
            "mulai": "2021-10",
            "selesai": "present",
            "deskripsi": "Menggambar detail konstruksi.",
            "kutipan": "Drafter di PT Contoh Jaya",
        }
    ],
    "tools": [],
    "skills_lain": [],
    "bahasa": [],
    "sertifikasi": [],
    "klaim_lama_pengalaman": None,
}


class FakeClient:
    """Klien palsu: mengembalikan jawaban berurutan dan mencatat pesan yang diterima."""

    def __init__(self, *contents: str, truncated: tuple[bool, ...] = ()) -> None:
        self.contents = list(contents)
        self.truncated = list(truncated) + [False] * len(contents)
        self.received: list[list[dict[str, str]]] = []

    def complete(self, messages: list[dict[str, str]]) -> LlmResponse:
        self.received.append(messages)
        index = len(self.received) - 1
        return LlmResponse(self.contents[index], "fake-model", 100, 50, self.truncated[index])


@pytest.fixture
def masked():
    return mask_pii(CV)


def run(masked, client):
    return extract_cv(masked, client, processed_on=date(2026, 12, 10))


# ---------------------------------------------------------------- schema


def test_schema_accepts_valid_and_derives_precision() -> None:
    data = CvExtraction.model_validate(VALID)
    exp = data.experiences[0]
    assert (exp.presisi_mulai, exp.presisi_selesai) == ("bulan", None)
    year_only = Experience.model_validate({**VALID["experiences"][0], "mulai": "2021"})
    assert year_only.presisi_mulai == "tahun"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("mulai", "Sep 2023"),  # belum dinormalisasi
        ("mulai", "present"),  # present hanya untuk tanggal selesai
        ("selesai", "2021-13"),  # bulan tidak valid
        ("jenis", "kontrak"),  # di luar pilihan
    ],
)
def test_schema_rejects_bad_experience(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        Experience.model_validate({**VALID["experiences"][0], field: value})


def test_schema_rejects_unknown_key_and_missing_quote() -> None:
    with pytest.raises(ValidationError):
        CvExtraction.model_validate({**VALID, "skor": 90})
    edu = {k: v for k, v in VALID["education"][0].items() if k != "kutipan"}
    with pytest.raises(ValidationError):
        CvExtraction.model_validate({**VALID, "education": [edu]})


def test_missing_optional_sections_default_to_empty() -> None:
    data = CvExtraction.model_validate({"education": [], "experiences": []})
    assert data.tools == [] and data.klaim_lama_pengalaman is None


# ---------------------------------------------------------------- retry


def test_valid_first_try(masked) -> None:
    client = FakeClient(json.dumps(VALID))
    result = run(masked, client)
    assert len(result.calls) == 1
    assert result.data.experiences[0].perusahaan == "PT Contoh Jaya"
    assert result.quote_failures == []
    assert result.total_tokens == 150


def test_retry_with_validation_error_then_success(masked) -> None:
    bad = {**VALID, "experiences": [{**VALID["experiences"][0], "mulai": "Okt 2021"}]}
    client = FakeClient("bukan json", json.dumps(bad), json.dumps(VALID))
    result = run(masked, client)
    assert len(result.calls) == 3
    assert [c.error is not None for c in result.calls] == [True, True, False]
    retry_prompt = client.received[2][-1]["content"]
    assert "experiences.0.mulai" in retry_prompt
    assert len(client.received[2]) == 3  # sistem + CV + pesan error, tanpa jawaban lama


def test_gives_up_after_two_retries(masked) -> None:
    client = FakeClient("{}x", "{}x", "{}x", json.dumps(VALID))
    with pytest.raises(ExtractionError):
        run(masked, client)
    assert len(client.received) == 3


def test_truncated_response_is_retried(masked) -> None:
    client = FakeClient(json.dumps(VALID), json.dumps(VALID), truncated=(True,))
    result = run(masked, client)
    assert len(result.calls) == 2
    assert "terpotong" in (result.calls[0].error or "")


def test_quote_not_in_cv_is_reported(masked) -> None:
    edu = {**VALID["education"][0], "kutipan": "Lulus cum laude dari kampus terbaik"}
    client = FakeClient(json.dumps({**VALID, "education": [edu]}))
    result = run(masked, client)
    assert result.quote_failures == ["Lulus cum laude dari kampus terbaik"]


# ---------------------------------------------------------------- penolakan PII


def test_rejects_text_with_unmasked_name(masked) -> None:
    leaked = replace(masked, masked_text=masked.masked_text + "\nDisusun oleh Rina Kartika")
    client = FakeClient(json.dumps(VALID))
    with pytest.raises(PiiLeakError) as err:
        run(leaked, client)
    assert client.received == []
    assert "Rina" not in str(err.value)  # pesan error tidak membocorkan nilainya


def test_rejects_raw_email_or_phone_even_if_not_recorded(masked) -> None:
    leaked = replace(masked, masked_text=masked.masked_text + "\nHubungi 0813 9999 8888")
    with pytest.raises(PiiLeakError):
        run(leaked, FakeClient(json.dumps(VALID)))


def test_masked_text_is_what_gets_sent(masked) -> None:
    client = FakeClient(json.dumps(VALID))
    run(masked, client)
    sent = json.dumps(client.received[0])
    assert "rina" not in sent.lower()
    assert "3456" not in sent


# ---------------------------------------------------------------- cache


def test_cache_reused_and_force_recalls(masked, tmp_path: Path) -> None:
    path = tmp_path / "cv.json"
    factories: list[FakeClient] = []

    def factory() -> FakeClient:
        factories.append(FakeClient(json.dumps(VALID)))
        return factories[-1]

    first = extract_with_cache(masked, path, factory)
    second = extract_with_cache(masked, path, factory)
    assert not first.from_cache and second.from_cache
    assert second.data == first.data
    assert len(factories) == 1
    extract_with_cache(masked, path, factory, force=True)
    assert len(factories) == 2
    changed = replace(masked, masked_text=masked.masked_text + "\nTambahan.")
    assert not extract_with_cache(changed, path, factory).from_cache


# ---------------------------------------------------------------- Groq 429 / JSON mode


def _rate_limit(retry_after: str) -> openai.RateLimitError:
    request = httpx2.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    response = httpx2.Response(429, headers={"retry-after": retry_after}, request=request)
    return openai.RateLimitError("rate limit", response=response, body=None)


def _groq_with(*outcomes, sleeps: list[float]) -> GroqClient:
    client = GroqClient("kunci-palsu", "model-palsu", sleep=sleeps.append)
    queue = list(outcomes)

    def fake_create(messages, waited):
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return replace(item, waited_seconds=waited)

    client._create = fake_create  # type: ignore[method-assign]
    return client


def test_groq_waits_on_429_then_succeeds() -> None:
    sleeps: list[float] = []
    ok = LlmResponse("{}", "model-palsu", 1, 1)
    client = _groq_with(_rate_limit("7"), ok, sleeps=sleeps)
    response = client.complete([])
    assert sleeps == [7.0]
    assert response.waited_seconds == 7.0


def test_groq_long_wait_raises_clear_error() -> None:
    client = _groq_with(_rate_limit("3600"), sleeps=[])
    with pytest.raises(QuotaExceededError, match="Kuota Groq"):
        client.complete([])


def test_groq_for_worker_raises_429_at_once_with_retry_after() -> None:
    sleeps: list[float] = []
    client = _groq_with(_rate_limit("12"), sleeps=sleeps)
    client._retries = 0  # seperti di worker antrean: tidak menunggu di sini
    with pytest.raises(QuotaExceededError) as info:
        client.complete([])
    assert sleeps == [] and info.value.retry_after == 12.0


def test_failed_generation_is_read_from_groq_error() -> None:
    class Fake(Exception):
        body = {"error": {"code": "json_validate_failed", "failed_generation": "{rusak"}}

    assert extract.failed_generation(Fake()) == "{rusak"
    assert extract.failed_generation(Exception()) is None


# ---------------------------------------------------------------- kutipan


@pytest.mark.parametrize(
    "quote",
    [
        "increase in sales.",  # titik di akhir
        "increase in sales;",
        "increase in sales!?",
        "...increase in sales",  # elipsis di awal
        "… increase in sales …",  # elipsis unicode di awal dan akhir
        "increase in sales...",
        "Increase   IN sales.",  # spasi dan huruf (aturan lama, tetap berlaku)
    ],
)
def test_quote_edge_punctuation_and_ellipsis_ignored(quote: str) -> None:
    text = extract.normalize("Resulting in a significant increase in sales and client engagement.")
    assert extract.quote_in_text(quote, text)


@pytest.mark.parametrize(
    "quote",
    [
        "increase in revenue.",  # isi berbeda
        "increase ... sales",  # elipsis di tengah tidak dilonggarkan
        "increase, in sales",  # tanda baca di tengah tidak dibuang
        "a significant increase in sales and client engagement, too",
        "...",  # hanya elipsis
        "",
    ],
)
def test_quote_middle_not_loosened(quote: str) -> None:
    text = extract.normalize("Resulting in a significant increase in sales and client engagement.")
    assert not extract.quote_in_text(quote, text)
