"""Test uji bias bahasa (screening/language_bias.py) dengan data rekaan, tanpa Groq."""

from __future__ import annotations

import json
from pathlib import Path

from screening.extract import normalize
from screening.language_bias import build_pdf, differences, summarize_run
from screening.pdf_reader import read_pdf

BLOCKS = [
    {"jenis": "teks", "en": "Zarqa Rekaan", "id": "Zarqa Rekaan"},
    {"jenis": "judul", "en": "Work Experience", "id": "Pengalaman Kerja"},
    {"jenis": "teks", "en": "Drafter at PT Rekaan, efficient workflow with AutoCAD " * 6,
     "id": "Drafter di PT Rekaan, alur kerja efisien dengan AutoCAD " * 6},
]  # fmt: skip


def test_pdf_template_reads_back_exactly_without_ligatures(tmp_path: Path) -> None:
    for lang in ("en", "id"):
        out = tmp_path / f"{lang}.pdf"
        build_pdf(BLOCKS, lang, out)
        text = read_pdf(out).text
        assert "ﬁ" not in text and "ﬃ" not in text  # ligatur akan mengubah kutipan
        assert normalize(text) == normalize(" ".join(b[lang] for b in BLOCKS))
        assert "Pengalaman Kerja" in text.split("\n") or lang == "en"


def run(competencies: dict[str, int], cancelled: tuple[str, ...] = ()) -> dict:
    months = {"relevan": 30, "sebagian": 6, "tidak": 0, "total": 36}
    return {
        "teks_tersamar": "teks", "kutipan_ekstraksi_gagal": [], "tanda_penilaian": [],
        "ekstraksi": {"experiences": [{"jabatan": "Drafter", "perusahaan": "PT Rekaan"}],
                      "education": [{"jenjang": "S1", "status": "lulus", "institusi": "X"}]},
        "label": [{"index": 0, "label": "relevan", "kutipan": "Drafter di PT Rekaan"}],
        "kompetensi": [{"id": k, "nilai": 0 if k in cancelled else v, "dibatalkan": k in cancelled,
                        "kutipan": "kutipan rahasia"} for k, v in competencies.items()],
        "skor": {"months": months, "effective_months": 33.0, "major": {"kelas": "sesuai_penuh"},
                 "tools": ["AutoCAD"], "tool_evidence": {"AutoCAD": "pengalaman"},
                 "components": {"kompetensi": sum(competencies.values()) * 10.0},
                 "gates": {"pengalaman": {"status": "Lolos"}}, "total": 80.0,
                 "category": "Shortlist"},
        "token": 100,
    }  # fmt: skip


def test_summary_has_no_quotes_titles_or_companies() -> None:
    summary = json.dumps(summarize_run(run({"gambar_teknis": 2}), "teks lain"))
    for secret in ("kutipan rahasia", "Drafter", "PT Rekaan", '"X"'):
        assert secret not in summary


def test_difference_beyond_measured_variation_and_its_source() -> None:
    en = summarize_run(run({"gambar_teknis": 2, "building_code": 2}, ("building_code",)), "x")
    idn = summarize_run(run({"gambar_teknis": 2, "building_code": 2}), "x")
    en["total"], idn["total"] = 80.0, 85.0
    diff = differences(en, idn)
    assert diff["selisih_total_id_minus_en"] == 5.0 and diff["lebih_besar_dari_variasi"]
    assert diff["sumber_selisih"] == [
        "building_code: en 0, id 2 (kutipan ditolak pemeriksaan kode di versi en)"
    ]
    idn["total"] = 82.5  # tepat 2,5: masih dalam variasi terukur
    assert not differences(en, idn)["lebih_besar_dari_variasi"]


def test_stored_result_retry_rescores_once_and_keeps_v2_1() -> None:
    from screening.extract import LlmResponse
    from screening.language_bias import apply_quote_retries
    from screening.schema import load_criteria

    criteria = load_criteria("criteria/junior_architect.json")
    text = "Zarqa Rekaan\nWork Experience\nLed site supervision, ensuring the project met codes."
    ids = [k.id for k in criteria.kompetensi]
    run_v21 = {
        "teks_tersamar": text, "tanggal": "2026-12-11", "token": 100,
        "ekstraksi": {"education": [], "tools": [], "skills_lain": [], "bahasa": [],
                      "sertifikasi": [], "klaim_lama_pengalaman": None,
                      "experiences": [{"jabatan": "Architect", "perusahaan": None,
                                       "jenis": "penuh_waktu", "mulai": "2020-01",
                                       "selesai": "2023-12", "deskripsi": "Led site supervision",
                                       "kutipan": "Led site supervision",
                                       "presisi_mulai": "bulan", "presisi_selesai": "bulan"}]},
        "label": [{"index": 0, "label": "relevan", "alasan": "a",
                   "kutipan": "Led site supervision"}],
        "kompetensi": [{"id": i, "nilai_llm": 2 if i == ids[-1] else 0, "nilai": 0,
                        "alasan": "a", "dibatalkan": i == ids[-1],
                        "kutipan": "ensured the project met codes" if i == ids[-1] else None}
                       for i in ids],
        "skor": {"total": 70.0, "category": "Shortlist"},
    }  # fmt: skip

    class Fake:
        calls = 0

        def complete(self, messages):
            Fake.calls += 1
            return LlmResponse('{"kutipan": "ensuring the project met codes"}', "m", 5, 5)

    updated, tokens = apply_quote_retries(run_v21, criteria, Fake)
    assert tokens == 10 and Fake.calls == 1 and updated["token"] == 110
    last = updated["kompetensi"][-1]
    assert (last["nilai"], last["kutipan_ulang"]) == (2, "berhasil")
    assert updated["skor_v2_1"]["total"] == 70.0
    again, more = apply_quote_retries(updated, criteria, Fake)  # dari cache: tanpa LLM
    assert more == 0 and Fake.calls == 1 and again["skor"] == updated["skor"]
