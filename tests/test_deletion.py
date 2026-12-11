"""Test hapus data kandidat dan retensi. Semua data rekaan."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import AppState, create_app
from screening.config import parse_retention_days
from screening.deletion import FileLocations, cache_files, run_retention
from tests.login_helper import SESSION_SECRET, login
from tests.memory_repo import MemoryRepo
from tests.test_api import KEY, FakeEmbedder, ScriptedClient, make_pdf, submit
from tests.test_assess import CV

HR = ("hr-uji", "sandi-uji-rekaan")
PERSONAL_VALUES = ("Rina", "Kartika", "rina@gmail.com", "Rina Kartika CV")


@pytest.fixture
def env(tmp_path: Path):
    """App dengan cache LLM dan inbox di folder sementara, satu kandidat selesai."""
    repo = MemoryRepo()
    cache, inbox = tmp_path / "cache", tmp_path / "inbox"
    pdf = make_pdf(CV)
    for folder in ("diproses", "gagal"):
        (inbox / "junior_architect" / folder).mkdir(parents=True)
    (inbox / "junior_architect" / "diproses" / "Rina Kartika CV.pdf").write_bytes(pdf)
    (inbox / "junior_architect" / "gagal" / "cv lain.pdf").write_bytes(make_pdf("lain"))
    (inbox / "lowongan_lain" / "diproses").mkdir(parents=True)
    (inbox / "lowongan_lain" / "diproses" / "sama.pdf").write_bytes(pdf)  # kandidat lain
    state = AppState(repo, KEY, lambda d: ScriptedClient(False), FakeEmbedder(), 60,
                     cache_dir=cache, inbox_dir=inbox, dashboard_user=HR[0],
                     dashboard_password=HR[1], session_secret=SESSION_SECRET)  # fmt: skip
    with TestClient(create_app(state)) as client:
        login(client, *HR)
        assert submit(client, pdf)["status"] == "selesai"
        client.post("/kandidat/1/keputusan",
                    data={"keputusan": "setuju", "oleh": "Sari", "alasan": "cocok"})  # fmt: skip
        yield client, repo, state, tmp_path


def form(kandidat_id: str = "1", oleh: str = "Sari", alasan: str = "permintaan kandidat"):
    return {"konfirmasi_id": kandidat_id, "oleh": oleh, "alasan": alasan}


def test_delete_cleans_all_tables_cache_and_inbox(env) -> None:
    client, repo, _, tmp = env
    cached = sorted(p.name for p in (tmp / "cache").rglob("*.json"))
    assert cached == ["Rina Kartika CV.json", "Rina Kartika CV.json"]  # extracted + assessed
    response = client.post("/kandidat/1/hapus", data=form(), follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/?dihapus=1"
    assert 1 not in repo.candidates
    for store in (repo.rows, repo.personal, repo.results, repo.steps):
        assert 1 not in store
    assert repo.decisions == []
    assert list((tmp / "cache").rglob("*.json")) == []
    assert not (tmp / "inbox/junior_architect/diproses/Rina Kartika CV.pdf").exists()
    assert (tmp / "inbox/junior_architect/gagal/cv lain.pdf").exists()  # CV lain tetap
    assert (tmp / "inbox/lowongan_lain/diproses/sama.pdf").exists()  # lowongan lain tetap
    assert client.get("/kandidat/1").status_code == 404
    assert "Data kandidat #1 sudah dihapus" in client.get("/?dihapus=1").text


def test_audit_recorded_without_personal_data(env) -> None:
    client, repo, *_ = env
    client.post("/kandidat/1/hapus", data=form(), follow_redirects=False)
    [audit] = repo.deletions
    assert set(audit) == {"kandidat_id", "lowongan_id", "dihapus_pada", "oleh", "alasan", "jenis"}
    assert (audit["kandidat_id"], audit["lowongan_id"], audit["jenis"]) == (
        1, "junior_architect", "manual",
    )  # fmt: skip
    assert (audit["oleh"], audit["alasan"]) == ("Sari", "permintaan kandidat")
    text = str(audit)
    for value in PERSONAL_VALUES:
        assert value not in text


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (form(kandidat_id="2"), "ID kandidat tidak cocok"),
        (form(kandidat_id=""), "ID kandidat tidak cocok"),
        (form(kandidat_id=" 1x"), "ID kandidat tidak cocok"),
        (form(oleh="  "), "Nama peninjau wajib"),
        (form(alasan=""), "Alasan wajib"),
    ],
)
def test_wrong_confirmation_rejected(env, data: dict, message: str) -> None:
    client, repo, _, tmp = env
    response = client.post("/kandidat/1/hapus", data=data)
    assert response.status_code == 422 and message in response.text
    assert 1 in repo.candidates and repo.deletions == []
    assert (tmp / "inbox/junior_architect/diproses/Rina Kartika CV.pdf").exists()
    assert len(list((tmp / "cache").rglob("*.json"))) == 2


def test_delete_requires_login_same_origin_and_existing_candidate(env) -> None:
    client, repo, *_ = env
    anonymous = TestClient(client.app).post(
        "/kandidat/1/hapus", data=form(), follow_redirects=False
    )
    assert anonymous.status_code == 303 and anonymous.headers["location"].startswith("/login")
    assert (
        client.post("/kandidat/1/hapus", data={**form(), "csrf_token": "salah"}).status_code == 403
    )
    cross = client.post("/kandidat/1/hapus", data=form(), headers={"Origin": "http://evil.test"})
    assert cross.status_code == 403
    assert client.post("/kandidat/9/hapus", data=form("9")).status_code == 404
    assert 1 in repo.candidates and repo.deletions == []


def test_cache_with_same_name_but_other_text_is_kept(env) -> None:
    _, repo, state, _ = env
    target = repo.deletion_target(1)
    assert len(cache_files(state.cache_dir, target)) == 2
    assert cache_files(state.cache_dir, {**target, "teks_tersamar": "teks lain"}) == []
    assert cache_files(None, target) == []


def test_retention_empty_deletes_nothing(env) -> None:
    client, repo, state, _ = env
    repo._clock += timedelta(days=10_000)
    assert run_retention(repo, state.file_locations, None) == []
    anonymous = TestClient(client.app)
    response = anonymous.post("/retensi/jalankan", headers={"X-API-Key": KEY})
    assert response.json() == {"aktif": False, "hari": None, "dihapus": 0, "kandidat_id": []}
    assert 1 in repo.candidates and repo.deletions == []


def test_retention_deletes_only_older_candidates(env) -> None:
    client, repo, state, tmp = env
    state.retention_days = 30
    repo._clock += timedelta(days=31)
    assert submit(client, make_pdf(CV + "\nKandidat baru"))["status"] == "selesai"  # id 2, baru
    anonymous = TestClient(client.app)
    assert anonymous.post("/retensi/jalankan").status_code == 401  # perlu API key
    response = anonymous.post("/retensi/jalankan", headers={"X-API-Key": KEY}).json()
    assert response == {"aktif": True, "hari": 30, "dihapus": 1, "kandidat_id": [1]}
    assert list(repo.candidates) == [2]
    [audit] = repo.deletions
    assert audit["jenis"] == "retensi" and audit["oleh"] == "sistem"
    assert not (tmp / "inbox/junior_architect/diproses/Rina Kartika CV.pdf").exists()


@pytest.mark.parametrize(("value", "expected"), [("", None), ("  ", None), ("30", 30)])
def test_parse_retention_days(value: str, expected: int | None) -> None:
    assert parse_retention_days(value) == expected


@pytest.mark.parametrize("value", ["0", "-5", "30 hari", "1.5"])
def test_parse_retention_days_rejects_invalid(value: str) -> None:
    with pytest.raises(RuntimeError, match="RETENSI_HARI"):
        parse_retention_days(value)


def test_file_locations_follow_state(env) -> None:
    _, _, state, tmp = env
    assert state.file_locations == FileLocations(tmp / "cache", tmp / "inbox")
