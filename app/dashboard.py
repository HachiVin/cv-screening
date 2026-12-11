"""Dashboard HR: daftar kandidat, detail, keputusan HR, kriteria (hanya baca), audit,
ekspor CSV.

Semua halaman di sini memerlukan login (form /login, sesi cookie; app/auth.py).
Data pribadi asli tampil di sini untuk HR, tetapi tidak pernah dikirim ke LLM.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from app import demo, views
from app.audit import audit_view
from app.auth import require_csrf, require_same_origin
from screening.db import RUNNING
from screening.deletion import delete_candidate_data

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.globals.update(
    flag_labels=views.FLAG_LABELS,
    categories=views.CATEGORIES,
    decision_labels=views.DECISION_LABELS,
    to_wib=views.to_wib,
)
templates.env.filters["nama"] = views.pretty_name


def _repo(request: Request):
    return request.app.state.deps.repo


def _demo(request: Request) -> bool:
    return request.app.state.deps.demo


@router.get("/", response_class=HTMLResponse)
def index(request: Request, kategori: str = "", tanda: str = "", urut: str = "skor_turun",
          dihapus: str = ""):  # fmt: skip
    """Daftar kandidat dengan filter kategori/tanda dan urutan skor."""
    rows = _repo(request).list_candidates()
    if _demo(request):
        rows = [demo.anonymize_list_row(r) for r in rows]
    done, other = views.candidate_rows(rows, kategori, tanda, urut)
    return templates.TemplateResponse(request, "index.html", {
        "kandidat": done, "lainnya": other, "kategori": kategori, "tanda": tanda, "urut": urut,
        "dihapus": dihapus if dihapus.isdigit() else "", "demo": _demo(request),
    })  # fmt: skip


@router.get("/kandidat/{kandidat_id}", response_class=HTMLResponse)
def detail(request: Request, kandidat_id: int):
    """Detail satu kandidat."""
    return _render_detail(request, kandidat_id)


@router.post("/kandidat/{kandidat_id}/keputusan",
             dependencies=[Depends(require_same_origin), Depends(require_csrf)])  # fmt: skip
async def decide(request: Request, kandidat_id: int):
    """Simpan keputusan HR. Alasan dan nama peninjau wajib; skor sistem tidak berubah."""
    form = {k: str(v) for k, v in (await request.form()).items()}
    decision, errors = views.validate_decision(form)
    repo = _repo(request)
    detail_data = repo.get_candidate(kandidat_id)
    if detail_data is None:
        raise HTTPException(404, "kandidat tidak ditemukan")
    if detail_data["skor"] is None:
        errors.append("Kandidat belum selesai diproses.")
    if errors:
        return _render_detail(request, kandidat_id, errors=errors, form=form, status_code=422)
    repo.add_decision(kandidat_id, decision)
    return RedirectResponse(f"/kandidat/{kandidat_id}#keputusan", status_code=303)


@router.post("/kandidat/{kandidat_id}/hapus",
             dependencies=[Depends(require_same_origin), Depends(require_csrf)])  # fmt: skip
async def delete(request: Request, kandidat_id: int):
    """Hapus data kandidat dari semua tabel, cache LLM, dan inbox; catat audit."""
    form = {k: str(v) for k, v in (await request.form()).items()}
    cleaned, errors = views.validate_deletion(kandidat_id, form)
    target = _repo(request).deletion_target(kandidat_id)
    if target is None:
        raise HTTPException(404, "kandidat tidak ditemukan")
    if target["status"] == RUNNING:
        errors.append("Kandidat masih diproses. Coba lagi setelah selesai.")
    if errors:
        return _render_detail(request, kandidat_id, hapus_errors=errors, hapus_form=cleaned,
                              status_code=422)  # fmt: skip
    state = request.app.state.deps
    delete_candidate_data(state.repo, state.file_locations, kandidat_id,
                          cleaned["oleh"], cleaned["alasan"])  # fmt: skip
    return RedirectResponse(f"/?dihapus={kandidat_id}", status_code=303)


def _render_detail(request: Request, kandidat_id: int, errors: list[str] | None = None,
                   form: dict | None = None, status_code: int = 200,
                   hapus_errors: list[str] | None = None,
                   hapus_form: dict | None = None) -> HTMLResponse:  # fmt: skip
    detail_data = _repo(request).get_candidate(kandidat_id)
    if detail_data is None:
        raise HTTPException(404, "kandidat tidak ditemukan")
    context = {**views.detail_view(detail_data), "errors": errors or [], "form": form or {},
               "hapus_errors": hapus_errors or [], "hapus_form": hapus_form or {}}  # fmt: skip
    if _demo(request):
        context = demo.anonymize_detail(context, detail_data)
    return templates.TemplateResponse(request, "detail.html", context, status_code=status_code)


@router.get("/kriteria", response_class=HTMLResponse)
def criteria(request: Request):
    """Kriteria lowongan dari tabel lowongan. Hanya baca: diubah lewat file JSON."""
    return templates.TemplateResponse(
        request, "kriteria.html", {"lowongan": _repo(request).list_vacancies()}
    )


@router.get("/audit", response_class=HTMLResponse)
def audit(request: Request):
    """Audit: sebaran per bahasa/sumber/format, kesepakatan sistem vs HR, sebaran tanda."""
    return templates.TemplateResponse(
        request, "audit.html", audit_view(_repo(request).list_candidates())
    )


@router.get("/ekspor.csv")
def export(request: Request) -> Response:
    """CSV hasil screening termasuk keputusan HR (nama saja, tanpa kontak)."""
    repo = _repo(request)
    rows = repo.list_candidates()
    details = {r["id"]: repo.get_candidate(r["id"]) or {} for r in rows
               if r["status"] == "selesai"}  # fmt: skip
    questions = {cid: views.interview_questions(d) for cid, d in details.items()}
    if _demo(request):
        rows, questions = demo.anonymize_export(rows, questions, details)
    body = views.export_csv(rows, questions)
    return Response(
        "﻿" + body,  # BOM supaya Excel membaca UTF-8
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="hasil_screening.csv"'},
    )
