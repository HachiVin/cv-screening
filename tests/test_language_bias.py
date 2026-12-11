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
