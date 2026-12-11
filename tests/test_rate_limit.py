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


def test_tokens_refill_continuously() -> None:
    lim, clock = limiter(tpm=1000)  # isi ulang 1000/60 = 16,7 token per detik
    assert lim.acquire(600)[1] == 0.0  # sisa 400
    clock.now = 10.0  # +166,7 -> 566,7
    _, waited = lim.acquire(600)  # kurang 33,3 token -> 2 detik
    assert waited == pytest.approx(2.0) and clock.sleeps == [2.0]


def test_actual_tokens_replace_estimate() -> None:
    lim, clock = limiter(tpm=1000)
    first, _ = lim.acquire(900)
    lim.settle(first, 300)  # ternyata hanya 300 token: 600 dikembalikan
    assert lim.acquire(600)[1] == 0.0 and lim.used() == (900, 2)


def test_requests_per_minute() -> None:
    lim, clock = limiter(tpm=10**6, rpm=2)  # isi ulang 1 permintaan per 30 detik
    lim.acquire(1)
    lim.acquire(1)
    assert lim.acquire(1)[1] == pytest.approx(30.0)


def test_request_larger_than_tpm_waits_for_full_bucket_then_runs() -> None:
    lim, clock = limiter(tpm=1000)
    assert lim.acquire(5000)[1] == 0.0  # ember penuh: boleh, lalu berutang
    assert lim.acquire(100)[1] == pytest.approx(4100 / (1000 / 60))


def test_pause_after_429_blocks_everyone() -> None:
    lim, clock = limiter()
    lim.pause(25)
    assert lim.acquire(1)[1] == pytest.approx(25.0)


def test_wait_longer_than_deadline_raises_quota_error() -> None:
    lim, clock = limiter(tpm=1000)
    lim.acquire(1000)
    with pytest.raises(QuotaExceededError) as info:
        lim.acquire(500, max_wait=10)
    assert info.value.retry_after == pytest.approx(30.0) and clock.sleeps == []


def test_measured_groq_wait_matches_bucket_not_window() -> None:
    """EVALUASI 5: panggilan ~4.500 token pada 8.000/menit menunggu 21-31 detik, bukan ~60."""
    lim, clock = limiter(tpm=8000)
    lim.acquire(4500)
    clock.now = 1.0
    lim.acquire(3500)
    _, waited = lim.acquire(4500)
    assert 25 < waited < 40


class Inner:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    def complete(self, messages):
        if self.error:
            raise self.error
        return LlmResponse("{}", "m", 700, 100)


def test_client_settles_actual_tokens_and_reports_wait() -> None:
    from screening.rate_limit import SAFETY_MARGIN

    lim, clock = limiter(tpm=6000)  # isi ulang 100 token per detik
    lim.acquire(5000)  # sisa 1000
    response = RateLimitedClient(Inner(), lim).complete([{"role": "user", "content": "x" * 35}])
    reserved = int(2510 * SAFETY_MARGIN)  # perkiraan mentah 10 + 2500, ditambah margin
    assert response.waited_seconds == pytest.approx((reserved - 1000) / 100)
    # setelah jawaban, hanya 800 token sebenarnya yang tetap terpakai (selain 5000 tadi,
    # yang sebagian sudah terisi ulang selama menunggu)
    assert lim.used()[0] == round(5000 - (reserved - 1000) + 800)


def test_client_pauses_limiter_on_429() -> None:
    lim, clock = limiter()
    client = RateLimitedClient(Inner(QuotaExceededError("429", retry_after=40)), lim)
    with pytest.raises(QuotaExceededError):
        client.complete([{"role": "user", "content": "x"}])
    assert lim.acquire(1)[1] == pytest.approx(40.0)


def test_estimate_counts_prompt_and_expected_answer() -> None:
    assert estimate_tokens([{"role": "user", "content": "a" * 350}]) == 100 + 2500


def test_try_acquire_never_waits_and_scaled_window() -> None:
    clock = Clock()
    lim = TokenRateLimiter(1000, 30, clock=clock, sleep=clock.sleep, window=6.0)
    assert lim.try_acquire(800) == 0.0
    assert lim.try_acquire(800) == pytest.approx(3.6) and clock.sleeps == []  # 600 / 166,7
    clock.now = 3.6
    assert lim.try_acquire(800) == 0.0


def test_estimate_is_calibrated_by_actual_usage_with_safety_margin() -> None:
    from screening.rate_limit import SAFETY_MARGIN

    lim, _ = limiter(tpm=10**6)
    assert lim.calibrated(1000) == int(1000 * SAFETY_MARGIN)
    reservation, _ = lim.acquire(1000)
    lim.settle(reservation, 2000, raw_estimate=1000)  # ternyata dua kali perkiraan
    assert lim.calibrated(1000) == int(1500 * SAFETY_MARGIN)  # 1 + 0,5 x (2 - 1)
    for _ in range(20):
        reservation, _ = lim.acquire(1)
        lim.settle(reservation, 2000, raw_estimate=1000)
    assert lim.calibrated(1000) == pytest.approx(2000 * SAFETY_MARGIN, rel=0.01)


def test_client_reserves_calibrated_estimate() -> None:
    from screening.rate_limit import SAFETY_MARGIN

    lim, _ = limiter(tpm=10**6)
    client = RateLimitedClient(Inner(), lim)  # jawaban selalu 800 token
    message = [{"role": "user", "content": "x" * 35}]  # perkiraan mentah 10 + 2500
    for _ in range(30):
        client.complete(message)
    assert lim.calibrated(2510) == pytest.approx(800 * SAFETY_MARGIN, rel=0.02)
