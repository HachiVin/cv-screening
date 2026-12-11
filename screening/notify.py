"""Notifikasi DingTalk (custom robot, keamanan Additional Signature).

Yang dikirim: Shortlist, Perlu ditinjau, Tidak lolos bertanda "gerbang di ambang
batas", dan kandidat yang gagal diproses. Tidak lolos biasa tidak dikirim.
Notifikasi gagal maksimal 1 per kandidat (langkah `notifikasi_gagal` berstatus ok);
untuk 429 baru dikirim bila CV gagal permanen setelah MAKS_PERCOBAAN (diputuskan
worker di app/worker.py, bukan n8n).

Isi pesan: nama, lowongan, kategori, skor, tanda (tanpa konfirmasi rutin), satu
alasan utama, dan tautan detail dashboard. Tidak ada email, telepon, alamat, atau
tautan pribadi; sisa pola kontak di teks dibersihkan sekali lagi sebelum dikirim.

URL webhook dan secret tidak pernah dicetak atau ditulis ke log/jejak langkah:
catatan kegagalan hanya berisi kode (errcode DingTalk, status HTTP, atau nama jenis
exception), bukan pesan exception yang bisa memuat URL.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from screening.pii import EMAIL_RE, LINK_RE, PHONE_RE
from screening.pipeline import StepLog
from screening.scoring import CAT_REVIEW, REJECT, SHORTLIST, is_routine_flag

log = logging.getLogger(__name__)

STEP = "notifikasi"
FAILURE_STEP = "notifikasi_gagal"
BORDERLINE_MARKER = "gerbang di ambang batas"
MAX_PER_MINUTE = 20  # batas DingTalk per robot
ERR_TOO_FAST = 130101  # errcode DingTalk: "send too fast"
REQUEST_TIMEOUT = 10.0
FAILED = "Gagal diproses"

# (status HTTP, isi respons) ; dipisah supaya test bisa memakai server palsu
Poster = Callable[[str, bytes], tuple[int, bytes]]


@dataclass(frozen=True)
class DingTalkConfig:
    """Konfigurasi robot. Nilai rahasia tidak ikut di repr."""

    webhook_url: str = field(repr=False, default="")
    secret: str = field(repr=False, default="")
    dashboard_url: str = "http://127.0.0.1:8200"

    @property
    def configured(self) -> bool:
        return bool(self.webhook_url.strip() and self.secret.strip())


@dataclass(frozen=True)
class Notice:
    """Isi satu notifikasi, sudah tanpa data kontak."""

    kandidat_id: int
    nama: str
    lowongan: str
    kategori: str
    skor: float | None
    tanda: list[str]
    alasan: str
    gagal: bool = False  # True: CV gagal diproses
    pertanyaan: list[str] = field(default_factory=list)  # maks. 3, dari template

    @property
    def step(self) -> str:
        return FAILURE_STEP if self.gagal else STEP


# ---------------------------------------------------------------- pemilihan


def should_notify(category: str, flags: list[str]) -> bool:
    """Kategori yang dikirim ke grup HR (hasil sukses)."""
    if category in (SHORTLIST, CAT_REVIEW):
        return True
    return category == REJECT and any(BORDERLINE_MARKER in f.lower() for f in flags)


def main_reason(reasons: list[str]) -> str:
    """Alasan utama: gerbang pertama yang tidak lolos, selain itu komponen terlemah."""
    for reason in reasons:
        if reason.startswith("gerbang ") and ": Lolos" not in reason:
            return reason
    return reasons[-1] if reasons else "-"


def success_notice(
    kandidat_id: int, nama: str, lowongan: str, score_total: float, category: str,
    flags: list[str], reasons: list[str], questions: list[str] | None = None,
) -> Notice | None:  # fmt: skip
    """Notifikasi untuk hasil penilaian, atau None bila kategori tidak dikirim."""
    if not should_notify(category, flags):
        return None
    special = [f for f in flags if not is_routine_flag(f)]
    return Notice(kandidat_id, nama, lowongan, category, score_total, special,
                  main_reason(reasons), pertanyaan=list(questions or [])[:3])  # fmt: skip


def failure_notice(kandidat_id: int, nama_file: str, lowongan: str, alasan: str) -> Notice:
    """Notifikasi untuk CV yang gagal diproses. Nama kandidat belum terbaca, jadi kolom
    `nama` berisi nama berkas dan ditampilkan sebagai "Berkas"."""
    return Notice(kandidat_id, nama_file or "-", lowongan, FAILED, None, [], alasan, gagal=True)


# ---------------------------------------------------------------- pesan


def scrub_contacts(text: str) -> str:
    """Hapus sisa pola email, telepon, dan tautan (lapisan pengaman terakhir)."""
    for pattern in (EMAIL_RE, LINK_RE, PHONE_RE):
        text = pattern.sub("[disamarkan]", text)
    return text


def message_title(notice: Notice) -> str:
    """Judul pesan. Tidak lolos yang dikirim selalu bertanda gerbang di ambang batas."""
    if notice.gagal:
        return f"CV gagal diproses: {notice.nama}"
    if notice.kategori == REJECT:
        return f"CV Tidak lolos, perlu dicek: {notice.nama}"
    return f"CV {notice.kategori}: {notice.nama}"


def render_markdown(notice: Notice, dashboard_url: str) -> dict:
    """Badan JSON pesan markdown DingTalk."""
    title = message_title(notice)
    skor = f"{notice.skor:.1f}" if notice.skor is not None else "-"
    tanda = "\n".join(f"  - {f}" for f in notice.tanda) if notice.tanda else "  - tidak ada"
    link = f"{dashboard_url.rstrip('/')}/kandidat/{notice.kandidat_id}"
    body = scrub_contacts(
        f"#### {title}\n\n"
        f"- **{'Berkas' if notice.gagal else 'Nama'}:** {notice.nama}\n"
        f"- **Lowongan:** {notice.lowongan}\n"
        f"- **Kategori:** {notice.kategori}\n"
        f"- **Skor:** {skor}\n"
        f"- **Tanda:**\n{tanda}\n"
        f"- **Alasan utama:** {notice.alasan}\n" + _questions_markdown(notice.pertanyaan) + "\n"
    )
    text = body + f"[Lihat detail di dashboard (ID {notice.kandidat_id})]({link})"
    return {"msgtype": "markdown", "markdown": {"title": scrub_contacts(title), "text": text}}


def _questions_markdown(questions: list[str]) -> str:
    if not questions:
        return ""
    items = "\n".join(f"  {i}. {q}" for i, q in enumerate(questions, 1))
    return f"- **Pertanyaan wawancara yang disarankan:**\n{items}\n"


# ---------------------------------------------------------------- tanda tangan


def sign(secret: str, timestamp_ms: int) -> str:
    """Tanda tangan DingTalk: base64(HMAC-SHA256(secret, "timestamp\\nsecret"))."""
    digest = hmac.new(
        secret.encode(), f"{timestamp_ms}\n{secret}".encode(), hashlib.sha256
    ).digest()
    return base64.b64encode(digest).decode()


def signed_url(webhook_url: str, secret: str, timestamp_ms: int) -> str:
    """URL webhook dengan parameter timestamp dan sign (sudah di-URL-encode)."""
    sep = "&" if "?" in webhook_url else "?"
    query = urllib.parse.urlencode({"timestamp": timestamp_ms, "sign": sign(secret, timestamp_ms)})
    return f"{webhook_url}{sep}{query}"


# ---------------------------------------------------------------- batas kirim


class RateLimiter:
    """Jendela geser: maksimal `limit` kiriman per `window` detik (thread-safe)."""

    def __init__(
        self, limit: int = MAX_PER_MINUTE, window: float = 60.0,
        clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
    ) -> None:  # fmt: skip
        self.limit, self.window, self.clock, self.sleep = limit, window, clock, sleep
        self._sent: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> float:
        """Tunggu sampai boleh mengirim; kembalikan lama menunggu (detik)."""
        waited = 0.0
        with self._lock:
            while True:
                now = self.clock()
                while self._sent and now - self._sent[0] >= self.window:
                    self._sent.popleft()
                if len(self._sent) < self.limit:
                    self._sent.append(now)
                    return waited
                pause = self._sent[0] + self.window - now
                self.sleep(pause)
                waited += pause


# ---------------------------------------------------------------- kirim


def _urllib_post(url: str, body: bytes) -> tuple[int, bytes]:
    request = urllib.request.Request(
        url, data=body, method="POST", headers={"Content-Type": "application/json; charset=utf-8"}
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:  # noqa: S310
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b""


class DingTalkNotifier:
    """Kirim notifikasi dengan satu kali coba ulang dan batas 20 pesan per menit."""

    def __init__(
        self, config: DingTalkConfig, limiter: RateLimiter | None = None,
        post: Poster = _urllib_post, sleep: Callable[[float], None] = time.sleep,
        retry_delay: float = 2.0,
    ) -> None:  # fmt: skip
        self.config, self.post, self.sleep, self.retry_delay = config, post, sleep, retry_delay
        self.limiter = limiter or RateLimiter(sleep=sleep)

    def send(self, notice: Notice | None) -> StepLog:
        """Kirim dan kembalikan catatan jejak langkah. Tidak pernah melempar exception."""
        start = time.monotonic()
        if notice is None:
            return StepLog(STEP, "dilewati", 0.0, catatan="kategori tidak dinotifikasi")
        if not self.config.configured:
            return StepLog(notice.step, "dilewati", 0.0, catatan="tidak dikonfigurasi")
        body = json.dumps(render_markdown(notice, self.config.dashboard_url)).encode()
        waited, error = 0.0, None
        for attempt in range(2):  # kirim + satu kali coba ulang
            waited += self.limiter.acquire()
            error = self._attempt(body)
            if error is None:
                note = "berhasil" if attempt == 0 else "berhasil setelah coba ulang"
                return StepLog(notice.step, "ok", time.monotonic() - start, jeda_429_detik=waited,
                               catatan=note)  # fmt: skip
            if attempt == 0:
                self.sleep(60.0 if error == f"errcode {ERR_TOO_FAST}" else self.retry_delay)
        return StepLog(notice.step, "gagal", time.monotonic() - start, jeda_429_detik=waited,
                       catatan=f"gagal: {error}")  # fmt: skip

    def _attempt(self, body: bytes) -> str | None:
        """Satu kiriman; None bila berhasil, selain itu kode error singkat."""
        url = signed_url(self.config.webhook_url, self.config.secret, int(time.time() * 1000))
        try:
            status, raw = self.post(url, body)
        except Exception as exc:  # noqa: BLE001 - hanya nama jenisnya yang dicatat
            return type(exc).__name__
        if status != 200:
            return f"HTTP {status}"
        try:
            errcode = int(json.loads(raw or b"{}").get("errcode", -1))
        except (ValueError, TypeError, AttributeError):
            return "respons tidak dikenal"
        return None if errcode == 0 else f"errcode {errcode}"


# ---------------------------------------------------------------- antrean


class NotificationQueue:
    """Kirim notifikasi di satu thread latar, supaya /ingest tidak menunggu DingTalk.

    Satu worker: pesan terkirim berurutan dan batas per menit berlaku untuk semua.
    `record(kandidat_id, step)` menyimpan hasilnya ke jejak_langkah.
    `failure_sent(kandidat_id)` True bila notifikasi gagal sudah pernah terkirim; dicek
    di worker (bukan saat submit) supaya dua kiriman beruntun tetap 1 pesan.
    """

    def __init__(
        self, notifier: DingTalkNotifier, record: Callable[[int, StepLog], None],
        failure_sent: Callable[[int], bool] = lambda kandidat_id: False,
    ) -> None:  # fmt: skip
        from concurrent.futures import ThreadPoolExecutor

        self.notifier, self.record, self.failure_sent = notifier, record, failure_sent
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dingtalk")
        self._pending: list = []

    def submit(self, kandidat_id: int, notice: Notice | None) -> None:
        """Masukkan ke antrean; tidak pernah melempar exception ke pemanggil."""
        self._pending = [f for f in self._pending if not f.done()]
        self._pending.append(self._pool.submit(self._run, kandidat_id, notice))

    def skip(self, kandidat_id: int, step: str, catatan: str) -> None:
        """Catat notifikasi yang sengaja tidak dikirim (urut bersama kiriman lain)."""
        self._pending = [f for f in self._pending if not f.done()]
        log_entry = StepLog(step, "dilewati", 0.0, catatan=catatan)
        self._pending.append(self._pool.submit(self._record, kandidat_id, log_entry))

    def _run(self, kandidat_id: int, notice: Notice | None) -> None:
        try:
            if notice is not None and notice.gagal and self.failure_sent(kandidat_id):
                step = StepLog(FAILURE_STEP, "dilewati", 0.0, catatan="sudah pernah dikirim")
            else:
                step = self.notifier.send(notice)
        except Exception as exc:  # noqa: BLE001 - jaga-jaga; send() sendiri tidak melempar
            name = notice.step if notice is not None else STEP
            step = StepLog(name, "gagal", 0.0, catatan=f"gagal: {type(exc).__name__}")
        self._record(kandidat_id, step)

    def _record(self, kandidat_id: int, step: StepLog) -> None:
        try:
            self.record(kandidat_id, step)
        except Exception as exc:  # noqa: BLE001
            log.warning("jejak notifikasi kandidat %s tidak tersimpan: %s",
                        kandidat_id, type(exc).__name__)  # fmt: skip

    def drain(self, timeout: float | None = None) -> None:
        """Tunggu semua notifikasi di antrean selesai (test dan saat app berhenti)."""
        from concurrent.futures import wait

        wait(list(self._pending), timeout=timeout)
