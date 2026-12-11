"""Pengatur laju bersama untuk panggilan LLM (PRD 3, sejak batch E).

Satu `TokenRateLimiter` dipakai bersama oleh semua worker (thread di proses app), dengan
jendela geser 60 detik untuk token (GROQ_TPM) dan permintaan (GROQ_RPM). Sebelum
memanggil Groq, worker memesan perkiraan token; setelah jawaban datang, pesanan diganti
dengan token sebenarnya dari `usage`. Bila Groq tetap menjawab 429, semua worker
berhenti memanggil sampai Retry-After lewat (`pause`).

Bila jeda yang dibutuhkan melewati batas waktu CV, panggilan tidak ditunggu: dilempar
`QuotaExceededError` supaya worker mengembalikan CV ke antrean (app/worker.py).

Batas ini hanya berlaku di satu proses app. Bila kelak worker dijalankan di beberapa
proses atau mesin, pengatur laju harus dipindah ke tempat bersama (mis. Postgres/Redis).
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace

from screening.extract import LlmClient, LlmResponse, QuotaExceededError

WINDOW = 60.0
CHARS_PER_TOKEN = 3.5  # perkiraan kasar teks campuran Indonesia/Inggris
COMPLETION_ESTIMATE = 2500  # token jawaban yang dipesan sebelum jumlah sebenarnya diketahui


@dataclass
class Reservation:
    """Satu pesanan di jendela: waktu dan token (diganti angka sebenarnya setelah jawaban)."""

    at: float
    tokens: int


class TokenRateLimiter:
    """Jendela geser 60 detik untuk token dan permintaan (thread-safe)."""

    def __init__(
        self, tokens_per_minute: int, requests_per_minute: int,
        clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
    ) -> None:  # fmt: skip
        self.tpm, self.rpm = tokens_per_minute, requests_per_minute
        self.clock, self.sleep = clock, sleep
        self._window: deque[Reservation] = deque()
        self._paused_until = 0.0
        self._lock = threading.Lock()

    def acquire(self, tokens: int, max_wait: float | None = None) -> tuple[Reservation, float]:
        """Tunggu sampai `tokens` muat di jendela; kembalikan (pesanan, lama menunggu).
        QuotaExceededError bila jeda yang dibutuhkan lebih dari `max_wait` detik."""
        waited = 0.0
        while True:
            with self._lock:
                pause = self._needed_wait(tokens)
                if pause <= 0:
                    reservation = Reservation(self.clock(), tokens)
                    self._window.append(reservation)
                    return reservation, waited
            if max_wait is not None and waited + pause > max_wait:
                raise QuotaExceededError(
                    f"pengatur laju: perlu menunggu {pause:.0f} detik lagi, melewati batas "
                    "waktu CV", retry_after=pause,
                )  # fmt: skip
            self.sleep(pause)
            waited += pause

    def settle(self, reservation: Reservation, actual_tokens: int) -> None:
        """Ganti perkiraan dengan token sebenarnya dari jawaban Groq."""
        with self._lock:
            reservation.tokens = actual_tokens

    def pause(self, seconds: float) -> None:
        """Groq menjawab 429: semua worker berhenti memanggil selama `seconds`."""
        with self._lock:
            self._paused_until = max(self._paused_until, self.clock() + seconds)

    def used(self) -> tuple[int, int]:
        """(token, permintaan) di jendela 60 detik terakhir."""
        with self._lock:
            self._prune(self.clock())
            return sum(r.tokens for r in self._window), len(self._window)

    def _needed_wait(self, tokens: int) -> float:
        """Detik sampai permintaan ini boleh dikirim (0 = sekarang). Dipanggil di bawah lock."""
        now = self.clock()
        if now < self._paused_until:
            return self._paused_until - now
        self._prune(now)
        used = sum(r.tokens for r in self._window)
        fits_tokens = used + tokens <= self.tpm or not self._window  # satu permintaan besar
        if fits_tokens and len(self._window) < self.rpm:
            return 0.0
        return self._release_time(tokens, now) - now

    def _release_time(self, tokens: int, now: float) -> float:
        """Waktu paling awal saat token dan permintaan cukup setelah pesanan lama keluar."""
        used, count = sum(r.tokens for r in self._window), len(self._window)
        for r in self._window:  # urut dari yang tertua
            used, count = used - r.tokens, count - 1
            if (used + tokens <= self.tpm or count == 0) and count < self.rpm:
                return r.at + WINDOW
        return now + WINDOW  # tidak terjangkau: jendela kosong selalu muat

    def _prune(self, now: float) -> None:
        while self._window and now - self._window[0].at >= WINDOW:
            self._window.popleft()


def estimate_tokens(messages: list[dict[str, str]]) -> int:
    """Perkiraan token satu permintaan: panjang prompt + jawaban yang biasa."""
    chars = sum(len(m["content"]) for m in messages)
    return int(chars / CHARS_PER_TOKEN) + COMPLETION_ESTIMATE


class RateLimitedClient:
    """Bungkus LlmClient: pesan kuota sebelum memanggil, catat token sebenarnya sesudahnya."""

    def __init__(self, inner: LlmClient, limiter: TokenRateLimiter,
                 deadline: float | None = None) -> None:  # fmt: skip
        self._inner, self._limiter, self._deadline = inner, limiter, deadline

    def complete(self, messages: list[dict[str, str]]) -> LlmResponse:
        """Tunggu giliran di pengatur laju, lalu panggil LLM."""
        estimate = estimate_tokens(messages)
        max_wait = None if self._deadline is None else self._deadline - time.monotonic()
        reservation, waited = self._limiter.acquire(estimate, max_wait)
        try:
            response = self._inner.complete(messages)
        except QuotaExceededError as exc:
            self._limiter.settle(reservation, 0)  # ditolak Groq: tidak memakai token
            self._limiter.pause(exc.retry_after or WINDOW)
            raise
        except Exception:
            self._limiter.settle(reservation, 0)  # gagal sebelum diproses Groq
            raise
        self._limiter.settle(reservation, response.prompt_tokens + response.completion_tokens)
        return replace(response, waited_seconds=response.waited_seconds + waited)
