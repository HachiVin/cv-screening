"""FastAPI: /ingest, /health, dan dashboard HR (app/dashboard.py).

/ingest memeriksa API key, format berkas, lowongan, dan duplikat secara langsung, lalu
menyimpan CV di antrean Postgres dan menjawab 202 + id kandidat. Pemrosesan dilakukan
worker (app/worker.py, WORKER_COUNT thread); statusnya bisa dilihat di
GET /kandidat/{id}/status. Batas waktu satu CV di worker: PIPELINE_TIMEOUT detik.

Setelah hasil (atau kegagalan) tersimpan, notifikasi DingTalk dimasukkan ke antrean
latar (screening/notify.py); kegagalan kirim tidak memengaruhi pemrosesan.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import KW_ONLY, dataclass, field
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.auth import LoginRequired, LoginThrottle, require_dashboard_login
from app.dashboard import router as dashboard_router
from app.inbox import router as inbox_router
from app.login import router as login_router
from app.worker import WorkerPool, failure_reason, process_job
from screening.db import DONE, FAILED, Repository
from screening.deletion import FileLocations, run_retention
from screening.docx_reader import DOC, DOCX, PDF, detect_format
from screening.embed import Embedder
from screening.extract import LlmClient
from screening.language import backfill_languages
from screening.notify import DingTalkConfig, DingTalkNotifier, NotificationQueue
from screening.pdf_reader import OcrFn, default_ocr

log = logging.getLogger(__name__)

MAX_FILE_BYTES = 10 * 1024 * 1024
SOURCES = ("form", "folder")
STALE_MARGIN = 60.0  # detik di atas PIPELINE_TIMEOUT sebelum CV dianggap macet


@dataclass
class AppState:
    """Semua dependensi API; diganti versi palsu di test."""

    repo: Repository
    api_key: str
    client_factory: Callable[[float | None], LlmClient]  # argumen: deadline
    embedder: Embedder | None
    pipeline_timeout: float
    # Mulai di sini hanya lewat nama: menambah field tidak bisa menggeser argumen posisi.
    _: KW_ONLY
    cache_dir: Path | None = None
    inbox_dir: Path | None = None  # folder intake untuk /inbox/pindah
    dashboard_user: str = field(default="", repr=False)  # kosong = dashboard 503
    dashboard_password: str = field(default="", repr=False)
    session_secret: str = field(default="", repr=False)  # SESSION_SECRET; kosong = 503
    clock: Callable[[], float] = time.time  # waktu sesi dan penguncian login (diganti di test)
    notifier: DingTalkNotifier = field(
        default_factory=lambda: DingTalkNotifier(DingTalkConfig())  # tidak dikonfigurasi
    )
    retention_days: int | None = None  # None = retensi nonaktif
    ocr: OcrFn | None = None  # OCR Tesseract untuk halaman PDF tanpa teks
    worker_count: int = 0  # 0 = tanpa thread worker (test memproses antrean sendiri)
    max_attempts: int = 5  # 429 berturut-turut sebelum CV gagal permanen
    demo: bool = False  # DEMO_ANONIM: dashboard, CSV, dan DingTalk tanpa nama asli

    @property
    def file_locations(self) -> FileLocations:
        """Folder berkas yang ikut dibersihkan saat data kandidat dihapus."""
        return FileLocations(self.cache_dir, self.inbox_dir)


def create_app(state: AppState | None = None) -> FastAPI:
    """Buat aplikasi. Tanpa `state`, dependensi dibaca dari .env saat start."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.deps = deps_ = state or _production_state()
        app.state.login_throttle = LoginThrottle(deps_.clock)
        app.state.notifications = notifications = NotificationQueue(
            deps_.notifier,
            lambda kandidat_id, step: deps_.repo.save_steps(kandidat_id, [step]),
            deps_.repo.failure_notified,
        )
        recovered = deps_.repo.recover_stale(deps_.pipeline_timeout + STALE_MARGIN)
        if recovered:
            log.info("antrean: %d CV macet dikembalikan ke antrean", recovered)
        app.state.workers = workers = WorkerPool(
            deps_.repo.claim_job, lambda job: process_job(deps_, notifications, job),
            deps_.worker_count,
        )  # fmt: skip
        workers.start()
        log.info("worker antrean: %d", deps_.worker_count)
        yield
        workers.stop(timeout=deps_.pipeline_timeout)
        notifications.drain(timeout=90)

    app = FastAPI(title="CV Screening", lifespan=lifespan)
    app.add_api_route("/health", health, methods=["GET"])
    app.add_api_route("/ingest", ingest, methods=["POST"], status_code=202,
                      dependencies=[Depends(require_api_key)])  # fmt: skip
    app.add_api_route("/kandidat/{kandidat_id}/status", candidate_status, methods=["GET"],
                      dependencies=[Depends(require_api_key)])  # fmt: skip
    app.include_router(inbox_router, dependencies=[Depends(require_api_key)])
    app.add_api_route("/retensi/jalankan", run_retention_now, methods=["POST"],
                      dependencies=[Depends(require_api_key)])  # fmt: skip
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    app.include_router(login_router)
    app.include_router(dashboard_router, dependencies=[Depends(require_dashboard_login)])
    app.add_exception_handler(LoginRequired, _to_login)
    return app


