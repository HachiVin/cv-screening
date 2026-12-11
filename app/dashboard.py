"""Dashboard HR: daftar kandidat, detail, keputusan HR, kriteria (hanya baca), audit,
ekspor CSV.

Semua halaman di sini memerlukan login (form /login, sesi cookie; app/auth.py).
Data pribadi asli tampil di sini untuk HR, tetapi tidak pernah dikirim ke LLM.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from app import demo, hr, hr_detail, views
from app.audit import audit_view
from app.auth import last_reviewer, remember_reviewer, require_csrf, require_same_origin
from screening.db import RUNNING
from screening.deletion import delete_candidate_data
from screening.docx_reader import detect_format
from screening.scoring import SCORING_VERSION

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.globals.update(
    flag_labels=views.FLAG_LABELS,
    categories=views.CATEGORIES,
    decision_labels=views.DECISION_LABELS,
    recruiter_actions=views.RECRUITER_ACTIONS,
    decision_text=views.decision_text,
    to_wib=views.to_wib,
)
templates.env.filters["nama"] = views.pretty_name
templates.env.filters.update(
    skor=hr.fmt_score,
    persen=hr.fmt_pct,
    angka=hr.fmt_num,
    jabatan=hr.job_title,
    kalimat=hr.sentence_case,
    jenis_kerja=hr.job_type,
)
templates.env.globals["periode"] = hr.period_text
templates.env.globals.update(
    relevansi=hr.RELEVANCE,
    status_syarat=hr.GATE_STATUS,
    nama_syarat=hr.GATE_NAMES,
    label_konfirmasi=hr.FILTER_LABELS,
    status_antrean=hr.QUEUE_STATUS,
    status_tool=hr.TOOL_STATUS,
    label_grup=hr.GROUP_LABELS,
)


def _repo(request: Request):
    return request.app.state.deps.repo


def _demo(request: Request) -> bool:
    return request.app.state.deps.demo


@router.get("/", response_class=HTMLResponse)
def index(request: Request, kategori: str = "", tanda: str = "", urut: str = "skor_turun",
          cari: str = "", tab: str = "perlu", dihapus: str = "", selesai: str = "",
          lowongan: str = ""):  # fmt: skip
    """Daftar kandidat: ringkasan, tab, filter lowongan/kategori/tanda, urutan, cari nama.
    Tab bawaan "Belum diputuskan": belum diputuskan HR, skor tertinggi dulu."""
    rows = _repo(request).list_candidates()
    vacancies = {v["id"]: v["kriteria"].lowongan for v in _repo(request).list_vacancies()}
    if _demo(request):
        rows = [demo.anonymize_list_row(r) for r in rows]
    tab = tab if tab in views.TABS else "perlu"
    filters = {"lowongan": lowongan if lowongan in vacancies else "", "kategori": kategori,
               "tanda": tanda, "urut": urut, "cari": cari.strip()}  # fmt: skip
    done, other = views.candidate_rows(rows, **filters, tab=tab)
    for row in done:
        row["konfirmasi"] = hr.top_concern(row["tanda"])
    counts = {t: len(views.candidate_rows(rows, **filters, tab=t)[0]) for t in views.TABS}
    active = {k: v for k, v in filters.items() if v and (k, v) != ("urut", "skor_turun")}
    return templates.TemplateResponse(request, "index.html", {
        "kandidat": done, "lainnya": other, **filters, "ringkasan": views.list_summary(rows),
        "tab": tab, "tabs": views.TABS, "jumlah_tab": counts, "filter_aktif": bool(active),
        "tab_url": {t: "/?" + urlencode({**filters, "tab": t}) for t in views.TABS},
        "ekspor_url": "/ekspor.csv?" + urlencode({**filters, "tab": tab}),
        "dihapus": dihapus if dihapus.isdigit() else "", "selesai": selesai == "1",
        "demo": _demo(request), "daftar_lowongan": vacancies,
    })  # fmt: skip


@router.get("/kandidat/{kandidat_id}", response_class=HTMLResponse)
def detail(request: Request, kandidat_id: int):
    """Detail satu kandidat."""
    return _render_detail(request, kandidat_id)


CV_TYPES = {
    "pdf": ("application/pdf", "inline"),
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             "attachment"),
}  # fmt: skip


@router.get("/kandidat/{kandidat_id}/cv")
def original_cv(request: Request, kandidat_id: int) -> Response:
    """CV asli dari penyimpanan app (pribadi.berkas_cv), dicari dari ID kandidat saja,
    bukan dari path kiriman pengguna. Tidak tersedia dalam mode demo."""
    if _demo(request):
        raise HTTPException(404, "CV asli tidak ditampilkan dalam mode demo")
    data = _repo(request).original_file(kandidat_id)
    kind = detect_format(data) if data else None
    if kind not in CV_TYPES:
        raise HTTPException(404, "CV asli tidak tersimpan")
    media_type, disposition = CV_TYPES[kind]
    return Response(data, media_type=media_type, headers={
        "Content-Disposition": f'{disposition}; filename="cv-kandidat-{kandidat_id}.{kind}"',
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    })  # fmt: skip


@router.post("/kandidat/{kandidat_id}/keputusan",
             dependencies=[Depends(require_same_origin), Depends(require_csrf)])  # fmt: skip
async def decide(request: Request, kandidat_id: int):
    """Simpan keputusan HR. Alasan dan nama peninjau wajib; skor sistem tidak berubah."""
    form = {k: str(v) for k, v in (await request.form()).items()}
    repo = _repo(request)
    detail_data = repo.get_candidate(kandidat_id)
    if detail_data is None:
        raise HTTPException(404, "kandidat tidak ditemukan")
    system = (detail_data["skor"] or {}).get("kategori")
    decision, errors = views.validate_decision(form, system)
    if detail_data["skor"] is None:
        errors.append("Kandidat belum selesai diproses.")
    if errors:
        return _render_detail(request, kandidat_id, errors=errors, form=form, status_code=422)
    repo.add_decision(kandidat_id, decision)
    target = f"/kandidat/{kandidat_id}#keputusan"
    if form.get("lanjut"):  # "Simpan & lanjut": urutan tab "Belum diputuskan"
        following = views.next_in_queue(repo.list_candidates(), kandidat_id)
        target = f"/kandidat/{following}" if following else "/?selesai=1"
    return remember_reviewer(RedirectResponse(target, status_code=303), decision["oleh"])


@router.post("/kandidat/{kandidat_id}/hapus",
             dependencies=[Depends(require_same_origin), Depends(require_csrf)])  # fmt: skip
async def delete(request: Request, kandidat_id: int):
    """Hapus data kandidat dari semua tabel, cache LLM, dan inbox; catat audit."""
    form = {k: str(v) for k, v in (await request.form()).items()}
    cleaned, errors = views.validate_deletion(kandidat_id, form)
    reviewer = cleaned["oleh"]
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
    return remember_reviewer(RedirectResponse(f"/?dihapus={kandidat_id}", status_code=303),
                             reviewer)  # fmt: skip


def _render_detail(request: Request, kandidat_id: int, errors: list[str] | None = None,
                   form: dict | None = None, status_code: int = 200,
                   hapus_errors: list[str] | None = None,
                   hapus_form: dict | None = None) -> HTMLResponse:  # fmt: skip
    detail_data = _repo(request).get_candidate(kandidat_id)
    if detail_data is None:
        raise HTTPException(404, "kandidat tidak ditemukan")
    reviewer = last_reviewer(request)
    show_cv = not _demo(request) and _repo(request).has_original_file(kandidat_id)
    context = {**views.detail_view(detail_data), **hr_detail.detail_extras(detail_data),
               "cv_asli": show_cv,
               "errors": errors or [], "form": {"oleh": reviewer, **(form or {})},
               "hapus_errors": hapus_errors or [],
               "hapus_form": {"oleh": reviewer, **(hapus_form or {})}}  # fmt: skip
    if _demo(request):
        context = demo.anonymize_detail(context, detail_data)
    return templates.TemplateResponse(request, "detail.html", context, status_code=status_code)


@router.get("/kriteria", response_class=HTMLResponse)
def criteria(request: Request):
    """Kriteria lowongan dari tabel lowongan. Hanya baca: diubah lewat file JSON."""
    vacancies = [views.criteria_view(v) for v in _repo(request).list_vacancies()]
    return templates.TemplateResponse(request, "kriteria.html", {
        "lowongan": vacancies, "versi_penilaian": SCORING_VERSION, "demo": _demo(request),
    })  # fmt: skip


@router.get("/audit", response_class=HTMLResponse)
def audit(request: Request):
    """Audit: sebaran per bahasa/sumber/format, kesepakatan sistem vs HR, sebaran tanda."""
    view = audit_view(_repo(request).list_candidates())
    hr_labels = {views.FLAG_LABELS[k]: hr.FILTER_LABELS.get(k, views.FLAG_LABELS[k])
                 for k in views.FLAG_LABELS}  # fmt: skip
    view["tanda"] = [
        {**t, "jenis": hr_labels.get(t["jenis"], t["jenis"])}
        for t in view["tanda"]
        if t["jenis"] != views.FLAG_LABELS["rutin"]
    ]  # rutin: semua kandidat
    return templates.TemplateResponse(request, "audit.html", {**view, "demo": _demo(request)})


@router.get("/ekspor.csv")
def export(request: Request, kategori: str = "", tanda: str = "", urut: str = "skor_turun",
           cari: str = "", tab: str = "", lowongan: str = "") -> Response:  # fmt: skip
    """CSV hasil screening sesuai filter aktif di daftar, termasuk keputusan HR (nama saja,
    tanpa kontak). Dalam mode demo, `cari` dicocokkan dengan label yang tampil."""
    repo = _repo(request)
    raw = repo.list_candidates()
    shown = [demo.anonymize_list_row(r) for r in raw] if _demo(request) else raw
    ranked, _ = views.candidate_rows(shown, kategori, tanda, urut, cari, tab, lowongan)
    by_id = {r["id"]: r for r in raw}
    rows = [by_id[r["id"]] for r in ranked]
    details = {r["id"]: repo.get_candidate(r["id"]) or {} for r in rows}
    questions = {cid: views.interview_questions(d) for cid, d in details.items()}
    if _demo(request):
        rows, questions = demo.anonymize_export(rows, questions, details)
    body = views.export_csv(rows, questions, keep_order=True)
    return Response(
        "﻿" + body,  # BOM supaya Excel membaca UTF-8
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="hasil_screening.csv"'},
    )
