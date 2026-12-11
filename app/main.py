"""FastAPI: /ingest, /health, dan dashboard HR (app/dashboard.py).

Setelah hasil (atau kegagalan) tersimpan, notifikasi DingTalk dimasukkan ke antrean
latar (screening/notify.py); kegagalan kirim tidak memengaruhi respons /ingest.

/ingest berjalan sinkron (PoC). Batas waktunya PIPELINE_TIMEOUT detik: jeda 429
Groq dan timeout HTTP tidak boleh melewati batas itu (lihat GroqClient.deadline).
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse

from app.auth import require_dashboard_login
from app.dashboard import router as dashboard_router
from app.inbox import router as inbox_router
from app.views import display_name
from screening.db import Repository
from screening.deletion import FileLocations, run_retention
from screening.embed import Embedder
from screening.extract import DeadlineExceededError, LlmClient, QuotaExceededError
from screening.interview import jobs_from_result, suggest_questions, top_questions
from screening.language import backfill_languages
from screening.notify import (
    FAILURE_STEP,
    DingTalkConfig,
    DingTalkNotifier,
    NotificationQueue,
    failure_notice,
    success_notice,
)
from screening.pdf_reader import OcrFn, default_ocr
from screening.pipeline import (
    InvalidPdfError,
    NeedsOcrError,
    PipelineContext,
    StepRecorder,
    UnsupportedFormatError,
    run_pipeline,
)

log = logging.getLogger(__name__)

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_ATTEMPTS = 10  # batas wajar untuk field percobaan/maks_percobaan dari n8n
SOURCES = ("form", "folder")


@dataclass
class AppState:
    """Semua dependensi API; diganti versi palsu di test."""

    repo: Repository
    api_key: str
    client_factory: Callable[[float | None], LlmClient]  # argumen: deadline
    embedder: Embedder | None
    pipeline_timeout: float
    cache_dir: Path | None = None
    inbox_dir: Path | None = None  # folder intake untuk /inbox/pindah
    dashboard_user: str = field(default="", repr=False)  # kosong = dashboard 503
    dashboard_password: str = field(default="", repr=False)
    notifier: DingTalkNotifier = field(
        default_factory=lambda: DingTalkNotifier(DingTalkConfig())  # tidak dikonfigurasi
    )
    retention_days: int | None = None  # None = retensi nonaktif
    ocr: OcrFn | None = None  # OCR Tesseract untuk halaman PDF tanpa teks

    @property
    def file_locations(self) -> FileLocations:
        """Folder berkas yang ikut dibersihkan saat data kandidat dihapus."""
        return FileLocations(self.cache_dir, self.inbox_dir)


def create_app(state: AppState | None = None) -> FastAPI:
    """Buat aplikasi. Tanpa `state`, dependensi dibaca dari .env saat start."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.deps = deps_ = state or _production_state()
        app.state.notifications = NotificationQueue(
            deps_.notifier,
            lambda kandidat_id, step: deps_.repo.save_steps(kandidat_id, [step]),
            deps_.repo.failure_notified,
        )
        yield
        app.state.notifications.drain(timeout=90)

    app = FastAPI(title="CV Screening", lifespan=lifespan)
    app.add_api_route("/health", health, methods=["GET"])
    app.add_api_route("/ingest", ingest, methods=["POST"], dependencies=[Depends(require_api_key)])
    app.include_router(inbox_router, dependencies=[Depends(require_api_key)])
    app.add_api_route("/retensi/jalankan", run_retention_now, methods=["POST"],
                      dependencies=[Depends(require_api_key)])  # fmt: skip
    app.include_router(dashboard_router, dependencies=[Depends(require_dashboard_login)])
    return app


