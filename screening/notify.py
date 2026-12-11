"""Notifikasi DingTalk (custom robot, keamanan Additional Signature).

Yang dikirim: Shortlist, Perlu ditinjau, Tidak lolos bertanda "gerbang di ambang
batas", dan kandidat yang gagal diproses. Tidak lolos biasa tidak dikirim.
Notifikasi gagal maksimal 1 per kandidat (langkah `notifikasi_gagal` berstatus ok);
untuk 429 baru dikirim bila CV gagal permanen setelah MAKS_PERCOBAAN (diputuskan
worker di app/worker.py, bukan n8n).

Bentuk pesan: actionCard, judul tebal "<Kategori>: <Nama>", lalu butir Nama, Lowongan,
Kategori, Skor (49,9), Perlu dikonfirmasi (maks. 3, "+N lainnya"), Alasan utama (satu
frasa), Pertanyaan wawancara yang disarankan (maks. 3, teks dashboard), Saran, dan
tombol "Buka di dashboard". Bila DingTalk menolak
actionCard, dikirim markdown yang sama dengan tautan biasa. Teks HR dibuat dari data
dan fungsi yang sama dengan dashboard (app/hr_detail.notification_text); modul ini
hanya menyusunnya. Tidak ada email, telepon, alamat, atau tautan
pribadi; sisa pola kontak di teks dibersihkan sekali lagi sebelum dikirim.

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
from screening.scoring import CAT_REVIEW, REJECT, SHORTLIST

log = logging.getLogger(__name__)

STEP = "notifikasi"
FAILURE_STEP = "notifikasi_gagal"
BORDERLINE_MARKER = "gerbang di ambang batas"
MAX_PER_MINUTE = 20  # batas DingTalk per robot
ERR_TOO_FAST = 130101  # errcode DingTalk: "send too fast"
ERR_SECURITY = 310000  # errcode DingTalk: tanda tangan/keamanan tidak cocok
BUTTON = "Buka di dashboard"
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


MAX_LABELS = 3  # label "Perlu dikonfirmasi" yang ditulis; sisanya "+N lainnya"


@dataclass(frozen=True)
class Notice:
    """Isi satu notifikasi dalam bahasa HR, sudah tanpa data kontak."""

    kandidat_id: int
    nama: str  # nama kandidat; untuk CV gagal: nama berkas
    lowongan: str
    kategori: str
    skor: float | None
    alasan: str  # frasa alasan kategori; untuk CV gagal: kenapa gagal
    profil: list[str] = field(default_factory=list)  # maks. 3 butir
    konfirmasi: list[str] = field(default_factory=list)  # label "Perlu dikonfirmasi"
    pertanyaan: list[str] = field(default_factory=list)  # teks dashboard; maks. 3 dikirim
    saran: str = ""
    perlu_dicek: bool = False  # Tidak lolos bertanda gerbang di ambang batas
    gagal: bool = False  # True: CV gagal diproses

    @property
    def step(self) -> str:
        return FAILURE_STEP if self.gagal else STEP


# ---------------------------------------------------------------- pemilihan


def should_notify(category: str, flags: list[str]) -> bool:
    """Kategori yang dikirim ke grup HR (hasil sukses)."""
    if category in (SHORTLIST, CAT_REVIEW):
        return True
    return category == REJECT and any(BORDERLINE_MARKER in f.lower() for f in flags)


def success_notice(
    kandidat_id: int, nama: str, lowongan: str, score_total: float, category: str,
    flags: list[str], hr: dict,
) -> Notice | None:  # fmt: skip
    """Notifikasi untuk hasil penilaian, atau None bila kategori tidak dikirim.
    `hr`: profil, alasan, konfirmasi, saran (teks dashboard, hr_detail.notification_text)."""
    if not should_notify(category, flags):
        return None
    return Notice(
        kandidat_id, nama, lowongan, category, score_total, hr.get("alasan", ""),
        profil=list(hr.get("profil", [])), konfirmasi=list(hr.get("konfirmasi", [])),
        saran=hr.get("saran", ""), pertanyaan=list(hr.get("pertanyaan", []))[:MAX_LABELS],
        perlu_dicek=category == REJECT,
    )  # fmt: skip


def failure_notice(kandidat_id: int, nama_file: str, lowongan: str, alasan: str,
                   saran: str = "") -> Notice:  # fmt: skip
    """Notifikasi untuk CV yang gagal diproses: berkas apa, kenapa gagal, dan saran.
    Nama kandidat belum terbaca, jadi kolom `nama` berisi nama berkas."""
    return Notice(kandidat_id, nama_file or "-", lowongan, FAILED, None, alasan, saran=saran,
                  gagal=True)  # fmt: skip


# ---------------------------------------------------------------- pesan


def scrub_contacts(text: str) -> str:
    """Hapus sisa pola email, telepon, dan tautan (lapisan pengaman terakhir)."""
    for pattern in (EMAIL_RE, LINK_RE, PHONE_RE):
        text = pattern.sub("[disamarkan]", text)
    return text


def message_title(notice: Notice) -> str:
    """Judul: "<Kategori>: <Nama>". Tidak lolos yang dikirim selalu bertanda gerbang di
    ambang batas, jadi ditulis "Tidak lolos, perlu dicek"."""
    kind = "Tidak lolos, perlu dicek" if notice.perlu_dicek else notice.kategori
    return f"{kind}: {notice.nama}"


def score_text(value: float | None) -> str:
    """Skor format Indonesia, 1 desimal dengan koma (49,9)."""
    return "-" if value is None else f"{value:.1f}".replace(".", ",")


def labels_list(labels: list[str]) -> list[str]:
    """Maks. 3 label, lalu "+N lainnya"."""
    rest = len(labels) - MAX_LABELS
    return labels[:MAX_LABELS] + ([f"+{rest} lainnya"] if rest > 0 else [])


def _sub(items: list[str], numbered: bool = False) -> str:
    return "".join(f"\n  {f'{i}.' if numbered else '-'} {x}" for i, x in enumerate(items, 1))


def message_blocks(notice: Notice) -> list[str]:
    """Judul tebal lalu butir-butir (struktur lama, bahasa HR), tanpa tombol."""
    who = "Berkas" if notice.gagal else "Nama"
    items = [f"**{who}:** {notice.nama}", f"**Lowongan:** {notice.lowongan}",
             f"**Kategori:** {notice.kategori}"]  # fmt: skip
    if notice.gagal:
        items.append(f"**Alasan utama:** {notice.alasan}")
    else:
        items.append(f"**Skor:** {score_text(notice.skor)}")
        labels = labels_list(notice.konfirmasi) or ["tidak ada"]
        items += [f"**Perlu dikonfirmasi:**{_sub(labels)}", f"**Alasan utama:** {notice.alasan}"]
        if notice.pertanyaan:
            items.append("**Pertanyaan wawancara yang disarankan:**"
                         + _sub(notice.pertanyaan[:MAX_LABELS], numbered=True))  # fmt: skip
    if notice.saran:
        items.append(f"**Saran:** {notice.saran}")
    return [f"**{message_title(notice)}**", "\n".join(f"- {x}" for x in items)]


def detail_link(notice: Notice, dashboard_url: str) -> str:
    return f"{dashboard_url.rstrip('/')}/kandidat/{notice.kandidat_id}"


def message_text(notice: Notice) -> str:
    return scrub_contacts("\n\n".join(b for b in message_blocks(notice) if b))


def render_action_card(notice: Notice, dashboard_url: str) -> dict:
    """Badan JSON actionCard DingTalk dengan satu tombol ke halaman detail."""
    card = {"title": scrub_contacts(message_title(notice)), "text": message_text(notice),
            "btnOrientation": "0", "singleTitle": BUTTON,
            "singleURL": detail_link(notice, dashboard_url)}  # fmt: skip
    return {"msgtype": "actionCard", "actionCard": card}


def render_markdown(notice: Notice, dashboard_url: str) -> dict:
    """Cadangan: markdown yang sama dengan tautan biasa sebagai pengganti tombol."""
    link = f"[{BUTTON}]({detail_link(notice, dashboard_url)})"
    return {
        "msgtype": "markdown",
        "markdown": {
            "title": scrub_contacts(message_title(notice)),
            "text": f"{message_text(notice)}\n\n{link}",
        },
    }


def is_content_rejected(error: str | None) -> bool:
    """DingTalk menerima kiriman tetapi menolak isinya (bukan batas kirim/tanda tangan)."""
    if not error or not error.startswith("errcode "):
        return False
    return error not in (f"errcode {ERR_TOO_FAST}", f"errcode {ERR_SECURITY}")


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
        url = self.config.dashboard_url
        waited, note, error = self._deliver(render_action_card(notice, url))
        if is_content_rejected(error):  # actionCard ditolak: markdown yang sama
            extra, note, error = self._deliver(render_markdown(notice, url))
            waited, note = waited + extra, f"{note} (markdown cadangan)"
        status = "ok" if error is None else "gagal"
        return StepLog(notice.step, status, time.monotonic() - start, jeda_429_detik=waited,
                       catatan=note if error is None else f"gagal: {error}")  # fmt: skip

    def _deliver(self, message: dict) -> tuple[float, str, str | None]:
        """Kirim + satu kali coba ulang: (lama menunggu, catatan, error atau None)."""
        body, waited, error = json.dumps(message).encode(), 0.0, None
        for attempt in range(2):
            waited += self.limiter.acquire()
            error = self._attempt(body)
            if error is None:
                return waited, "berhasil" if attempt == 0 else "berhasil setelah coba ulang", None
            if attempt == 0:
                self.sleep(60.0 if error == f"errcode {ERR_TOO_FAST}" else self.retry_delay)
        return waited, "", error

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
