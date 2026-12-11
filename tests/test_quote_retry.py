"""Test langkah jejak dan bagian CV untuk coba ulang kutipan (screening/quote_retry.py)."""

from __future__ import annotations

from screening.extract import CallLog
from screening.pipeline import StepRecorder, record_quote_retries
from screening.quote_retry import QuoteRetry, from_cache, relevant_section, to_cache


def retry(found: bool, cached: bool = False, error: str | None = None) -> QuoteRetry:
    calls = [] if error else [CallLog(1, "m", 100, 40, 1.5, 2.0)]
    return QuoteRetry("kompetensi", "x", "lama", "baru" if found else None, found, calls,
                      error=error, from_cache=cached)  # fmt: skip


def test_trace_step_success_failure_cache_and_tokens() -> None:
    rec = StepRecorder()
    record_quote_retries(rec, [])
    assert rec.steps == []  # tidak ada kutipan gagal: tidak ada langkah
    record_quote_retries(rec, [retry(True)])
    record_quote_retries(rec, [retry(True), retry(False)])
    record_quote_retries(rec, [retry(True, cached=True)])
    ok, failed, cache = rec.steps
    assert (ok.langkah, ok.status, ok.prompt_tokens, ok.completion_tokens) == (
        "kutipan_ulang", "ok", 100, 40,
    )  # fmt: skip
    assert failed.status == "gagal" and failed.prompt_tokens == 200
    assert "kompetensi x: gagal" in failed.catatan
    # cache: token panggilan asli dicatat (seperti ekstraksi/penilaian dari cache), detik 0
    assert (cache.status, cache.prompt_tokens, cache.completion_tokens, cache.detik) == (
        "cache", 100, 40, 0.0,
    )  # fmt: skip


def test_errors_are_not_cached() -> None:
    kept = from_cache(to_cache([retry(True), retry(False, error="QuotaExceededError")]))
    assert len(kept) == 1 and kept[0].ditemukan and kept[0].calls[0].prompt_tokens == 100


def test_relevant_section_is_window_around_best_line() -> None:
    lines = [f"baris {i}" for i in range(20)]
    lines[10] = "Led design development and site supervision for a police post"
    section = relevant_section("\n".join(lines), "led design and supervision of a police post")
    assert section.split("\n") == lines[7:14]
