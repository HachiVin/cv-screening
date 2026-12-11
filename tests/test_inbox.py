"""Test pemindahan berkas inbox per lowongan (/inbox/pindah, /inbox/lowongan)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.inbox import InboxFileError, move_file, validate_name, validate_vacancy_id
from app.main import AppState, create_app
from tests.memory_repo import MemoryRepo
from tests.test_api import KEY

JA = "junior_architect"


@pytest.fixture
def inbox(tmp_path: Path) -> Path:
    """inbox/junior_architect/ berisi satu CV; ada juga berkas di root dan di luar inbox."""
    root = tmp_path / "inbox"
    folder = root / JA
    folder.mkdir(parents=True)
    (folder / "CV Sample 3.pdf").write_bytes(b"%PDF-1.4")
    (folder / "catatan.txt").write_text("bukan pdf")
    (root / "di root.pdf").write_bytes(b"%PDF-1.4 di root inbox")
    (root / "lain").mkdir()
    (root / "lain" / "x.pdf").write_bytes(b"%PDF-1.4 lowongan tak dikenal")
    (tmp_path / "rahasia.pdf").write_bytes(b"%PDF-1.4 di luar inbox")
    return root


def untouched(inbox: Path) -> bool:
    """Berkas yang tidak boleh tersentuh oleh permintaan mana pun."""
    return all(
        p.is_file()
        for p in (inbox.parent / "rahasia.pdf", inbox / "di root.pdf", inbox / "lain" / "x.pdf",
                  inbox / JA / "catatan.txt")
    )  # fmt: skip


@pytest.mark.parametrize(
    "name",
    [
        "../rahasia.pdf", r"..\rahasia.pdf", "sub/x.pdf", r"sub\x.pdf", "/etc/x.pdf",
        r"C:\x.pdf", "..pdf", ".tersembunyi.pdf", "catatan.txt", "x.pdf.exe", "", " x.pdf",
        "cv.doc", "cv.docx.exe", "../x.docx",
        "x\x00.pdf",
    ],
)  # fmt: skip
def test_invalid_names_are_rejected(name: str) -> None:
    with pytest.raises(InboxFileError):
        validate_name(name)


def test_valid_names() -> None:
    assert validate_name("CV Sample 3.pdf") == "CV Sample 3.pdf"
    assert validate_name("cv-andi_2026.PDF") == "cv-andi_2026.PDF"
    assert validate_name("CV Rina.docx") == "CV Rina.docx"
    assert validate_name("CV_RINA.DOCX") == "CV_RINA.DOCX"


@pytest.mark.parametrize(
    "vacancy",
    [
        "../junior_architect", "..", ".", "", "junior_architect/..", "a/b", r"a\b",
        "/junior_architect", "junior_architect/", r"C:\x", ".hidden", "Junior_Architect",
        "junior architect", "junior_architect\x00", "diproses", "gagal", "x" * 65,
    ],
)  # fmt: skip
def test_invalid_vacancy_ids_are_rejected(vacancy: str) -> None:
    with pytest.raises(InboxFileError):
        validate_vacancy_id(vacancy)


def test_move_to_processed_and_name_collision(inbox: Path) -> None:
    moved = move_file(inbox, JA, "CV Sample 3.pdf", "diproses")
    assert moved == inbox / JA / "diproses" / "CV Sample 3.pdf" and moved.is_file()
    assert not (inbox / JA / "CV Sample 3.pdf").exists()
    (inbox / JA / "CV Sample 3.pdf").write_bytes(b"%PDF lagi")
    second = move_file(inbox, JA, "CV Sample 3.pdf", "diproses")
    assert second.name == "CV Sample 3 (2).pdf"
    assert untouched(inbox)


def test_move_rejects_traversal_target_and_missing(inbox: Path) -> None:
    with pytest.raises(InboxFileError):
        move_file(inbox, JA, "../rahasia.pdf", "gagal")
    with pytest.raises(InboxFileError):
        move_file(inbox, "..", "rahasia.pdf", "gagal")
    with pytest.raises(InboxFileError):
        move_file(inbox, JA, "CV Sample 3.pdf", "../luar")
    with pytest.raises(FileNotFoundError):
        move_file(inbox, JA, "tidak-ada.pdf", "gagal")
    assert untouched(inbox)


@pytest.fixture
def client(inbox: Path):
    state = AppState(MemoryRepo(), KEY, lambda d: None, None, 60, inbox_dir=inbox)
    with TestClient(create_app(state)) as c:
        yield c


def post(client: TestClient, body: dict, key: str | None = KEY):
    headers = {"X-API-Key": key} if key else {}
    return client.post("/inbox/pindah", json=body, headers=headers)


def test_endpoints_require_api_key(client, inbox: Path) -> None:
    body = {"lowongan_id": JA, "nama_file": "CV Sample 3.pdf", "tujuan": "diproses"}
    assert post(client, body, key=None).status_code == 401
    assert post(client, body, key="salah").status_code == 401
    assert client.get("/inbox/lowongan").status_code == 401
    assert (inbox / JA / "CV Sample 3.pdf").is_file()


def test_vacancy_list(client) -> None:
    response = client.get("/inbox/lowongan", headers={"X-API-Key": KEY})
    assert response.status_code == 200
    assert response.json() == {"lowongan": [JA], "dalam_antrean": {}}


@pytest.mark.parametrize(
    ("vacancy", "name", "target", "status"),
    [
        (JA, "CV Sample 3.pdf", "gagal", 200),
        (JA, "../rahasia.pdf", "gagal", 422),
        (JA, "catatan.txt", "gagal", 422),
        (JA, "CV Sample 3.pdf", "lain", 422),
        (JA, "tidak-ada.pdf", "diproses", 404),
        ("../junior_architect", "CV Sample 3.pdf", "gagal", 422),
        ("..", "rahasia.pdf", "gagal", 422),
        ("junior_architect/..", "di root.pdf", "gagal", 422),
        ("a/b", "x.pdf", "gagal", 422),
        ("lain", "x.pdf", "gagal", 404),  # format sah, tetapi tidak ada di database
    ],
)
def test_move_endpoint_statuses(client, inbox, vacancy, name, target, status) -> None:
    response = post(client, {"lowongan_id": vacancy, "nama_file": name, "tujuan": target})
    assert response.status_code == status, response.text
    if status == 200:
        assert response.json() == {"dipindah_ke": f"{JA}/gagal/CV Sample 3.pdf"}
        assert (inbox / JA / "gagal" / "CV Sample 3.pdf").is_file()
    assert untouched(inbox)


def test_endpoint_without_inbox_config_returns_503() -> None:
    state = AppState(MemoryRepo(), KEY, lambda d: None, None, 60)
    with TestClient(create_app(state)) as c:
        body = {"lowongan_id": JA, "nama_file": "a.pdf", "tujuan": "gagal"}
        assert post(c, body).status_code == 503
