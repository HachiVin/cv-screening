"""Pemindahan berkas folder intake (simulasi ekspor JobStreet) untuk workflow n8n.

Struktur: inbox/<id_lowongan>/<berkas>.pdf, dengan inbox/<id_lowongan>/diproses/ dan
inbox/<id_lowongan>/gagal/. Nama subfolder adalah id lowongan di tabel lowongan.

n8n 2.x mematikan Execute Command secara default dan node Read/Write Files from Disk
tidak bisa memindah atau menghapus berkas, jadi pemindahan dilakukan app.

Batasan ketat:
- id lowongan hanya huruf kecil, angka, `_` dan `-`, dan harus ada di database;
- hanya nama berkas (bukan path), tanpa `..`, garis miring, atau awalan titik;
- hanya `.pdf` atau `.docx`;
- hanya berkas yang ada langsung di dalam inbox/<id_lowongan>/;
- tujuan hanya `diproses` atau `gagal`;
- sejak batch E, berkas yang masuk antrean (202) dipindah oleh worker (app/worker.py);
  endpoint ini dipakai n8n hanya untuk berkas yang ditolak langsung (409 selesai, 4xx);
- dilindungi header X-API-Key (dipasang di app/main.py).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

TARGETS = ("diproses", "gagal")
ALLOWED_EXTENSIONS = (".pdf", ".docx")  # sama dengan format yang diterima /ingest
# Huruf, angka, spasi, dan tanda baca umum nama berkas; tanpa pemisah path.
_SAFE_NAME = re.compile(r"^[^/\\:*?\"<>|\x00-\x1f]+$")
# Sama dengan nama file kriteria (criteria/<id>.json): junior_architect, dsb.
_VACANCY_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

router = APIRouter()


class InboxFileError(ValueError):
    """Nama berkas, id lowongan, atau tujuan tidak sah."""


class MoveRequest(BaseModel):
    """Isi permintaan POST /inbox/pindah."""

    lowongan_id: str
    nama_file: str
    tujuan: Literal["diproses", "gagal"]


def validate_name(name: str) -> str:
    """Kembalikan nama berkas bila sah; selain itu InboxFileError."""
    if not name or name != name.strip() or not _SAFE_NAME.match(name):
        raise InboxFileError("nama berkas tidak sah")
    if name.startswith(".") or ".." in name or Path(name).name != name:
        raise InboxFileError("nama berkas tidak sah")
    if not name.lower().endswith(ALLOWED_EXTENSIONS):
        raise InboxFileError("hanya berkas .pdf atau .docx")
    return name


def validate_vacancy_id(vacancy_id: str) -> str:
    """Kembalikan id lowongan bila bentuknya sah (belum dicek ke database)."""
    if not _VACANCY_ID.match(vacancy_id or "") or vacancy_id in TARGETS:
        raise InboxFileError("id lowongan tidak sah")
    return vacancy_id


def move_file(inbox: Path, vacancy_id: str, name: str, target: str) -> Path:
    """Pindahkan inbox/<lowongan>/<name> ke inbox/<lowongan>/<target>/.

    Nama yang bentrok diberi akhiran (2), (3), ...
    """
    if target not in TARGETS:
        raise InboxFileError("tujuan harus diproses atau gagal")
    validate_vacancy_id(vacancy_id)
    validate_name(name)
    root = inbox.resolve()
    folder = (root / vacancy_id).resolve()
    source = (folder / name).resolve()
    if folder.parent != root or source.parent != folder:
        raise InboxFileError("berkas harus berada langsung di folder lowongan")
    if not source.is_file():
        raise FileNotFoundError(name)
    destination_dir = folder / target
    destination_dir.mkdir(exist_ok=True)
    destination = destination_dir / name
    counter = 2
    while destination.exists():
        destination = destination_dir / f"{Path(name).stem} ({counter}){Path(name).suffix}"
        counter += 1
    source.rename(destination)
    return destination


def _inbox(request: Request) -> Path:
    inbox: Path | None = request.app.state.deps.inbox_dir
    if inbox is None:
        raise HTTPException(503, "folder inbox tidak dikonfigurasi (INBOX_DIR)")
    return inbox


@router.get("/inbox/lowongan")
def vacancies(request: Request) -> dict:
    """Id lowongan yang sah sebagai nama subfolder inbox, dan berkas folder yang masih di
    antrean (n8n melewatinya; berkas dipindah worker setelah selesai diproses)."""
    repo = request.app.state.deps.repo
    return {"lowongan": [v["id"] for v in repo.list_vacancies()],
            "dalam_antrean": repo.queued_folder_files()}  # fmt: skip


@router.post("/inbox/pindah")
def move(request: Request, body: MoveRequest) -> dict:
    """Pindahkan satu berkas inbox setelah diproses /ingest."""
    inbox = _inbox(request)
    try:
        validate_vacancy_id(body.lowongan_id)
    except InboxFileError as exc:
        raise HTTPException(422, str(exc)) from exc
    if request.app.state.deps.repo.get_criteria(body.lowongan_id) is None:
        raise HTTPException(404, f"lowongan '{body.lowongan_id}' tidak dikenal")
    try:
        destination = move_file(inbox, body.lowongan_id, body.nama_file, body.tujuan)
    except InboxFileError as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "berkas tidak ada di inbox") from exc
    return {"dipindah_ke": f"{body.lowongan_id}/{body.tujuan}/{destination.name}"}
