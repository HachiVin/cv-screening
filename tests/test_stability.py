"""Test ringkasan uji kestabilan (tanpa LLM)."""

import json
from datetime import date
from pathlib import Path

from screening.schema import CvExtraction, load_criteria
from screening.stability import _score_run, run_once

CRITERIA = load_criteria("criteria/junior_architect.json")
EXTRACTION = CvExtraction.model_validate(
    {
        "education": [],
        "experiences": [
            {
                "jabatan": "Architect", "perusahaan": None, "jenis": "freelance",
                "mulai": "2020-01", "selesai": "2022-12", "deskripsi": "x", "kutipan": "Architect",
            }
        ],
    }
)  # fmt: skip


def test_score_run_reads_saved_result(tmp_path: Path) -> None:
    path = tmp_path / "run1.json"
    path.write_text(
        json.dumps(
            {
                "labels": [{"index": 0, "label": "relevan"}],
                "competencies": [{"id": "gambar_teknis", "nilai": 2, "dibatalkan": False}],
                "total_tokens": 10,
            }
        ),
        encoding="utf-8",
    )
    row = _score_run(path, EXTRACTION, CRITERIA, date(2026, 12, 10), "")
    assert row["labels"] == ["relevan"] and row["kompetensi"] == [2]
    # 36 bulan relevan -> 75 x 0,45 = 33,75; kompetensi 2/10 -> 20 x 0,25 = 5; tools/pendidikan 0
    assert row["total"] == 38.8
    assert (
        _score_run(tmp_path / "tidak_ada.json", EXTRACTION, CRITERIA, date(2026, 12, 10), "")
        is None
    )


def test_existing_run_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "run1").mkdir()
    (tmp_path / "run1" / "cv.json").write_text("{}", encoding="utf-8")

    def factory():
        raise AssertionError("LLM tidak boleh dipanggil untuk run yang sudah ada")

    assert run_once(Path("cv.pdf"), 1, tmp_path, CRITERIA, factory)