def _to_login(request: Request, exc: LoginRequired) -> RedirectResponse:
    """Belum login atau sesi kedaluwarsa: ke /login, lalu kembali ke halaman tadi."""
    from urllib.parse import quote

    return RedirectResponse(f"/login?next={quote(exc.next_path, safe='')}", status_code=303)


def _production_state() -> AppState:
    from screening.config import ROOT, load_app_settings, load_dingtalk_config, load_settings
    from screening.db import PostgresRepository
    from screening.embed import E5Embedder, embedding_available
    from screening.extract import GroqClient
    from screening.rate_limit import RateLimitedClient, TokenRateLimiter

    settings, llm = load_app_settings(), load_settings()
    repo = PostgresRepository(settings.database_url)
    repo.apply_schema(ROOT / "sql" / "schema.sql")
    log.info("kriteria dimuat: %s", repo.load_criteria_dir(settings.criteria_dir))
    log.info("bahasa CV diisi ulang (tanpa LLM): %d kandidat", backfill_languages(repo))
    embedder = E5Embedder() if embedding_available() else None
    if embedder is not None:
        embedder.encode(["query: pemanasan model"])  # unduh/muat model sekali saat start

    limiter = TokenRateLimiter(settings.groq_tpm, settings.groq_rpm)  # bersama semua worker
    log.info("pengatur laju Groq: %d token/menit, %d permintaan/menit", limiter.tpm, limiter.rpm)

    def factory(deadline: float | None) -> LlmClient:
        groq = GroqClient(llm.groq_api_key, llm.llm_model, deadline=deadline,
                          rate_limit_retries=0)  # 429 -> kembali ke antrean  # fmt: skip
        return RateLimitedClient(groq, limiter, deadline)

    ocr = default_ocr()
    log.info("OCR: %s", "Tesseract tersedia" if ocr else "tidak tersedia")
    dingtalk = load_dingtalk_config()
    log.info("notifikasi DingTalk: %s", "aktif" if dingtalk.configured else "tidak dikonfigurasi")
    log.info("retensi: %s", f"{settings.retention_days} hari" if settings.retention_days
             else "nonaktif")  # fmt: skip
    return AppState(
        repo, settings.ingest_api_key, factory, embedder, settings.pipeline_timeout,
        cache_dir=settings.llm_cache_dir, inbox_dir=settings.inbox_dir,
        dashboard_user=settings.dashboard_user, dashboard_password=settings.dashboard_password,
        notifier=DingTalkNotifier(dingtalk), retention_days=settings.retention_days, ocr=ocr,
        worker_count=settings.worker_count, max_attempts=settings.max_attempts,
        demo=settings.demo_anonymous,
        session_secret=settings.session_secret,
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
) -> JSONResponse:
    """Periksa satu CV lalu masukkan ke antrean: 202 + id kandidat.

    Ditolak langsung: sumber tidak sah (422), berkas kosong/terlalu besar atau bukan
    PDF/DOCX (422), lowongan tidak dikenal (404), duplikat (409).
    """
    state = deps(request)
    if sumber not in SOURCES:
        raise HTTPException(422, f"sumber harus salah satu dari {SOURCES}")
    data = file.file.read(MAX_FILE_BYTES + 1)
    if not data or len(data) > MAX_FILE_BYTES:
        raise HTTPException(422, "file kosong atau lebih dari 10 MB")
    _check_format(data)
    if state.repo.get_criteria(lowongan_id) is None:
        raise HTTPException(404, f"lowongan '{lowongan_id}' tidak dikenal")
    digest = hashlib.sha256(data).hexdigest()
    kandidat_id = _enqueue(state.repo, lowongan_id, sumber, digest, data, file.filename or "cv")
    request.app.state.workers.wake()
    return JSONResponse(
        {"kandidat_id": kandidat_id, "status": "antre"}, status_code=202,
        headers={"Location": f"/kandidat/{kandidat_id}/status"},
    )  # fmt: skip


