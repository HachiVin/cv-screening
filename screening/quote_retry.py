"""Coba ulang kutipan yang tidak ditemukan di CV (PRD 5.2, sejak versi penilaian v2.2).

Untuk SETIAP item penilaian yang kutipannya tidak ditemukan (kompetensi bernilai > 0,
atau label pekerjaan), LLM diminta SEKALI lagi, hanya untuk item itu: kutipan lama
yang gagal dan bagian CV yang relevan dikirim, lalu LLM diminta menyalin PERSIS dari
teks. Nilai dan label TIDAK boleh berubah; yang diulang hanya kutipannya.

Kutipan baru diperiksa kode dengan aturan yang sama (`quote_in_text`): tanpa
pencocokan longgar. Ditemukan -> diterima; tidak -> nilai kompetensi tetap 0.
Hasil percobaan ulang disimpan di cache penilaian, sehingga run berikutnya tidak
memanggil LLM lagi untuk item yang sama.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from pydantic import ValidationError

from screening.extract import (
    CallLog,
    DeadlineExceededError,
    ExtractionError,
    LlmClient,
    QuotaExceededError,
    call_validated,
    normalize,
    quote_in_text,
)
from screening.schema import Assessment, Criteria, QuoteAnswer

RETRY_PROMPT_VERSION = "kutipan-ulang-v1"
COMPETENCY, LABEL = "kompetensi", "label"
WINDOW_LINES = 3  # baris di sekitar baris paling mirip yang ikut dikirim
MAX_SECTION_CHARS = 2500

SYSTEM_PROMPT = """Kamu menyalin kutipan bukti dari teks CV. Sebelumnya kamu memberi kutipan
untuk penilaian di bawah, tetapi kutipan itu TIDAK ditemukan persis di teks CV.

