"""Test penilaian LLM (label + rubrik) dengan respons palsu."""

import json
from dataclasses import replace

import pytest

from screening.assess import assess_cv, assess_with_cache
from screening.extract import ExtractionError, LlmResponse, PiiLeakError
from screening.pii import mask_pii
from screening.schema import CvExtraction, load_criteria

CRITERIA = load_criteria("criteria/junior_architect.json")
IDS = [k.id for k in CRITERIA.kompetensi]

CV = """Rina Kartika
rina@gmail.com
PENGALAMAN
Site Architect di PT Bangun
Jan 2022 - Saat ini
Creating shop drawings and supervising construction on site.
Drafter di Studio Satu
2020 - 2021
KEAHLIAN
AutoCAD, SketchUp
"""

EXTRACTION = CvExtraction.model_validate(
    {
        "education": [],
        "experiences": [
            {
                "jabatan": "Site Architect", "perusahaan": "PT Bangun", "jenis": "tidak_diketahui",
                "mulai": "2022-01", "selesai": "present",
                "deskripsi": "Creating shop drawings and supervising construction on site.",
                "kutipan": "Site Architect di PT Bangun",
            },
            {
                "jabatan": "Drafter", "perusahaan": "Studio Satu", "jenis": "tidak_diketahui",
                "mulai": "2020", "selesai": "2021", "deskripsi": None,
                "kutipan": "Drafter di Studio Satu",
            },
        ],
        "tools": ["AutoCAD", "SketchUp"],
    }
)  # fmt: skip


def answer(**changes) -> str:
    competencies = [{"id": i, "nilai": 0, "alasan": "tidak ada", "kutipan": None} for i in IDS]
    competencies[0] = {
        "id": "gambar_teknis", "nilai": 2, "alasan": "contoh kerja",
        "kutipan": "Creating shop drawings",
    }  # fmt: skip
    body = {
        "pekerjaan": [
            {"index": 0, "label": "relevan", "alasan": "supervisi",
             "kutipan": "supervising construction"},
            {"index": 1, "label": "sebagian", "alasan": "dari jabatan", "kutipan": "Drafter"},
        ],
        "kompetensi": competencies,
    }  # fmt: skip
    body.update(changes)
    return json.dumps(body)


class FakeClient:
    def __init__(self, *contents: str) -> None:
        self.contents = list(contents)
        self.received: list[list[dict[str, str]]] = []

    def complete(self, messages: list[dict[str, str]]) -> LlmResponse:
        self.received.append(messages)
        return LlmResponse(self.contents[len(self.received) - 1], "fake", 10, 10)


@pytest.fixture
def masked():
    return mask_pii(CV)


def test_labels_and_scores(masked) -> None:
    result = assess_cv(masked, EXTRACTION, CRITERIA, FakeClient(answer()))
    assert [x.label for x in result.labels] == ["relevan", "sebagian"]
    scores = {c.id: c.nilai for c in result.competencies}
    assert scores["gambar_teknis"] == 2
    assert any("relevansi dari jabatan saja" in f for f in result.flags)


def test_quote_not_found_cancels_competency(masked) -> None:
    comps = json.loads(answer())["kompetensi"]
    comps[0]["kutipan"] = "Led a team of 20 architects"
    client = FakeClient(answer(kompetensi=comps), '{"kutipan": null}')  # coba ulang: null
    result = assess_cv(masked, EXTRACTION, CRITERIA, client)
    first = result.competencies[0]
    assert (first.nilai_llm, first.nilai, first.dibatalkan) == (2, 0, True)
    assert first.kutipan_ulang == "gagal"
    assert any("tidak ditemukan" in f and "gambar_teknis" in f for f in result.flags)


# ---------------------------------------------------------------- coba ulang kutipan (v2.2)


