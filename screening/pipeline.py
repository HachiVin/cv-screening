"""Pipeline satu CV: baca -> samarkan -> ekstraksi -> penilaian -> embedding -> skor.

Setiap langkah dicatat (waktu, status, model, token, jeda 429) oleh `StepRecorder`
supaya bisa disimpan ke tabel jejak_langkah, termasuk saat pipeline gagal.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import TypeVar

from screening.assess import AssessmentResult, assess_cv, assess_with_cache
from screening.docx_reader import DOC, DOCX, PDF, detect_format, read_docx_bytes
from screening.embed import Embedder, JobSimilarity, job_similarities
from screening.extract import (
    CallLog,
    DeadlineExceededError,
    ExtractionResult,
    LlmClient,
    extract_cv,
    extract_with_cache,
)
from screening.language import UNKNOWN, detect_language
from screening.pdf_reader import OcrFn, PdfText, read_pdf_bytes
from screening.pii import NAME_NOT_FOUND_FLAG, MaskResult, mask_pii
from screening.quote_retry import QuoteRetry
from screening.schema import Criteria
from screening.scoring import ScoreResult, score_candidate

T = TypeVar("T")


class NeedsOcrError(RuntimeError):
    """PDF tanpa teks yang terbaca: OCR tidak tersedia atau tidak menghasilkan teks."""


OCR_FLAG = "dibaca lewat OCR, perlu dicek"


class InvalidPdfError(RuntimeError):
    """File yang dikirim bukan PDF/DOCX yang bisa dibaca."""


class UnsupportedFormatError(InvalidPdfError):
    """Format berkas tidak didukung (mis. .doc lama). Hanya PDF dan DOCX."""


@dataclass
class StepLog:
    """Catatan satu langkah pipeline."""

    langkah: str
    status: str  # ok | gagal | cache | dilewati
    detik: float
    model: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    jeda_429_detik: float = 0.0
    catatan: str | None = None


@dataclass
class PipelineContext:
    """Semua yang dibutuhkan pipeline selain isi file."""

    criteria: Criteria
    client_factory: Callable[[], LlmClient]
    embedder: Embedder | None = None
    cache_dir: Path | None = None  # mode pengembangan: cache file LLM
    cache_name: str = "cv"
    today: date = field(default_factory=date.today)
    deadline: float | None = None  # time.monotonic()
    ocr: OcrFn | None = None  # OCR untuk halaman PDF tanpa teks; None = tidak tersedia


@dataclass
class PipelineResult:
    """Semua hasil satu CV."""

    pdf: PdfText
    masked: MaskResult
    extraction: ExtractionResult
    assessment: AssessmentResult
    similarities: list[JobSimilarity] | None
    score: ScoreResult
    processed_on: date
    language: str = UNKNOWN  # bahasa CV (kode ISO 639-1), hanya untuk audit


class StepRecorder:
    """Jalankan langkah sambil mencatat waktu dan hasilnya."""

    def __init__(self, deadline: float | None = None) -> None:
        self.steps: list[StepLog] = []
        self._deadline = deadline

    def run(self, name: str, fn: Callable[[], T]) -> T:
        """Jalankan `fn`; catat 'gagal' lalu lempar ulang bila error."""
        if self._deadline is not None and time.monotonic() >= self._deadline:
            self.steps.append(StepLog(name, "gagal", 0.0, catatan="batas waktu habis"))
            raise DeadlineExceededError(f"batas waktu habis sebelum langkah {name}")
        started = time.perf_counter()
        try:
            value = fn()
        except Exception as exc:
            seconds = round(time.perf_counter() - started, 2)
            self.steps.append(StepLog(name, "gagal", seconds, catatan=_short(exc)))
            raise
        self.steps.append(StepLog(name, "ok", round(time.perf_counter() - started, 2)))
        return value

    def annotate_llm(self, calls: list[CallLog], from_cache: bool) -> None:
        """Lengkapi langkah terakhir dengan model, token, dan jeda 429."""
        step = self.steps[-1]
        step.status = "cache" if from_cache else "ok"
        if calls:
            step.model = calls[-1].model
            step.prompt_tokens = sum(c.prompt_tokens for c in calls)
            step.completion_tokens = sum(c.completion_tokens for c in calls)
            step.jeda_429_detik = sum(c.rate_limit_wait for c in calls)
            step.catatan = f"{len(calls)} panggilan" + (" (dari cache)" if from_cache else "")


def record_quote_retries(rec: StepRecorder, retries: list[QuoteRetry]) -> None:
    """Langkah "kutipan_ulang" di jejak: ok = semua berhasil, gagal = ada yang tetap tidak
    ditemukan, cache = semua dari cache. Tidak ada langkah bila tidak ada kutipan gagal.
    Untuk cache, token yang dicatat adalah token panggilan asli (sama seperti langkah
    ekstraksi/penilaian dari cache; status `cache` = bukan pemakaian baru) dan detik 0."""
    if not retries:
        return
    if all(r.from_cache for r in retries):
        status, calls = "cache", [c for r in retries for c in r.calls]
    else:
        status = "ok" if all(r.ditemukan for r in retries) else "gagal"
        calls = [c for r in retries if not r.from_cache for c in r.calls]
    notes = [
        f"{r.jenis} {r.item}: {'berhasil' if r.ditemukan else 'gagal'}"
        + (" (cache)" if r.from_cache else "") + (f" ({r.error[:80]})" if r.error else "")
        for r in retries
    ]  # fmt: skip
    rec.steps.append(StepLog(
        "kutipan_ulang", status,
        0.0 if status == "cache" else round(sum(c.seconds for c in calls), 2),
        model=calls[-1].model if calls else None,
        prompt_tokens=sum(c.prompt_tokens for c in calls) if calls else None,
        completion_tokens=sum(c.completion_tokens for c in calls) if calls else None,
        jeda_429_detik=sum(c.rate_limit_wait for c in calls), catatan="; ".join(notes)[:500],
    ))  # fmt: skip


def _short(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:500]


def run_pipeline(data: bytes, ctx: PipelineContext, rec: StepRecorder) -> PipelineResult:
    """Jalankan seluruh pipeline untuk isi satu file PDF."""
    pdf = rec.run("baca_pdf", lambda: _read(data, ctx.ocr))
    if pdf.ocr_pages:
        rec.steps[-1].catatan = ocr_note(pdf)
    if pdf.needs_ocr:
        reason = "OCR tidak tersedia" if ctx.ocr is None else "OCR tidak menghasilkan teks"
        rec.steps[-1].status, rec.steps[-1].catatan = "gagal", f"PDF tanpa teks ({reason})"
        raise NeedsOcrError(f"PDF tanpa teks yang terbaca ({reason})")
    masked = rec.run("samarkan", lambda: mask_pii(pdf.text))
    language = rec.run("deteksi_bahasa", lambda: detect_language(masked.masked_text))
    extraction = rec.run("ekstraksi", lambda: _extract(masked, ctx))
    rec.annotate_llm(extraction.calls, extraction.from_cache)
    assessment = rec.run("penilaian", lambda: _assess(masked, extraction, ctx))
    rec.annotate_llm(assessment.calls, assessment.from_cache)
    record_quote_retries(rec, assessment.retries)
    similarities = _similarities(extraction, ctx, rec)
    score = rec.run("skor", lambda: _score(masked, extraction, assessment, ctx))
    score.flags.extend(ocr_flag(pdf))
    return PipelineResult(
        pdf, masked, extraction, assessment, similarities, score, ctx.today, language
    )


def ocr_note(pdf: PdfText) -> str:
    """Catatan jejak: halaman hasil OCR dan waktunya."""
    pages = ", ".join(f"{p} ({s:.1f} s)" for p, s in zip(pdf.ocr_pages, pdf.ocr_seconds,
                                                         strict=True))  # fmt: skip
    return f"OCR halaman {pages}"


def ocr_flag(pdf: PdfText) -> list[str]:
    """Tanda untuk CV yang (sebagian) dibaca lewat OCR."""
    if not pdf.ocr_pages:
        return []
    return [f"{OCR_FLAG} (halaman {', '.join(map(str, pdf.ocr_pages))})"]


def _read(data: bytes, ocr: OcrFn | None = None) -> PdfText:
    """Baca PDF atau DOCX; format dikenali dari isi berkas, bukan nama."""
    kind = detect_format(data)
    if kind == DOC:
        raise UnsupportedFormatError(
            "format .doc lama tidak didukung; simpan ulang sebagai .docx atau PDF"
        )
    if kind not in (PDF, DOCX):
        raise UnsupportedFormatError("format berkas tidak didukung; kirim PDF atau DOCX")
    try:
        return read_pdf_bytes(data, ocr) if kind == PDF else read_docx_bytes(data)
    except ValueError as exc:
        raise InvalidPdfError(str(exc)) from exc


def _extract(masked: MaskResult, ctx: PipelineContext) -> ExtractionResult:
    if ctx.cache_dir is None:
        return extract_cv(masked, ctx.client_factory(), ctx.today)
    path = ctx.cache_dir / "_extracted_json" / f"{ctx.cache_name}.json"
    return extract_with_cache(masked, path, ctx.client_factory)


def _assess(
    masked: MaskResult, extraction: ExtractionResult, ctx: PipelineContext
) -> AssessmentResult:
    if ctx.cache_dir is None:
        return assess_cv(masked, extraction.data, ctx.criteria, ctx.client_factory())
    path = ctx.cache_dir / "_assessed_json" / f"{ctx.cache_name}.json"
    return assess_with_cache(masked, extraction.data, ctx.criteria, path, ctx.client_factory)


def _similarities(
    extraction: ExtractionResult, ctx: PipelineContext, rec: StepRecorder
) -> list[JobSimilarity] | None:
    """Embedding tidak memengaruhi skor: bila gagal, dicatat lalu pipeline lanjut."""
    if ctx.embedder is None:
        rec.steps.append(StepLog("embedding", "dilewati", 0.0, catatan="embedding tidak tersedia"))
        return None
    embedder = ctx.embedder
    try:
        return rec.run(
            "embedding", lambda: job_similarities(extraction.data, ctx.criteria, embedder)
        )
    except Exception:  # sudah dicatat 'gagal' oleh rec.run
        return None


def _score(
    masked: MaskResult, extraction: ExtractionResult, assessment: AssessmentResult,
    ctx: PipelineContext,
) -> ScoreResult:  # fmt: skip
    labels = [x.label for x in assessment.labels]
    competencies = {c.id: c.nilai for c in assessment.competencies}
    result = score_candidate(extraction.data, labels, competencies, ctx.criteria, ctx.today,
                             masked.masked_text)  # fmt: skip
    result.flags = assessment.flags + result.flags
    if not masked.found.names:  # tidak ada baris yang lolos validasi nama: tidak menebak
        result.flags.append(NAME_NOT_FOUND_FLAG)
    return result
