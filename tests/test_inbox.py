"""Test pemindahan berkas inbox (/inbox/pindah)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.inbox import InboxFileError, move_file, validate_name
from app.main import AppState, create_app
from tests.memory_repo import MemoryRepo
from tests.test_api import KEY


@pytest.fixture
def inbox(tmp_path: Path) -> Path:
    root = tmp_path / "inbox"
    root.mkdir()
    (root / "CV Sample 3.pdf").write_bytes(b"%PDF-1.4")
    (root / "catatan.txt").write_text("bukan pdf")
    (tmp_path / "rahasia.pdf").write_bytes(b"%PDF-1.4 di luar inbox")
    return root


@pytest.mark.parametrize(
    "name",
    [
        "../rahasia.pdf", r"..\rahasia.pdf", "sub/x.pdf", r"sub\x.pdf", "/etc/x.pdf",
        r"C:\x.pdf", "..pdf", ".tersembunyi.pdf", "catatan.txt", "x.pdf.exe", "", " x.pdf",
        "x\x00.pdf",
    ],
)  # fmt: skip
def test_invalid_names_are_rejected(name: str) -> None:
    with pytest.raises(InboxFileError):
        validate_name(name)


def test_valid_names() -> None:
    assert validate_name("CV Sample 3.pdf") == "CV Sample 3.pdf"
    assert validate_name("cv-andi_2026.PDF") == "cv-andi_2026.PDF"


def test_move_to_processed_and_name_collision(inbox: Path) -> None:
    moved = move_file(inbox, "CV Sample 3.pdf", "diproses")
    assert moved == inbox / "diproses" / "CV Sample 3.pdf" and moved.is_file()
    assert not (inbox / "CV Sample 3.pdf").exists()
    (inbox / "CV Sample 3.pdf").write_bytes(b"%PDF lagi")
    second = move_file(inbox, "CV Sample 3.pdf", "diproses")
    assert second.name == "CV Sample 3 (2).pdf"


def test_move_rejects_traversal_target_and_missing(inbox: Path) -> None:
    with pytest.raises(InboxFileError):
        move_file(inbox, "../rahasia.pdf", "gagal")
    with pytest.raises(InboxFileError):
        move_file(inbox, "CV Sample 3.pdf", "../luar")
    with pytest.raises(FileNotFoundError):
        move_file(inbox, "tidak-ada.pdf", "gagal")
    assert (inbox.parent / "rahasia.pdf").is_file()  # berkas di luar inbox tetap aman


@pytest.fixture
def client(inbox: Path):
    state = AppState(MemoryRepo(), KEY, lambda d: None, None, 60, inbox_dir=inbox)
    with TestClient(create_app(state)) as c:
        yield c


def test_endpoint_requires_api_key(client, inbox: Path) -> None:
    body = {"nama_file": "CV Sample 3.pdf", "tujuan": "diproses"}
    assert client.post("/inbox/pindah", json=body).status_code == 401
    wrong = client.post("/inbox/pindah", json=body, headers={"X-API-Key": "salah"})
    assert wrong.status_code == 401
    assert (inbox / "CV Sample 3.pdf").is_file()


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"nama_file": "CV Sample 3.pdf", "tujuan": "gagal"}, 200),
        ({"nama_file": "../rahasia.pdf", "tujuan": "gagal"}, 422),
        ({"nama_file": "catatan.txt", "tujuan": "gagal"}, 422),
        ({"nama_file": "CV Sample 3.pdf", "tujuan": "lain"}, 422),
        ({"nama_file": "tidak-ada.pdf", "tujuan": "diproses"}, 404),
    ],
)
def test_endpoint_statuses(client, inbox: Path, body: dict, status: int) -> None:
    response = client.post("/inbox/pindah", json=body, headers={"X-API-Key": KEY})
    assert response.status_code == status, response.text
    if status == 200:
        assert response.json() == {"dipindah_ke": "gagal/CV Sample 3.pdf"}
        assert (inbox / "gagal" / "CV Sample 3.pdf").is_file()
    assert (inbox.parent / "rahasia.pdf").is_file() and (inbox / "catatan.txt").is_file()


def test_endpoint_without_inbox_config_returns_503() -> None:
    state = AppState(MemoryRepo(), KEY, lambda d: None, None, 60)
    with TestClient(create_app(state)) as c:
        body = {"nama_file": "a.pdf", "tujuan": "gagal"}
        assert c.post("/inbox/pindah", json=body, headers={"X-API-Key": KEY}).status_code == 503