def test_retry_accepts_exact_quote_and_sends_only_failed_item(masked) -> None:
    comps = json.loads(answer())["kompetensi"]
    comps[0]["kutipan"] = "created shop drawing"  # bentuk kata diubah: tidak ditemukan
    client = FakeClient(answer(kompetensi=comps), '{"kutipan": "creating shop drawings"}')
    result = assess_cv(masked, EXTRACTION, CRITERIA, client)
    first = result.competencies[0]
    assert (first.nilai, first.dibatalkan, first.kutipan_ulang) == (2, False, "berhasil")
    assert first.kutipan == "creating shop drawings"
    assert result.answer.kompetensi[0].kutipan == "created shop drawing"  # jawaban asli tetap
    assert len(client.received) == 2  # satu penilaian + satu coba ulang
    retry_prompt = client.received[1][1]["content"]
    assert "created shop drawing" in retry_prompt and "gambar" in retry_prompt.lower()
    assert "rina" not in json.dumps(client.received[1]).lower()  # tetap tersamar
    assert [r.ditemukan for r in result.retries] == [True] and result.retry_tokens == 20


def test_retry_has_no_fuzzy_matching(masked) -> None:
    comps = json.loads(answer())["kompetensi"]
    comps[0]["kutipan"] = "created shop drawing"
    client = FakeClient(answer(kompetensi=comps), '{"kutipan": "created shop drawings"}')
    first = assess_cv(masked, EXTRACTION, CRITERIA, client).competencies[0]
    assert (first.nilai, first.dibatalkan, first.kutipan_ulang) == (0, True, "gagal")


def test_retry_quota_error_keeps_zero_and_is_not_fatal(masked) -> None:
    from screening.extract import QuotaExceededError

    class QuotaOnRetry(FakeClient):
        def complete(self, messages):
            if self.received:
                raise QuotaExceededError("kuota habis", retry_after=5)
            return super().complete(messages)

    comps = json.loads(answer())["kompetensi"]
    comps[0]["kutipan"] = "created shop drawing"
    result = assess_cv(masked, EXTRACTION, CRITERIA, QuotaOnRetry(answer(kompetensi=comps)))
    assert result.competencies[0].nilai == 0
    assert result.retries[0].error and not result.retries[0].ditemukan


def test_retry_result_is_cached_and_reused_without_llm(masked, tmp_path) -> None:
    from screening.assess import assess_with_cache

    comps = json.loads(answer())["kompetensi"]
    comps[0]["kutipan"] = "created shop drawing"
    path = tmp_path / "cv.json"
    first = assess_with_cache(masked, EXTRACTION, CRITERIA, path, lambda: FakeClient(
        answer(kompetensi=comps), '{"kutipan": "creating shop drawings"}'))  # fmt: skip
    assert first.competencies[0].nilai == 2

    def no_llm():
        raise AssertionError("LLM tidak boleh dipanggil")

    again = assess_with_cache(masked, EXTRACTION, CRITERIA, path, no_llm)
    assert again.from_cache and again.competencies[0].nilai == 2
    assert again.retries[0].from_cache and again.retry_tokens == 0


def test_quote_matched_after_space_and_case_normalization(masked) -> None:
    comps = json.loads(answer())["kompetensi"]
    comps[0]["kutipan"] = "creating   SHOP drawings"
    result = assess_cv(masked, EXTRACTION, CRITERIA, FakeClient(answer(kompetensi=comps)))
    assert result.competencies[0].nilai == 2


def test_missing_job_or_competency_is_retried(masked) -> None:
    incomplete = answer(pekerjaan=json.loads(answer())["pekerjaan"][:1])
    client = FakeClient(incomplete, answer())
    result = assess_cv(masked, EXTRACTION, CRITERIA, client)
    assert len(result.calls) == 2
    assert "index 0..1" in client.received[1][-1]["content"]


def test_positive_score_without_quote_is_invalid(masked) -> None:
    comps = json.loads(answer())["kompetensi"]
    comps[0]["kutipan"] = None
    bad = answer(kompetensi=comps)
    with pytest.raises(ExtractionError):
        assess_cv(masked, EXTRACTION, CRITERIA, FakeClient(bad, bad, bad))


def test_no_personal_data_or_education_sent(masked) -> None:
    client = FakeClient(answer())
    assess_cv(masked, EXTRACTION, CRITERIA, client)
    sent = json.dumps(client.received[0])
    assert "rina" not in sent.lower()
    assert "education" not in client.received[0][1]["content"]


