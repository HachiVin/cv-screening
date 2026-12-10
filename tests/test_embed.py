"""Test pemeriksaan silang embedding tanpa model sungguhan."""

import pytest

from screening.embed import cosine, job_similarities, job_text
from screening.schema import load_criteria
from tests.test_assess import EXTRACTION

CRITERIA = load_criteria("criteria/junior_architect.json")


class RecordingEmbedder:
    def __init__(self) -> None:
        self.texts: list[str] = []

    def encode(self, texts: list[str]) -> list[list[float]]:
        self.texts = texts
        return [[1.0, 0.0] if t.startswith("query:") else [1.0, 1.0] for t in texts]


def test_cosine() -> None:
    assert cosine([1, 0], [1, 0]) == pytest.approx(1.0)
    assert cosine([1, 0], [0, 1]) == pytest.approx(0.0)
    assert cosine([0, 0], [1, 0]) == 0.0


def test_job_text_falls_back_to_title() -> None:
    assert job_text("Drafter", None) == ("jabatan", "Drafter")
    assert job_text("Drafter", "Membuat gambar kerja") == (
        "deskripsi",
        "Drafter. Membuat gambar kerja",
    )


def test_job_similarities_uses_e5_prefixes() -> None:
    embedder = RecordingEmbedder()
    result = job_similarities(EXTRACTION, CRITERIA, embedder)
    duties = len(CRITERIA.tanggung_jawab)
    assert all(t.startswith("query: ") for t in embedder.texts[: duties + 1])
    assert all(t.startswith("passage: ") for t in embedder.texts[duties + 1 :])
    assert [r.sumber for r in result] == ["deskripsi", "jabatan"]
    assert result[0].maks == pytest.approx(0.7071, abs=1e-4)
    assert len(result[0].per_tanggung_jawab) == duties