Tugas: salin ulang PERSIS, karakter demi karakter, satu potongan pendek (maks. 15 kata) dari
BAGIAN CV yang diberikan, yang menjadi bukti penilaian itu, dalam BAHASA ASLINYA. Jangan
menerjemahkan, jangan meringkas, jangan mengubah bentuk kata (mis. "ensuring" tetap
"ensuring"), jangan menambah atau menghilangkan kata, jangan menggabungkan dua kalimat.
Jangan mengubah nilai atau label. Bila tidak ada teks yang mendukung, isi null.
Keluarkan hanya JSON: {"kutipan": "str|null"}
"""


@dataclass
class QuoteRetry:
    """Satu percobaan ulang kutipan."""

    jenis: str  # "kompetensi" | "label"
    item: str  # id kompetensi, atau index pekerjaan sebagai teks
    kutipan_lama: str | None
    kutipan_baru: str | None
    ditemukan: bool
    calls: list[CallLog] = field(default_factory=list)
    prompt_version: str = RETRY_PROMPT_VERSION
    error: str | None = None  # mis. kuota habis; tidak disimpan di cache
    from_cache: bool = False

    @property
    def tokens(self) -> int:
        """Token semua panggilan percobaan ulang ini."""
        return sum(c.prompt_tokens + c.completion_tokens for c in self.calls)


@dataclass(frozen=True)
class FailedItem:
    """Item penilaian yang kutipannya tidak ditemukan."""

    jenis: str
    item: str
    kutipan: str | None
    keterangan: str  # apa yang dinilai, untuk prompt


def failed_items(answer: Assessment, normalized_text: str, criteria: Criteria) -> list[FailedItem]:
    """Kompetensi bernilai > 0 dan label pekerjaan yang kutipannya tidak ada di CV."""
    names = {k.id: k.nama for k in criteria.kompetensi}
    out = [
        FailedItem(COMPETENCY, c.id, c.kutipan,
                   f"kompetensi '{names.get(c.id, c.id)}' bernilai {c.nilai}: {c.alasan}")
        for c in answer.kompetensi
        if c.nilai > 0 and not quote_in_text(c.kutipan, normalized_text)
    ]  # fmt: skip
    out += [
        FailedItem(LABEL, str(p.index), p.kutipan,
                   f"pekerjaan #{p.index} berlabel '{p.label}': {p.alasan}")
        for p in answer.pekerjaan
        if not quote_in_text(p.kutipan, normalized_text)
    ]  # fmt: skip
    return out


_WORD = re.compile(r"[^\W_]{3,}")


def relevant_section(masked_text: str, quote: str | None) -> str:
    """Baris CV yang paling banyak berbagi kata dengan kutipan gagal, +/- WINDOW_LINES."""
    lines = masked_text.split("\n")
    wanted = set(_WORD.findall(normalize(quote or "")))
    scores = [len(wanted & set(_WORD.findall(normalize(line)))) for line in lines]
    best = max(range(len(lines)), key=lambda i: scores[i]) if lines else 0
    start, end = max(0, best - WINDOW_LINES), best + WINDOW_LINES + 1
    return "\n".join(lines[start:end])[:MAX_SECTION_CHARS]


def build_messages(item: FailedItem, masked_text: str) -> list[dict[str, str]]:
    """Pesan untuk satu item: penilaian, kutipan gagal, dan bagian CV yang relevan."""
    user = (
        f"Penilaian: {item.keterangan}\n"
        f"Kutipan sebelumnya (TIDAK ditemukan persis di CV): {item.kutipan!r}\n\n"
        f"Bagian CV yang relevan:\n{relevant_section(masked_text, item.kutipan)}"
    )
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]


def _parse(content: str) -> QuoteAnswer:
    try:
        return QuoteAnswer.model_validate_json(content)
    except ValidationError as exc:
        raise ValueError(f"- kutipan: {exc.errors()[0]['msg']}") from exc


def retry_one(client: LlmClient, item: FailedItem, masked_text: str) -> QuoteRetry:
    """Satu panggilan untuk satu item. Kegagalan LLM tidak menggagalkan penilaian."""
    try:
        answer, _, calls = call_validated(client, build_messages(item, masked_text), _parse)
    except (QuotaExceededError, DeadlineExceededError, ExtractionError) as exc:
        return QuoteRetry(item.jenis, item.item, item.kutipan, None, False,
                          error=f"{type(exc).__name__}: {exc}"[:300])  # fmt: skip
    found = quote_in_text(answer.kutipan, normalize(masked_text))
    return QuoteRetry(item.jenis, item.item, item.kutipan, answer.kutipan, found, calls)


def run_retries(
    answer: Assessment, masked_text: str, criteria: Criteria,
    client_factory: Callable[[], LlmClient], cached: list[QuoteRetry] | None = None,
) -> list[QuoteRetry]:  # fmt: skip
    """Percobaan ulang untuk semua item yang gagal. Item yang sudah ada di cache (jenis,
    item, kutipan lama, dan versi prompt sama) tidak memanggil LLM lagi."""
    known = {(r.jenis, r.item, r.kutipan_lama): r for r in cached or []
             if r.prompt_version == RETRY_PROMPT_VERSION and r.error is None}  # fmt: skip
    client: LlmClient | None = None
    out: list[QuoteRetry] = []
    for item in failed_items(answer, normalize(masked_text), criteria):
        hit = known.get((item.jenis, item.item, item.kutipan))
        if hit is not None:
            out.append(replace(hit, from_cache=True))
            continue
        client = client or client_factory()
        out.append(retry_one(client, item, masked_text))
    return out


def apply_retries(answer: Assessment, retries: list[QuoteRetry]) -> Assessment:
    """Jawaban dengan kutipan pengganti untuk item yang berhasil. Nilai tidak berubah."""
    accepted = {(r.jenis, r.item): r.kutipan_baru for r in retries if r.ditemukan}
    if not accepted:
        return answer
    comps = [c.model_copy(update={"kutipan": accepted[(COMPETENCY, c.id)]})
             if (COMPETENCY, c.id) in accepted else c for c in answer.kompetensi]  # fmt: skip
    jobs = [p.model_copy(update={"kutipan": accepted[(LABEL, str(p.index))]})
            if (LABEL, str(p.index)) in accepted else p for p in answer.pekerjaan]  # fmt: skip
    return Assessment(pekerjaan=jobs, kompetensi=comps)


def retry_status(retries: list[QuoteRetry], jenis: str, item: str) -> str | None:
    """'berhasil' / 'gagal' untuk satu item, atau None bila tidak diulang."""
    for r in retries:
        if (r.jenis, r.item) == (jenis, item):
            return "berhasil" if r.ditemukan else "gagal"
    return None


def to_cache(retries: list[QuoteRetry]) -> list[dict]:
    """Bentuk JSON untuk cache. Percobaan yang error (mis. 429) tidak disimpan."""
    from dataclasses import asdict

    return [
        {k: v for k, v in asdict(r).items() if k != "from_cache"}
        for r in retries
        if r.error is None
    ]


def from_cache(raw: list[dict] | None) -> list[QuoteRetry]:
    """Kebalikan `to_cache`."""
    return [
        QuoteRetry(**{**r, "calls": [CallLog(**c) for c in r.get("calls", [])]}) for r in raw or []
    ]
