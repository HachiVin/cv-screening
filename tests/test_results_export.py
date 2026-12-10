"""Ekspor hasil evaluasi: hanya angka dan status, tanpa data pribadi."""

from __future__ import annotations

import json

from screening.results_export import export, sample_number


def row(nama_file: str) -> dict:
    return {
        "nama_file": nama_file, "total": 64.0, "kategori": "Perlu ditinjau",
        "komponen": {"pengalaman": 65.625, "tools": 60.0},
        "gerbang": {"pengalaman": {"status": "Perlu ditinjau", "alasan": "Drafter di PT Rekaan"}},
        "bulan": {"relevan": 0, "sebagian": 63, "tidak": 0, "total": 63, "efektif": 31.5,
                  "notes": ["#0 Drafter: hanya tahun yang tertulis"]},
        "versi_penilaian": "v1", "prompt_penilaian": "assess-v1",
        "prompt_ekstraksi": "extract-v3",
    }  # fmt: skip


def test_export_keeps_numbers_only_and_skips_other_files() -> None:
    out = export([row("CV Sample 2.pdf"), row("Rina Kartika CV.pdf"), row("cv sample 1.docx")])
    assert [x["kandidat"] for x in out] == [1, 2]
    assert out[1]["komponen"] == {"pengalaman": 65.62, "tools": 60.0}
    assert out[1]["gerbang"] == {"pengalaman": "Perlu ditinjau"}
    assert out[1]["bulan"] == {"relevan": 0, "sebagian": 63, "tidak": 0, "total": 63,
                               "efektif": 31.5}  # fmt: skip
    text = json.dumps(out)
    for private in ("Rina", "Drafter", "PT Rekaan", "CV Sample", "notes", "alasan"):
        assert private not in text


def test_sample_number() -> None:
    assert sample_number("CV Sample 5.pdf") == 5
    assert sample_number("CV Sample 5 Rina.pdf") is None and sample_number(None) is None
