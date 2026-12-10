"""Pemindahan berkas folder intake (simulasi ekspor JobStreet) untuk workflow n8n.

n8n 2.x mematikan Execute Command secara default dan node Read/Write Files from Disk
tidak bisa memindah atau menghapus berkas, jadi pemindahan dilakukan app.

Batasan ketat:
- hanya nama berkas (bukan path), tanpa `..`, garis miring, atau awalan titik;
- hanya `.pdf`;
- hanya berkas yang ada langsung di dalam folder inbox;
- tujuan hanya `diproses` atau `gagal`;
- dilindungi header X-API-Key (dipasang di app/main.py).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

TARGETS = ("diproses", "gagal")
# Huruf, angka, spasi, dan tanda baca umum nama berkas; tanpa pemisah path.
_SAFE_NAME = re.compile(r"^[^/\\:*?\"<>|\x00-\x1f]+$")

router = APIRouter()


class InboxFileError(ValueError):
    """Nama berkas atau tujuan tidak sah."""


class MoveRequest(BaseModel):
    """Isi permintaan POST /inbox/pindah."""

    nama_file: str
    tujuan: Literal["diproses", "gagal"]


def validate_name(name: str) -> str:
    """Kembalikan nama berkas bila sah; selain itu InboxFileError."""
    if not name or name != name.strip() or not _SAFE_NAME.match(name):
        raise InboxFileError("nama berkas tidak sah")
    if name.startswith(".") or ".." in name or Path(name).name != name:
        raise InboxFileError("nama berkas tidak sah")
    if not name.lower().endswith(".pdf"):
        raise InboxFileError("hanya berkas .pdf")
    return name


def move_file(inbox: Path, name: str, target: str) -> Path:
    """Pindahkan inbox/<name> ke inbox/<target>/. Nama bentrok diberi akhiran (2), (3), ..."""
    if target not in TARGETS:
        raise InboxFileError("tujuan harus diproses atau gagal")
    validate_name(name)
    root = inbox.resolve()
    source = (root / name).resolve()
    if source.parent != root:
        raise InboxFileError("berkas harus berada langsung di folder inbox")
    if not source.is_file():
        raise FileNotFoundError(name)
    folder = root / target
    folder.mkdir(exist_ok=True)
    destination = folder / name
    counter = 2
    while destination.exists():
        destination = folder / f"{Path(name).stem} ({counter}){Path(name).suffix}"
        counter += 1
    source.rename(destination)
    return destination


@router.post("/inbox/pindah")
def move(request: Request, body: MoveRequest) -> dict:
    """Pindahkan satu berkas inbox setelah diproses /ingest."""
    inbox: Path | None = request.app.state.deps.inbox_dir
    if inbox is None:
        raise HTTPException(503, "folder inbox tidak dikonfigurasi (INBOX_DIR)")
    try:
        destination = move_file(inbox, body.nama_file, body.tujuan)
    except InboxFileError as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "berkas tidak ada di inbox") from exc
    return {"dipindah_ke": f"{body.tujuan}/{destination.name}"}