def _production_state() -> AppState:
    from screening.config import ROOT, load_app_settings, load_dingtalk_config, load_settings
    from screening.db import PostgresRepository
    from screening.embed import E5Embedder, embedding_available
    from screening.extract import GroqClient

    settings, llm = load_app_settings(), load_settings()
    repo = PostgresRepository(settings.database_url)
    repo.apply_schema(ROOT / "sql" / "schema.sql")
    log.info("kriteria dimuat: %s", repo.load_criteria_dir(settings.criteria_dir))
    log.info("bahasa CV diisi ulang (tanpa LLM): %d kandidat", backfill_languages(repo))
    embedder = E5Embedder() if embedding_available() else None
    if embedder is not None:
        embedder.encode(["query: pemanasan model"])  # unduh/muat model sekali saat start

    def factory(deadline: float | None) -> LlmClient:
        return GroqClient(llm.groq_api_key, llm.llm_model, deadline=deadline)

    ocr = default_ocr()
    log.info("OCR: %s", "Tesseract tersedia" if ocr else "tidak tersedia")
    dingtalk = load_dingtalk_config()
    log.info("notifikasi DingTalk: %s", "aktif" if dingtalk.configured else "tidak dikonfigurasi")
    log.info("retensi: %s", f"{settings.retention_days} hari" if settings.retention_days
             else "nonaktif")  # fmt: skip
    return AppState(
        repo, settings.ingest_api_key, factory, embedder, settings.pipeline_timeout,
        settings.llm_cache_dir, settings.inbox_dir, settings.dashboard_user,
        settings.dashboard_password, DingTalkNotifier(dingtalk),
        retention_days=settings.retention_days, ocr=ocr,
    )  # fmt: skip


def run_retention_now(request: Request) -> dict:
    """Jalankan retensi (dipanggil workflow n8n "Retensi Harian"). Kosong = nonaktif."""
    state = deps(request)
    deleted = run_retention(state.repo, state.file_locations, state.retention_days)
    if deleted:
        log.info("retensi: %d kandidat dihapus", len(deleted))
    return {"aktif": state.retention_days is not None, "hari": state.retention_days,
            "dihapus": len(deleted), "kandidat_id": deleted}  # fmt: skip


def deps(request: Request) -> AppState:
    """Dependensi aplikasi yang aktif."""
    return request.app.state.deps


def require_api_key(request: Request, x_api_key: Annotated[str | None, Header()] = None) -> None:
    """Tolak permintaan tanpa header X-API-Key yang benar."""
    expected = deps(request).api_key
    if not x_api_key or not secrets.compare_digest(x_api_key.encode(), expected.encode()):
        raise HTTPException(401, "API key tidak valid")


def health(request: Request) -> dict:
    """Status layanan dan database."""
    state = deps(request)
    database = state.repo.ping()
    return {"status": "ok" if database else "degraded", "database": database,
            "embedding": state.embedder is not None}  # fmt: skip


def ingest(
    request: Request,
    file: Annotated[UploadFile, File()],
    lowongan_id: Annotated[str, Form()],
    sumber: Annotated[str, Form()],
    percobaan: Annotated[int, Form()] = 1,
    maks_percobaan: Annotated[int, Form()] = 1,
) -> JSONResponse:
    """Terima satu CV, jalankan seluruh pipeline, simpan, dan kembalikan hasilnya.

    `percobaan`/`maks_percobaan` (mulai 1) dikirim n8n saat mengulang karena 429.
    Tanpa field ini, kiriman dianggap percobaan terakhir.
    """
    state = deps(request)
    if sumber not in SOURCES:
        raise HTTPException(422, f"sumber harus salah satu dari {SOURCES}")
    if not 1 <= percobaan <= maks_percobaan <= MAX_ATTEMPTS:
        raise HTTPException(422, f"percobaan harus 1..maks_percobaan (maks. {MAX_ATTEMPTS})")
    data = file.file.read(MAX_FILE_BYTES + 1)
    if not data or len(data) > MAX_FILE_BYTES:
        raise HTTPException(422, "file kosong atau lebih dari 10 MB")
    criteria = state.repo.get_criteria(lowongan_id)
    if criteria is None:
        raise HTTPException(404, f"lowongan '{lowongan_id}' tidak dikenal")
    digest = hashlib.sha256(data).hexdigest()
    kandidat_id = _claim_candidate(state.repo, lowongan_id, sumber, digest)
    deadline = time.monotonic() + state.pipeline_timeout
    ctx = PipelineContext(
        criteria, lambda: state.client_factory(deadline), state.embedder, state.cache_dir,
        Path(file.filename or "cv").stem, deadline=deadline, ocr=state.ocr,
    )  # fmt: skip
    queue: NotificationQueue = request.app.state.notifications
    attempt = (percobaan, maks_percobaan)
    return _run_and_save(state, queue, kandidat_id, data, file.filename or "", ctx, attempt)


