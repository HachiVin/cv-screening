"""Pengatur laju bersama untuk panggilan LLM (PRD 3, sejak batch E).

Satu `TokenRateLimiter` dipakai bersama oleh semua worker (thread di proses app). Modelnya
ember token (token bucket) untuk token (GROQ_TPM) dan permintaan (GROQ_RPM): ember penuh
berisi batas per menit dan terisi ulang terus-menerus (TPM/60 token per detik).

Mengapa ember, bukan jendela geser 60 detik: jeda 429 yang terukur pada Groq (EVALUASI 5:
21-31 detik setelah panggilan sekitar 4.500 token pada batas 8.000/menit) cocok dengan isi
ulang kontinu (4.500 / 133 token per detik = 34 detik), dan header reset Groq dihitung
dalam detik. Jendela geser 60 detik hanya memuat satu panggilan sebesar itu per menit,
sehingga throughput turun setengah tanpa alasan (terukur di load test, PRD 8).

Sebelum memanggil Groq, worker memesan perkiraan token (dikalibrasi dari jawaban
sebelumnya); setelah jawaban datang, selisih perkiraan dan token sebenarnya dari `usage`
dikembalikan atau ditagih ke ember. Bila Groq tetap menjawab 429, semua worker berhenti
memanggil sampai Retry-After lewat (`pause`).

Bila jeda yang dibutuhkan melewati batas waktu CV, panggilan tidak ditunggu: dilempar
`QuotaExceededError` supaya worker mengembalikan CV ke antrean (app/worker.py).

Batas ini hanya berlaku di satu proses app. Bila kelak worker dijalankan di beberapa
proses atau mesin, pengatur laju harus dipindah ke tempat bersama (mis. Postgres/Redis).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from screening.extract import LlmClient, LlmResponse, QuotaExceededError

WINDOW = 60.0  # detik untuk mengisi ember dari kosong sampai penuh
CHARS_PER_TOKEN = 3.5  # perkiraan kasar teks campuran Indonesia/Inggris
COMPLETION_ESTIMATE = 2500  # token jawaban yang dipesan sebelum jumlah sebenarnya diketahui
CALIBRATION_WEIGHT = 0.5  # bobot rasio token sebenarnya/perkiraan terbaru (rata-rata bergerak)
# Pesanan dilebihkan 15% dari perkiraan terkalibrasi. Ember app dan ember Groq terisi
# dengan laju yang sama; tanpa kelebihan ini, perkiraan yang sedikit saja kurang membuat
# app mengirim tepat saat ember Groq masih kurang -> 429 -> seluruh CV diulang (terukur
# di load test: 20 kali antre ulang untuk 6 CV). Harganya: kuota terpakai ~87%.
SAFETY_MARGIN = 1.15


@dataclass
class Reservation:
    """Token yang dipesan satu panggilan (diganti angka sebenarnya setelah jawaban)."""

    tokens: int


class TokenRateLimiter:
    """Ember token untuk token dan permintaan per menit (thread-safe)."""

    def __init__(
        self, tokens_per_minute: int, requests_per_minute: int,
        clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
        window: float = WINDOW,
    ) -> None:  # fmt: skip
        """`window`: detik untuk mengisi ember penuh; selain 60 hanya untuk load test yang
        mempercepat waktu (screening/loadtest.py)."""
        self.tpm, self.rpm = tokens_per_minute, requests_per_minute
        self.clock, self.sleep, self.window = clock, sleep, window
        self._tokens, self._requests = float(self.tpm), float(self.rpm)
        self._last = clock()
        self._paused_until = 0.0
        self._ratio = 1.0  # token sebenarnya / perkiraan, dikalibrasi dari jawaban Groq
        self._lock = threading.Lock()

    def acquire(self, tokens: int, max_wait: float | None = None) -> tuple[Reservation, float]:
        """Tunggu sampai `tokens` tersedia; kembalikan (pesanan, lama menunggu).
        QuotaExceededError bila jeda yang dibutuhkan lebih dari `max_wait` detik."""
        waited = 0.0
        while True:
            pause = self.try_acquire(tokens)
            if pause <= 0:
                return Reservation(tokens), waited
            if max_wait is not None and waited + pause > max_wait:
                raise QuotaExceededError(
                    f"pengatur laju: perlu menunggu {pause:.0f} detik lagi, melewati batas "
                    "waktu CV", retry_after=pause,
                )  # fmt: skip
            self.sleep(pause)
            waited += pause

    def try_acquire(self, tokens: int) -> float:
        """Tanpa menunggu: ambil dari ember bila cukup dan kembalikan 0, atau kembalikan jeda
        yang dibutuhkan (juga dipakai simulasi server Groq di load test untuk 429)."""
        with self._lock:
            now = self.clock()
            if now < self._paused_until:
                return self._paused_until - now
            self._refill(now)
            need = min(tokens, self.tpm)  # permintaan lebih besar dari TPM: tunggu ember penuh
            token_wait = max(need - self._tokens, 0.0) / self._token_rate
            request_wait = max(1.0 - self._requests, 0.0) / self._request_rate
            if token_wait <= 0 and request_wait <= 0:
                self._tokens -= tokens
                self._requests -= 1.0
                return 0.0
            return max(token_wait, request_wait)

    def calibrated(self, estimate: int) -> int:
        """Token yang dipesan: perkiraan dikoreksi rasio token sebenarnya/perkiraan sejauh
        ini, ditambah SAFETY_MARGIN. Tanpa koreksi ini, perkiraan kasar yang terlalu kecil
        membuat panggilan "muat" di sisi app tetapi melewati kuota di sisi Groq (429)."""
        with self._lock:
            return int(estimate * self._ratio * SAFETY_MARGIN)

    def settle(self, reservation: Reservation, actual_tokens: int,
               raw_estimate: int | None = None) -> None:  # fmt: skip
        """Kembalikan/tagih selisih pesanan dan token sebenarnya, dan perbarui kalibrasi
        bila `raw_estimate` (perkiraan sebelum koreksi) diberikan."""
        with self._lock:
            self._tokens += reservation.tokens - actual_tokens
            reservation.tokens = actual_tokens
            if raw_estimate and actual_tokens > 0:
                observed = actual_tokens / raw_estimate
                self._ratio += CALIBRATION_WEIGHT * (observed - self._ratio)

    def pause(self, seconds: float) -> None:
        """Groq menjawab 429: semua worker berhenti memanggil selama `seconds`."""
        with self._lock:
            self._paused_until = max(self._paused_until, self.clock() + seconds)

    def used(self) -> tuple[int, int]:
        """(token, permintaan) yang belum terisi ulang di ember."""
        with self._lock:
            self._refill(self.clock())
            return round(self.tpm - self._tokens), round(self.rpm - self._requests)

    @property
    def _token_rate(self) -> float:
        return self.tpm / self.window

    @property
    def _request_rate(self) -> float:
        return self.rpm / self.window

    def _refill(self, now: float) -> None:
        elapsed, self._last = now - self._last, now
        self._tokens = min(float(self.tpm), self._tokens + elapsed * self._token_rate)
        self._requests = min(float(self.rpm), self._requests + elapsed * self._request_rate)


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
        reservation, waited = self._limiter.acquire(self._limiter.calibrated(estimate), max_wait)
        try:
            response = self._inner.complete(messages)
        except QuotaExceededError as exc:
            self._limiter.settle(reservation, 0)  # ditolak Groq: tidak memakai token
            self._limiter.pause(exc.retry_after or self._limiter.window)
            raise
        except Exception:
            self._limiter.settle(reservation, 0)  # gagal sebelum diproses Groq
            raise
        actual = response.prompt_tokens + response.completion_tokens
        self._limiter.settle(reservation, actual, estimate)
        return replace(response, waited_seconds=response.waited_seconds + waited)