def _check_format(data: bytes) -> None:
    """Format dikenali dari isi berkas (bukan nama); hanya PDF dan DOCX (422)."""
    kind = detect_format(data)
    if kind == DOC:
        raise HTTPException(422, {"pesan": "format .doc lama tidak didukung; simpan ulang "
                                           "sebagai .docx atau PDF"})  # fmt: skip
    if kind not in (PDF, DOCX):
        raise HTTPException(422, {"pesan": "format berkas tidak didukung; kirim PDF atau DOCX"})


def _enqueue(
    repo: Repository, lowongan_id: str, sumber: str, digest: str, data: bytes, filename: str
) -> int:
    """Kandidat baru di antrean; tolak duplikat (409). Kandidat yang dulu gagal diantrekan
    ulang."""
    existing = repo.find_candidate(lowongan_id, digest)
    if existing is not None:
        kandidat_id, status = existing
        if status != FAILED:
            raise HTTPException(
                409, {"pesan": "CV ini sudah pernah dikirim", "kandidat_id": kandidat_id,
                      "status": status},
            )  # fmt: skip
        repo.resubmit(kandidat_id, sumber, data, filename)
        return kandidat_id
    try:
        return repo.enqueue(lowongan_id, sumber, digest, data, filename)
    except Exception as exc:  # balapan dua kiriman bersamaan: UNIQUE di database
        if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
            raise HTTPException(409, {"pesan": "CV ini sudah pernah dikirim"}) from exc
        raise


def candidate_status(request: Request, kandidat_id: int) -> dict:
    """Status pemrosesan satu kandidat (API key). Tanpa data pribadi."""
    row = deps(request).repo.job_status(kandidat_id)
    if row is None:
        raise HTTPException(404, "kandidat tidak ditemukan")
    out: dict = {"kandidat_id": kandidat_id, "status": row["status"]}
    if row.get("percobaan") is not None:
        out["percobaan"] = row["percobaan"]
        out["tersedia_pada"] = row["tersedia_pada"].isoformat() if row["tersedia_pada"] else None
    if row["status"] == DONE:
        out.update(kategori=row["kategori"], skor=row["total"], tanda=row["tanda"])
    elif row["status"] == FAILED:
        out["alasan"] = failure_reason(row["error"])
    elif row.get("error"):
        out["catatan"] = row["error"][:200]  # mis. jeda setelah 429
    return out


app = create_app()
