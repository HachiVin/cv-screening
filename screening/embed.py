"""Pemeriksaan silang label relevansi dengan embedding (PRD 6.2).

Model: intfloat/multilingual-e5-small. Konvensi e5: teks yang dicari diberi
prefix "query: ", dokumen diberi prefix "passage: ". Di sini tanggung jawab
lowongan adalah query, dan deskripsi tiap pekerjaan kandidat adalah passage.

Kemiripan dilaporkan dua cara:
- `maks`: kosinus tertinggi antara pekerjaan dan salah satu tanggung jawab;
- `gabungan`: kosinus pekerjaan terhadap gabungan semua tanggung jawab.

Modul ini hanya menghitung angka. Sesuai PRD 6.2, nilainya hanya informasi di
dashboard: tidak ada tanda dan tidak memengaruhi skor (diuji pada 5 CV: nilai
menumpuk di 0,80-0,87 dan tidak membedakan label).

PyTorch hanya dipakai di container Docker (Smart App Control di host memblokirnya),
jadi impornya ditunda sampai model benar-benar dimuat.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from screening.schema import Criteria, CvExtraction

MODEL_NAME = "intfloat/multilingual-e5-small"


class Embedder(Protocol):
    """Antarmuka minimal: ubah daftar teks (sudah berprefix) menjadi vektor."""

    def encode(self, texts: list[str]) -> list[list[float]]: ...


class E5Embedder:
    """Embedder sungguhan (sentence-transformers). Model dimuat saat pertama dipakai."""

    def __init__(self, model_name: str = MODEL_NAME) -> None:
        self._model_name = model_name
        self._model = None

    def encode(self, texts: list[str]) -> list[list[float]]:
        """Vektor ternormalisasi (panjang 1)."""
        if self._model is None:
            self._model = self._load()
        vectors = self._model.encode(texts, normalize_embeddings=True)
        return [list(map(float, v)) for v in vectors]

    def _load(self):
        """Muat dari cache lokal (volume HF) dulu; unduh hanya bila belum ada.

        Tanpa ini, setiap start memeriksa versi model ke Hugging Face Hub, dan
        pemeriksaan itu pernah menggantung startup app.
        """
        from sentence_transformers import SentenceTransformer

        try:
            return SentenceTransformer(self._model_name, device="cpu", local_files_only=True)
        except OSError:
            return SentenceTransformer(self._model_name, device="cpu")


@dataclass
class JobSimilarity:
    """Kemiripan satu pekerjaan dengan tanggung jawab lowongan."""

    index: int
    sumber: str  # "deskripsi" atau "jabatan" (bila deskripsi kosong)
    maks: float
    gabungan: float
    per_tanggung_jawab: list[float]


def embedding_available() -> bool:
    """Apakah sentence-transformers (dan torch) bisa diimpor di lingkungan ini?"""
    try:
        import sentence_transformers  # noqa: F401
    except Exception:  # ImportError, atau DLL diblokir di host
        return False
    return True


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Kemiripan kosinus."""
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


def job_text(jabatan: str | None, deskripsi: str | None) -> tuple[str, str]:
    """Teks pekerjaan untuk embedding: deskripsi bila ada, selain itu jabatan."""
    if deskripsi and deskripsi.strip():
        return "deskripsi", f"{jabatan or ''}. {deskripsi}".strip(". ")
    return "jabatan", jabatan or ""


def job_similarities(
    extraction: CvExtraction, criteria: Criteria, embedder: Embedder
) -> list[JobSimilarity]:
    """Kemiripan tiap pekerjaan dengan tanggung jawab lowongan."""
    if not extraction.experiences:
        return []
    duties = criteria.tanggung_jawab
    queries = [f"query: {d}" for d in duties] + ["query: " + " ".join(duties)]
    jobs = [job_text(e.jabatan, e.deskripsi) for e in extraction.experiences]
    passages = [f"passage: {text}" for _, text in jobs]
    vectors = embedder.encode(queries + passages)
    duty_vecs, combined_vec = vectors[: len(duties)], vectors[len(duties)]
    results: list[JobSimilarity] = []
    for i, ((source, _), vec) in enumerate(zip(jobs, vectors[len(queries) :], strict=True)):
        per_duty = [round(cosine(vec, d), 4) for d in duty_vecs]
        results.append(
            JobSimilarity(i, source, max(per_duty), round(cosine(vec, combined_vec), 4), per_duty)
        )
    return results
