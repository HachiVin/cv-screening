"""Antrean dan worker (app/worker.py) dengan repositori memori dan LLM palsu."""

from __future__ import annotations

import time
from collections import Counter
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import AppState, create_app
from tests.login_helper import SESSION_SECRET, login
from tests.memory_repo import MemoryRepo
from tests.test_api import KEY, FakeEmbedder, ScriptedClient, make_pdf, post, status
from tests.test_assess import CV


def wait_until(check, timeout: float = 20.0) -> None:
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "worker tidak selesai tepat waktu"
        time.sleep(0.05)


def test_two_worker_threads_process_each_cv_exactly_once() -> None:
    repo = MemoryRepo()
    state = AppState(repo, KEY, lambda d: ScriptedClient(), FakeEmbedder(), 60, worker_count=2)
    with TestClient(create_app(state)) as client:
        for i in range(6):
            assert post(client, make_pdf(f"{CV}\nKandidat {i}")).status_code == 202
        wait_until(lambda: all(c["status"] == "selesai" for c in repo.candidates.values()))
        assert repo.queue == {}
    reads = Counter(cid for cid, steps in repo.steps.items()
                    for s in steps if s.langkah == "baca_pdf")  # fmt: skip
    assert reads == {cid: 1 for cid in range(1, 7)}  # tidak ada CV yang diproses dua kali


@pytest.fixture
def folder_app(tmp_path: Path):
    inbox = tmp_path / "inbox"
    (inbox / "junior_architect").mkdir(parents=True)
    repo = MemoryRepo()
    state = AppState(repo, KEY, lambda d: ScriptedClient(), FakeEmbedder(), 60, inbox_dir=inbox)
    with TestClient(create_app(state)) as client:
        yield client, repo, inbox / "junior_architect"


def send_folder(client: TestClient, folder: Path, name: str, data: bytes) -> int:
    (folder / name).write_bytes(data)
    response = client.post("/ingest", headers={"X-API-Key": KEY},
                           data={"lowongan_id": "junior_architect", "sumber": "folder"},
                           files={"file": (name, data)})  # fmt: skip
    assert response.status_code == 202, response.text
    return response.json()["kandidat_id"]


def test_worker_moves_folder_files_after_processing(folder_app) -> None:
    client, repo, folder = folder_app
    ok = send_folder(client, folder, "CV baik.pdf", make_pdf(CV))
    bad = send_folder(client, folder, "CV rusak.pdf", b"%PDF-1.4 rusak")
    assert (folder / "CV baik.pdf").exists()  # masih di inbox selama antre
    client.app.state.workers.run_until_empty()
    assert (folder / "diproses" / "CV baik.pdf").exists()
    assert (folder / "gagal" / "CV rusak.pdf").exists()
    assert not (folder / "CV baik.pdf").exists() and not (folder / "CV rusak.pdf").exists()
    moves = {cid: [s for s in repo.steps[cid] if s.langkah == "pindah_berkas"] for cid in (ok, bad)}
    assert [(s.status, s.catatan) for s in moves[ok]] == [("ok", "ke diproses/")]
    assert [(s.status, s.catatan) for s in moves[bad]] == [("ok", "ke gagal/")]


def test_vacancy_list_reports_queued_folder_files_until_processed(folder_app) -> None:
    client, repo, folder = folder_app
    send_folder(client, folder, "CV antre.pdf", make_pdf(CV))
    post(client, make_pdf(CV + "\nform"))  # sumber form: tidak dilaporkan
    listed = client.get("/inbox/lowongan", headers={"X-API-Key": KEY}).json()
    assert listed["dalam_antrean"] == {"junior_architect": ["CV antre.pdf"]}
    client.app.state.workers.run_until_empty()
    listed = client.get("/inbox/lowongan", headers={"X-API-Key": KEY}).json()
    assert listed["dalam_antrean"] == {}


def test_missing_inbox_file_is_recorded_not_fatal(folder_app) -> None:
    client, repo, folder = folder_app
    cid = send_folder(client, folder, "CV hilang.pdf", make_pdf(CV))
    (folder / "CV hilang.pdf").unlink()  # mis. dipindah manual oleh HR
    client.app.state.workers.run_until_empty()
    assert status(client, cid)["status"] == "selesai"
    [move] = [s for s in repo.steps[cid] if s.langkah == "pindah_berkas"]
    assert (move.status, move.catatan) == ("gagal", "berkas tidak ada di inbox")


def test_form_files_are_not_moved(folder_app) -> None:
    client, repo, folder = folder_app
    (folder / "Rina Kartika CV.pdf").write_bytes(b"berkas lain dengan nama sama")
    assert post(client, make_pdf(CV)).status_code == 202  # sumber form
    client.app.state.workers.run_until_empty()
    assert (folder / "Rina Kartika CV.pdf").exists()
    assert not any(s.langkah == "pindah_berkas" for s in repo.steps[1])


def test_dashboard_shows_queue_table(tmp_path: Path) -> None:
    repo = MemoryRepo()
    state = AppState(repo, KEY, lambda d: ScriptedClient(), FakeEmbedder(), 60,
                     dashboard_user="hr", dashboard_password="sandi",
                     session_secret=SESSION_SECRET)  # fmt: skip
    with TestClient(create_app(state)) as client:
        login(client, "hr", "sandi")
        post(client, make_pdf(CV))
        post(client, make_pdf(CV + "\nKedua"))
        repo.claim_job("worker-1")  # kandidat 1 sedang diproses, kandidat 2 antre
        html = client.get("/").text
    assert "Dalam antrean / sedang diproses" in html
    assert 'status-neutral">Sedang diproses<' in html and 'status-neutral">Menunggu<' in html
    assert "worker-1" not in html  # detail operasional tidak tampil untuk HR
    assert "Rina" not in html.split("Dalam antrean")[1]  # tabel antrean tanpa nama/berkas
