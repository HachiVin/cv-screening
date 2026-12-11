"""Antrean di Postgres sungguhan: SKIP LOCKED, tahan restart, keluar antrean saat selesai.

Dijalankan hanya bila TEST_DATABASE_URL menunjuk database KHUSUS uji (berakhiran `_test`);
isinya dibersihkan oleh test ini. Di PoC dijalankan di dalam container app.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from screening.db import PostgresRepository

URL = os.getenv("TEST_DATABASE_URL", "")
ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(
    not URL.rsplit("/", 1)[-1].split("?")[0].endswith("_test"),
    reason="TEST_DATABASE_URL (database *_test) tidak diisi",
)


@pytest.fixture
def repo() -> PostgresRepository:
    repo = PostgresRepository(URL)
    repo.apply_schema(ROOT / "sql" / "schema.sql")
    repo.load_criteria_dir(ROOT / "criteria")
    with repo._connect() as conn:
        conn.execute("TRUNCATE kandidat, audit_hapus RESTART IDENTITY CASCADE")
    return repo


def fill(repo: PostgresRepository, n: int) -> list[int]:
    return [repo.enqueue("junior_architect", "form", f"hash-{i}", b"%PDF isi", f"cv{i}.pdf")
            for i in range(n)]  # fmt: skip


def test_concurrent_workers_never_claim_the_same_cv(repo) -> None:
    ids = fill(repo, 40)
    claimed: list[int] = []
    lock = threading.Lock()
    start = threading.Barrier(6)

    def worker(name: str) -> None:
        start.wait()
        while (job := repo.claim_job(name)) is not None:
            with lock:
                claimed.append(job.kandidat_id)

    threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(claimed) == ids  # semua diambil, tidak ada yang dua kali
    assert {repo.job_status(i)["status"] for i in ids} == {"sedang diproses"}


def test_requeue_delay_and_stale_recovery(repo) -> None:
    [first, second] = fill(repo, 2)
    job = repo.claim_job("w1")
    assert job.kandidat_id == first and job.percobaan == 1 and job.data == b"%PDF isi"
    repo.requeue_job(first, 3600, "429: tunggu")  # belum boleh diambil lagi
    assert repo.claim_job("w1").kandidat_id == second
    assert repo.claim_job("w1") is None
    assert repo.recover_stale(3600) == 0  # baru diambil: belum macet
    assert repo.recover_stale(0) == 1  # kandidat kedua dianggap macet
    assert repo.job_status(second)["status"] == "antre"
    again = repo.claim_job("w2")
    assert again.kandidat_id == second and again.percobaan == 2


def test_legacy_running_without_file_becomes_failed(repo) -> None:
    with repo._connect() as conn:
        conn.execute("INSERT INTO kandidat (lowongan_id, sumber, file_sha256, status) "
                     "VALUES ('junior_architect', 'form', 'lama', 'sedang diproses')")  # fmt: skip
    repo.recover_stale(60)
    assert repo.job_status(1)["status"] == "gagal"


def test_failure_removes_file_and_resubmit_queues_again(repo) -> None:
    [cid] = fill(repo, 1)
    repo.claim_job("w1")
    repo.save_failure(cid, "InvalidPdfError: rusak", [])
    with repo._connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM pribadi.antrean").fetchone()["n"] == 0
    repo.resubmit(cid, "folder", b"%PDF baru", "cv.pdf")
    job = repo.claim_job("w1")
    assert (job.kandidat_id, job.sumber, job.percobaan, job.data) == (
        cid,
        "folder",
        1,
        b"%PDF baru",
    )


def test_queued_folder_files_only_folder_and_in_queue(repo) -> None:
    folder = repo.enqueue("junior_architect", "folder", "h1", b"%PDF", "a.pdf")
    repo.enqueue("junior_architect", "form", "h2", b"%PDF", "b.pdf")
    assert repo.queued_folder_files() == {"junior_architect": ["a.pdf"]}
    repo.claim_job("w1")  # sedang diproses: masih dilaporkan
    assert repo.queued_folder_files() == {"junior_architect": ["a.pdf"]}
    repo.save_failure(folder, "InvalidPdfError: x", [])
    assert repo.queued_folder_files() == {}
