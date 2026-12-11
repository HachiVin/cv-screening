"""Worker antrean: memproses CV yang sudah diterima /ingest (PRD 3, sejak batch E).

/ingest hanya memeriksa (API key, format, lowongan, duplikat), menyimpan berkas di
antrean Postgres, lalu menjawab 202. Worker (thread di proses app, sebanyak
WORKER_COUNT) mengambil CV satu per satu dengan SELECT ... FOR UPDATE SKIP LOCKED
(screening/db.py), menjalankan pipeline, menyimpan hasil, mengirim notifikasi, dan
untuk sumber folder memindahkan berkas ke diproses/ atau gagal/.

`process_job` tidak pernah melempar: setiap kegagalan disimpan sebagai status kandidat.
Bila app mati di tengah proses, CV tetap 'sedang diproses' di antrean dan dikembalikan
ke antrean saat start berikutnya (`Repository.recover_stale`).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from app.demo import DemoMask, anonymize_notice, mask_for_detail
from app.hr import failure_text
from app.hr_detail import notification_text
from app.inbox import InboxFileError, move_file
from app.views import display_name
from screening.db import Job
from screening.extract import DeadlineExceededError, QuotaExceededError, RequestTooLargeError
from screening.notify import (
    FAILURE_STEP,
    Notice,
    NotificationQueue,
    failure_notice,
    success_notice,
)
from screening.pipeline import (
    InvalidPdfError,
    NeedsOcrError,
    PipelineContext,
    PipelineResult,
    StepLog,
    StepRecorder,
    UnsupportedFormatError,
    run_pipeline,
)

if TYPE_CHECKING:
    from app.main import AppState

log = logging.getLogger(__name__)

IDLE_SECONDS = 2.0  # jeda memeriksa antrean bila kosong (dibangunkan lebih cepat oleh /ingest)
DEFAULT_RETRY_AFTER = 30.0  # detik bila Groq tidak memberi Retry-After


class AttemptsExhaustedError(RuntimeError):
    """CV sudah terlalu sering diambil worker tanpa selesai."""


FAILURE_REASONS: dict[str, str] = {
    QuotaExceededError.__name__: "kuota LLM habis (429) setelah beberapa percobaan",
    RequestTooLargeError.__name__: "CV terlalu panjang untuk satu permintaan LLM (413)",
    AttemptsExhaustedError.__name__: "melebihi batas percobaan pemrosesan",
    DeadlineExceededError.__name__: "melebihi batas waktu pemrosesan",
    NeedsOcrError.__name__: "PDF tanpa teks yang terbaca, juga lewat OCR",
    UnsupportedFormatError.__name__: "format berkas tidak didukung (hanya PDF atau DOCX)",
    InvalidPdfError.__name__: "berkas bukan PDF/DOCX yang bisa dibaca",
}
INTERNAL_REASON = "kesalahan internal; lihat jejak langkah di dashboard"


def failure_reason(error: str | None) -> str | None:
    """Alasan gagal untuk HR/n8n dari kolom error ("NamaKelas: pesan"), tanpa pesan teknis
    (pesan teknis bisa memuat isi CV)."""
    if not error:
        return None
    return FAILURE_REASONS.get(error.split(":", 1)[0], INTERNAL_REASON)


class WorkerPool:
    """Sejumlah thread yang mengambil dan memproses CV dari antrean."""

    def __init__(
        self, claim: Callable[[str], Job | None], process: Callable[[Job], None], count: int,
        idle_seconds: float = IDLE_SECONDS,
    ) -> None:  # fmt: skip
        self._claim, self._process, self.count = claim, process, count
        self._idle = idle_seconds
        self._wake, self._stop = threading.Event(), threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        """Jalankan `count` thread worker (0 = tidak ada; dipakai test)."""
        for i in range(self.count):
            thread = threading.Thread(target=self._loop, args=(f"worker-{i + 1}",), daemon=True)
            thread.start()
            self._threads.append(thread)

    def wake(self) -> None:
        """Bangunkan worker yang sedang menunggu (dipanggil setelah CV masuk antrean)."""
        self._wake.set()

    def stop(self, timeout: float = 30.0) -> None:
        """Hentikan thread setelah CV yang sedang diproses selesai."""
        self._stop.set()
        self._wake.set()
        for thread in self._threads:
            thread.join(timeout)

    def run_once(self, name: str) -> bool:
        """Ambil dan proses satu CV. False bila tidak ada CV yang siap."""
        job = self._claim(name)
        if job is None:
            return False
        self._process(job)
        return True

    def run_until_empty(self, name: str = "worker-uji") -> int:
        """Proses semua CV yang siap di thread pemanggil (test). Kembalikan jumlahnya."""
        done = 0
        while self.run_once(name):
            done += 1
        return done

    def _loop(self, name: str) -> None:
        while not self._stop.is_set():
            try:
                worked = self.run_once(name)
            except Exception:  # mis. database sesaat tidak bisa dihubungi
                log.exception("%s: gagal mengambil CV dari antrean", name)
                worked = False
            if not worked:
                self._wake.wait(self._idle)
                self._wake.clear()


def process_job(state: AppState, notifications: NotificationQueue, job: Job) -> None:
    """Jalankan pipeline untuk satu CV dari antrean dan simpan hasil atau kegagalannya."""
    criteria = state.repo.get_criteria(job.lowongan_id)
    deadline = time.monotonic() + state.pipeline_timeout
    rec = StepRecorder(deadline)
    try:
        if criteria is None:
            raise RuntimeError(f"lowongan '{job.lowongan_id}' tidak dikenal")
        if job.percobaan > state.max_attempts:  # mis. app berulang kali mati saat memproses
            raise AttemptsExhaustedError(f"sudah diambil {job.percobaan - 1} kali")
        ctx = PipelineContext(
            criteria, lambda: state.client_factory(deadline), state.embedder, state.cache_dir,
            _stem(job.nama_file), deadline=deadline, ocr=state.ocr,
        )  # fmt: skip
        result = run_pipeline(job.data, ctx, rec)
    except Exception as exc:
        if _retryable(exc) and job.percobaan < state.max_attempts:
            _requeue(state, notifications, job, rec.steps, exc)
            return
        _fail(state, notifications, job, rec.steps, exc, criteria.lowongan if criteria else "")
        return
    _succeed(state, notifications, job, rec.steps, result, ctx)


def _retryable(exc: Exception) -> bool:
    """429 (kuota per menit) layak diulang; 413 (satu permintaan terlalu besar) tidak."""
    return isinstance(exc, QuotaExceededError) and not isinstance(exc, RequestTooLargeError)


def _requeue(
    state: AppState, notifications: NotificationQueue, job: Job, steps: list[StepLog],
    exc: QuotaExceededError,
) -> None:  # fmt: skip
    """429: CV kembali ke antrean dengan jeda Retry-After, BUKAN gagal. Notifikasi gagal
    hanya dikirim bila gagal permanen (setelah `max_attempts` percobaan)."""
    delay = max(exc.retry_after or DEFAULT_RETRY_AFTER, 1.0)
    note = (f"kuota LLM (429) pada percobaan {job.percobaan}/{state.max_attempts}; "
            f"dicoba lagi setelah {delay:.0f} detik")  # fmt: skip
    state.repo.save_steps(job.kandidat_id, [*steps, StepLog("antre_ulang", "ok", 0.0,
                                                            catatan=note)])  # fmt: skip
    state.repo.requeue_job(job.kandidat_id, delay, note)
    notifications.skip(job.kandidat_id, FAILURE_STEP, f"{note}; notifikasi hanya bila gagal "
                                                       "permanen")  # fmt: skip


def _succeed(
    state: AppState, notifications: NotificationQueue, job: Job, steps: list[StepLog],
    result: PipelineResult, ctx: PipelineContext,
) -> None:  # fmt: skip
    state.repo.save_success(job.kandidat_id, job.nama_file, result)
    state.repo.save_steps(job.kandidat_id, [*steps, *_move_inbox_file(state, job, "diproses")])
    detail = state.repo.get_candidate(job.kandidat_id)
    notice = stored_notice(detail, state.demo) if detail else None
    notifications.submit(job.kandidat_id, notice)


def stored_notice(detail: dict, demo: bool) -> Notice | None:
    """Notifikasi dari hasil TERSIMPAN, dengan teks yang sama dengan dashboard
    (hr_detail.notification_text); dalam mode demo disamarkan seperti dashboard."""
    score = detail["skor"]
    hr_text = notification_text(detail)
    notice = success_notice(
        detail["kandidat"]["id"], display_name((detail.get("pribadi") or {}).get("nama")),
        detail["kriteria"].lowongan, float(score["total"]), score["kategori"], score["tanda"],
        hr_text,
    )  # fmt: skip
    return anonymize_notice(notice, mask_for_detail(detail)) if demo else notice


def _demo_mask(job: Job, result: PipelineResult | None = None) -> DemoMask:
    """Pengganti mode demo dari hasil pipeline (sebelum/tanpa membaca database)."""
    if result is None:
        return DemoMask.build(job.kandidat_id, job.nama_file, {}, [])
    found = result.masked.found
    personal = {"nama": found.names, "email": found.emails, "telepon": found.phones,
                "tanggal_lahir": found.birth_dates, "alamat": found.addresses,
                "link": found.links}  # fmt: skip
    experiences = [e.model_dump() for e in result.extraction.data.experiences]
    return DemoMask.build(job.kandidat_id, job.nama_file, personal, experiences)


def _fail(
    state: AppState, notifications: NotificationQueue, job: Job, steps: list[StepLog],
    exc: Exception, vacancy: str,
) -> None:  # fmt: skip
    if not isinstance(exc, FAILURE_TUPLE):
        log.exception("pipeline gagal untuk kandidat %s", job.kandidat_id, exc_info=exc)
    error = f"{type(exc).__name__}: {exc}"
    moved = _move_inbox_file(state, job, "gagal")
    state.repo.save_failure(job.kandidat_id, error, [*steps, *moved])
    reason, advice = failure_text(error)
    notice = failure_notice(job.kandidat_id, job.nama_file, vacancy, reason, advice)
    if state.demo:
        notice = anonymize_notice(notice, _demo_mask(job))
    notifications.submit(job.kandidat_id, notice)


FAILURE_TUPLE = (QuotaExceededError, DeadlineExceededError, NeedsOcrError, InvalidPdfError,
                 AttemptsExhaustedError)  # fmt: skip


def _move_inbox_file(state: AppState, job: Job, target: str) -> list[StepLog]:
    """CV dari folder dipindah ke diproses/ atau gagal/ oleh worker (bukan n8n)."""
    if job.sumber != "folder" or state.inbox_dir is None:
        return []
    started = time.perf_counter()
    try:
        moved = move_file(state.inbox_dir, job.lowongan_id, job.nama_file, target)
    except (InboxFileError, FileNotFoundError, OSError) as exc:
        note = "berkas tidak ada di inbox" if isinstance(exc, FileNotFoundError) else str(exc)
        return [StepLog("pindah_berkas", "gagal", _since(started), catatan=note[:200])]
    return [StepLog("pindah_berkas", "ok", _since(started),
                    catatan=f"ke {target}/" + (" (nama diberi nomor)" if moved.name !=
                                                job.nama_file else ""))]  # fmt: skip


def _since(started: float) -> float:
    return round(time.perf_counter() - started, 2)


def _stem(name: str) -> str:
    from pathlib import Path

    return Path(name or "cv").stem
