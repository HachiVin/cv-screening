"""Pengatur laju bersama (screening/rate_limit.py) dengan jam palsu."""

from __future__ import annotations

import pytest

from screening.extract import LlmResponse, QuotaExceededError
from screening.rate_limit import RateLimitedClient, TokenRateLimiter, estimate_tokens


class Clock:
    def __init__(self) -> None:
        self.now, self.sleeps = 0.0, []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(round(seconds, 2))
        self.now += seconds


def limiter(tpm: int = 1000, rpm: int = 30) -> tuple[TokenRateLimiter, Clock]:
    clock = Clock()
    return TokenRateLimiter(tpm, rpm, clock=clock, sleep=clock.sleep), clock


def test_tokens_wait_until_oldest_reservation_leaves_window() -> None:
    lim, clock = limiter(tpm=1000)
    assert lim.acquire(600)[1] == 0.0
    clock.now = 10.0
    _, waited = lim.acquire(600)  # 1200 > 1000: tunggu pesanan pertama keluar (t=60)
    assert waited == pytest.approx(50.0) and clock.sleeps == [50.0]


def test_actual_tokens_replace_estimate() -> None:
    lim, clock = limiter(tpm=1000)
    first, _ = lim.acquire(900)
    lim.settle(first, 300)  # ternyata hanya 300 token
    assert lim.acquire(600)[1] == 0.0 and lim.used() == (900, 2)


def test_requests_per_minute() -> None:
    lim, clock = limiter(tpm=10**6, rpm=2)
    lim.acquire(1)
    lim.acquire(1)
    assert lim.acquire(1)[1] == pytest.approx(60.0)


def test_single_request_larger_than_tpm_runs_on_empty_window() -> None:
    lim, _ = limiter(tpm=1000)
    assert lim.acquire(5000)[1] == 0.0


def test_pause_after_429_blocks_everyone() -> None:
    lim, clock = limiter()
    lim.pause(25)
    assert lim.acquire(1)[1] == pytest.approx(25.0)


def test_wait_longer_than_deadline_raises_quota_error() -> None:
    lim, clock = limiter(tpm=1000)
    lim.acquire(1000)
    with pytest.raises(QuotaExceededError) as info:
        lim.acquire(500, max_wait=10)
    assert info.value.retry_after == pytest.approx(60.0) and clock.sleeps == []


class Inner:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    def complete(self, messages):
        if self.error:
            raise self.error
        return LlmResponse("{}", "m", 700, 100)


def test_client_settles_actual_tokens_and_reports_wait() -> None:
    lim, clock = limiter(tpm=10_000)
    lim.acquire(9_000)
    response = RateLimitedClient(Inner(), lim).complete([{"role": "user", "content": "x" * 35}])
    assert response.waited_seconds == pytest.approx(60.0)  # menunggu pesanan 9.000 keluar
    assert lim.used() == (800, 1)


def test_client_pauses_limiter_on_429() -> None:
    lim, clock = limiter()
    client = RateLimitedClient(Inner(QuotaExceededError("429", retry_after=40)), lim)
    with pytest.raises(QuotaExceededError):
        client.complete([{"role": "user", "content": "x"}])
    assert lim.acquire(1)[1] == pytest.approx(40.0)


def test_estimate_counts_prompt_and_expected_answer() -> None:
    assert estimate_tokens([{"role": "user", "content": "a" * 350}]) == 100 + 2500
