"""Bagian load test yang bisa diuji tanpa Postgres (screening/loadtest.py)."""

from __future__ import annotations

import pytest

from screening import loadtest
from screening.extract import QuotaExceededError
from screening.pipeline import PipelineContext, StepRecorder, run_pipeline
from screening.rate_limit import RateLimitedClient, TokenRateLimiter
from screening.schema import load_criteria

CRITERIA = load_criteria("criteria/junior_architect.json")
ASSESSMENT = loadtest.assessment_json([k.id for k in CRITERIA.kompetensi])


def test_synthetic_cv_runs_full_pipeline_with_fake_llm() -> None:
    ctx = PipelineContext(CRITERIA, lambda: loadtest.FakeGroq(ASSESSMENT, scale=1000.0))
    result = run_pipeline(loadtest.synthetic_pdf(7), ctx, StepRecorder())
    assert result.extraction.quote_failures == []
    assert not any(c.dibatalkan for c in result.assessment.competencies)
    assert result.assessment.retries == []  # semua kutipan ditemukan: tanpa coba ulang
    assert "Rekaan" not in result.masked.masked_text  # nama rekaan pun disamarkan
    assert "contoh.invalid" not in result.masked.masked_text
    assert result.score.total > 0


def test_fake_server_quota_answers_429_with_retry_after() -> None:
    server = TokenRateLimiter(5000, 30, window=6.0)
    fake = loadtest.FakeGroq(ASSESSMENT, scale=1000.0, quota=server)
    fake.complete([{"role": "user", "content": "ekstraksi"}])  # 4.571 token
    with pytest.raises(QuotaExceededError) as info:
        fake.complete([{"role": "user", "content": "ekstraksi"}])
    assert 0 < info.value.retry_after <= 6.0


def test_scenario_b_uses_shared_app_limiter() -> None:
    factory = loadtest.client_factory("b", 10.0, ASSESSMENT)
    first, second = factory(None), factory(None)
    assert isinstance(first, RateLimitedClient)
    assert first._limiter is second._limiter and first._limiter.window == 6.0


def test_refuses_non_test_database(monkeypatch) -> None:
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://u:p@h/cv_screening")
    with pytest.raises(SystemExit, match="database uji"):
        loadtest.test_repo()


def test_percentile_nearest_rank() -> None:
    values = [float(i) for i in range(1, 21)]
    assert loadtest.percentile(values, 50) == 10.0
    assert loadtest.percentile(values, 95) == 19.0
    assert loadtest.percentile([], 95) == 0.0
