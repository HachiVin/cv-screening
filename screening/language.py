"""Deteksi bahasa CV oleh kode (langdetect, seed tetap) dari teks yang SUDAH disamarkan.

Hanya untuk audit (halaman /audit): tidak memengaruhi gerbang, skor, maupun kategori.
Penanda penyamaran ([NAMA], [EMAIL], ...) dibuang dulu supaya tidak ikut dihitung.
"""

from __future__ import annotations

import re
from typing import Protocol

UNKNOWN = "tidak_diketahui"
LANGUAGE_NAMES = {"id": "Indonesia", "en": "Inggris", UNKNOWN: "Tidak diketahui"}
_PLACEHOLDER_RE = re.compile(r"\[[A-Z_]+\]")
_WORD_RE = re.compile(r"[^\W\d_]{2,}")
MIN_WORDS = 20  # teks lebih pendek dari ini tidak cukup untuk dideteksi


def detect_language(masked_text: str) -> str:
    """Kode bahasa ISO 639-1 (mis. 'id', 'en'), atau 'tidak_diketahui'. Hasilnya tetap
    untuk teks yang sama (seed langdetect diset setiap pemanggilan)."""
    from langdetect import DetectorFactory, LangDetectException, detect

    text = _PLACEHOLDER_RE.sub(" ", masked_text or "")
    if len(_WORD_RE.findall(text)) < MIN_WORDS:
        return UNKNOWN
    DetectorFactory.seed = 0
    try:
        return detect(text)
    except LangDetectException:
        return UNKNOWN


class LanguageStore(Protocol):
    """Bagian repositori yang dipakai pengisian ulang (screening.db.Repository)."""

    def candidates_without_language(self) -> list[tuple[int, str]]: ...
    def set_language(self, kandidat_id: int, bahasa: str) -> None: ...


def backfill_languages(repo: LanguageStore) -> int:
    """Isi bahasa CV kandidat lama dari teks tersamar yang tersimpan, tanpa LLM.
    Hanya baris yang masih kosong; aman dijalankan berulang. Kembalikan jumlah baris."""
    rows = repo.candidates_without_language()
    for kandidat_id, text in rows:
        repo.set_language(kandidat_id, detect_language(text))
    return len(rows)


def language_name(code: str | None) -> str:
    """Nama bahasa untuk tampilan; kode lain ditampilkan apa adanya."""
    if code is None:
        return LANGUAGE_NAMES[UNKNOWN]
    return LANGUAGE_NAMES.get(code, code)
