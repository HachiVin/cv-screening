"""Dashboard HR: daftar kandidat, detail, keputusan HR, kriteria (hanya baca), ekspor CSV.

Tanpa login: port app hanya dibuka di 127.0.0.1 (PRD 2: login di luar PoC).
Data pribadi asli tampil di sini untuk HR, tetapi tidak pernah dikirim ke LLM.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from app import views
from app.auth import require_same_origin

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


@router.get("/", response_class=HTMLResponse)
def index(request: Request, kategori: str = "", tanda: str = "", urut: str = "skor_turun"):
    """Daftar kandidat dengan filter kategori/tanda dan urutan skor."""
    done, other = views.candidate_rows(_repo(request).list_candidates(), kategori, tanda, urut)
    return templates.TemplateResponse(request, "index.html", {
        "kandidat": done, "lainnya": other, "kategori": kategori, "tanda": tanda, "urut": urut,
    })  # fmt: skip


@router.get("/kandidat/{kandidat_id}", response_class=HTMLResponse)
def detail(request: Request, kandidat_id: int):
    """Detail satu kandidat."""
    return _render_detail(request, kandidat_id)


@router.post("/kandidat/{kandidat_id}/keputusan", dependencies=[Depends(require_same_origin)])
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


def _render_detail(request: Request, kandidat_id: int, errors: list[str] | None = None,
                   form: dict | None = None, status_code: int = 200) -> HTMLResponse:  # fmt: skip
    detail_data = _repo(request).get_candidate(kandidat_id)
    if detail_data is None:
        raise HTTPException(404, "kandidat tidak ditemukan")
    context = {**views.detail_view(detail_data), "errors": errors or [], "form": form or {}}
    return templates.TemplateResponse(request, "detail.html", context, status_code=status_code)


@router.get("/kriteria", response_class=HTMLResponse)
def criteria(request: Request):
    """Kriteria lowongan dari tabel lowongan. Hanya baca: diubah lewat file JSON."""
    return templates.TemplateResponse(
        request, "kriteria.html", {"lowongan": _repo(request).list_vacancies()}
    )


@router.get("/ekspor.csv")
def export(request: Request) -> Response:
    """CSV hasil screening termasuk keputusan HR (nama saja, tanpa kontak)."""
    body = views.export_csv(_repo(request).list_candidates())
    return Response(
        "﻿" + body,  # BOM supaya Excel membaca UTF-8
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="hasil_screening.csv"'},
    )