def test_rejects_extraction_containing_name(masked) -> None:
    leaked = EXTRACTION.model_copy(deep=True)
    leaked.experiences[0].deskripsi = "Proyek bersama Rina Kartika"
    client = FakeClient(answer())
    with pytest.raises(PiiLeakError):
        assess_cv(masked, leaked, CRITERIA, client)
    assert client.received == []


def test_cache(masked, tmp_path) -> None:
    clients: list[FakeClient] = []

    def factory() -> FakeClient:
        clients.append(FakeClient(answer()))
        return clients[-1]

    path = tmp_path / "a.json"
    first = assess_with_cache(masked, EXTRACTION, CRITERIA, path, factory)
    second = assess_with_cache(masked, EXTRACTION, CRITERIA, path, factory)
    assert second.from_cache and second.competencies == first.competencies
    changed = replace(masked, masked_text=masked.masked_text + "\nTambahan")
    assert not assess_with_cache(changed, EXTRACTION, CRITERIA, path, factory).from_cache
    assert len(clients) == 2


def test_quote_with_trailing_period_and_ellipsis_is_accepted(masked) -> None:
    comps = json.loads(answer())["kompetensi"]
    comps[0]["kutipan"] = "...Creating shop drawings and supervising construction."
    result = assess_cv(masked, EXTRACTION, CRITERIA, FakeClient(answer(kompetensi=comps)))
    assert (result.competencies[0].nilai, result.competencies[0].dibatalkan) == (2, False)


def test_cached_answer_is_rechecked_with_current_rules(masked, tmp_path) -> None:
    comps = json.loads(answer())["kompetensi"]
    comps[0]["kutipan"] = "Led a team of 20 architects"
    path = tmp_path / "a.json"
    first = assess_with_cache(
        masked, EXTRACTION, CRITERIA, path,
        lambda: FakeClient(answer(kompetensi=comps), '{"kutipan": null}'),
    )  # fmt: skip
    assert first.competencies[0].dibatalkan
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["answer"]["kompetensi"][0]["kutipan"] = "Creating shop drawings."
    path.write_text(json.dumps(raw), encoding="utf-8")
    again = assess_with_cache(masked, EXTRACTION, CRITERIA, path, lambda: FakeClient())
    assert again.from_cache and again.competencies[0].nilai == 2


def test_cache_key_ignores_scoring_only_criteria() -> None:
    """Mengubah aturan hitung (mis. faktor bukti tools) tidak boleh memicu panggilan LLM."""
    from screening.assess import input_hash

    payload = {"pengalaman": []}
    changed = CRITERIA.model_copy(update={"tools_faktor_bukti": {"pengalaman": 1.0, "skill": 0.1}})
    assert input_hash(payload, changed, "teks") == input_hash(payload, CRITERIA, "teks")
    renamed = CRITERIA.model_copy(update={"lowongan": "Senior Architect"})  # masuk prompt
    assert input_hash(payload, renamed, "teks") != input_hash(payload, CRITERIA, "teks")


def test_prompt_v4_requires_verbatim_quotes_in_original_language(tmp_path) -> None:
    """Prompt v4: kutipan persis dalam bahasa asli; cache versi lama tidak terpakai."""
    import json as _json

    from screening import extract
    from screening.assess import PROMPT_VERSION, SYSTEM_PROMPT, load_cached

    assert PROMPT_VERSION == "assess-v4" and extract.PROMPT_VERSION == "extract-v3"
    rule = " ".join(SYSTEM_PROMPT.split())
    for phrase in ("salin PERSIS", "BAHASA ASLINYA", "Jangan menerjemahkan", "jangan meringkas",
                   "jangan menghilangkan atau menambah kata"):  # fmt: skip
        assert phrase in rule
    old = tmp_path / "cv.json"
    old.write_text(_json.dumps({"input_sha256": "x", "prompt_version": "assess-v1"}), "utf-8")
    assert load_cached(old, "x") is None