def _claim_candidate(repo: Repository, lowongan_id: str, sumber: str, digest: str) -> int:
    """Buat kandidat; tolak duplikat (409). Kandidat yang dulu gagal boleh diproses ulang."""
    existing = repo.find_candidate(lowongan_id, digest)
    if existing is not None:
        kandidat_id, status = existing
        if status != "gagal":
            raise HTTPException(
                409, {"pesan": "CV ini sudah pernah dikirim", "kandidat_id": kandidat_id,
                      "status": status},
            )  # fmt: skip
        repo.restart_candidate(kandidat_id, sumber)
        return kandidat_id
    try:
        return repo.create_candidate(lowongan_id, sumber, digest)
    except Exception as exc:  # balapan dua kiriman bersamaan: UNIQUE di database
        if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
            raise HTTPException(409, {"pesan": "CV ini sudah pernah dikirim"}) from exc
        raise


def _run_and_save(
    state: AppState, queue: NotificationQueue, kandidat_id: int, data: bytes, filename: str,
    ctx: PipelineContext, attempt: tuple[int, int] = (1, 1),
) -> JSONResponse:  # fmt: skip
    rec, vacancy = StepRecorder(ctx.deadline), ctx.criteria.lowongan
    try:
        result = run_pipeline(data, ctx, rec)
    except Exception as exc:
        state.repo.save_failure(kandidat_id, f"{type(exc).__name__}: {exc}", rec.steps)
        _notify_failure(queue, kandidat_id, filename, vacancy, exc, attempt)
        raise _http_error(exc, kandidat_id) from exc
    state.repo.save_success(kandidat_id, filename, result)
    state.repo.save_steps(kandidat_id, rec.steps)
    score = result.score
    name = display_name(result.masked.found.names)
    jobs = jobs_from_result(result.extraction.data.experiences,
                            [x.label for x in result.assessment.labels])  # fmt: skip
    names = {k.id: k.nama for k in ctx.criteria.kompetensi}
    values = {c.id: c.nilai for c in result.assessment.competencies}
    questions = top_questions(suggest_questions(score.flags, jobs, names, values))
    queue.submit(kandidat_id, success_notice(
        kandidat_id, name, vacancy, score.total, score.category, score.flags, score.reasons,
        questions,
    ))  # fmt: skip
    return JSONResponse({
        "kandidat_id": kandidat_id, "kategori": score.category, "skor": score.total,
        "tanda": score.flags,
    })  # fmt: skip


def _notify_failure(
    queue: NotificationQueue, kandidat_id: int, filename: str, vacancy: str, exc: Exception,
    attempt: tuple[int, int],
) -> None:  # fmt: skip
    """Notifikasi gagal: 429 hanya pada percobaan terakhir; selain itu langsung.

    Batas 1 pesan per kandidat dicek di antrean (failure_notified).
    """
    current, maximum = attempt
    if isinstance(exc, QuotaExceededError) and current < maximum:
        note = f"429 pada percobaan {current}/{maximum}; notifikasi hanya di percobaan terakhir"
        queue.skip(kandidat_id, FAILURE_STEP, note)
        return
    queue.submit(kandidat_id, failure_notice(kandidat_id, filename, vacancy, _failure_reason(exc)))


def _failure_reason(exc: Exception) -> str:
    """Alasan gagal untuk notifikasi HR, tanpa pesan teknis (bisa memuat isi CV)."""
    if isinstance(exc, QuotaExceededError):
        return "kuota LLM habis (429); n8n akan mencoba ulang"
    if isinstance(exc, DeadlineExceededError):
        return "melebihi batas waktu pemrosesan"
    if isinstance(exc, NeedsOcrError):
        return "PDF tanpa teks yang terbaca, juga lewat OCR"
    if isinstance(exc, UnsupportedFormatError):
        return "format berkas tidak didukung (hanya PDF atau DOCX)"
    if isinstance(exc, InvalidPdfError):
        return "berkas bukan PDF/DOCX yang bisa dibaca"
    return "kesalahan internal; lihat jejak langkah di dashboard"


def _http_error(exc: Exception, kandidat_id: int) -> HTTPException:
    """Petakan kegagalan pipeline ke status HTTP."""
    detail = {"pesan": str(exc), "kandidat_id": kandidat_id}
    if isinstance(exc, QuotaExceededError):
        headers = {"Retry-After": str(int(exc.retry_after))} if exc.retry_after else None
        return HTTPException(429, detail, headers=headers)
    if isinstance(exc, DeadlineExceededError):
        return HTTPException(504, detail)
    if isinstance(exc, NeedsOcrError | InvalidPdfError):
        return HTTPException(422, detail)
    log.exception("pipeline gagal untuk kandidat %s", kandidat_id)
    return HTTPException(500, {"pesan": "kesalahan internal", "kandidat_id": kandidat_id})


app = create_app()
