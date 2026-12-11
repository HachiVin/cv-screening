"""Hapus data di Postgres sungguhan (SQL CASCADE + audit). Opsional.

Dijalankan hanya bila TEST_DATABASE_URL diisi dan menunjuk database KHUSUS uji
(nama database harus berakhiran `_test`); isinya dibersihkan oleh test ini.
"""

from __future__ import annotations

import hashlib
import os
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import AppState, create_app
from screening.db import PostgresRepository
from screening.deletion import FileLocations, run_retention
from tests.login_helper import SESSION_SECRET, login
from tests.test_api import KEY, FakeEmbedder, ScriptedClient, make_pdf, submit
from tests.test_assess import CV

URL = os.getenv("TEST_DATABASE_URL", "")
ROOT = Path(__file__).resolve().parents[1]
TABLES = ("pribadi.data_pribadi", "pribadi.berkas_cv", "ekstraksi", "penilaian", "skor",
          "keputusan_hr", "jejak_langkah")  # fmt: skip

pytestmark = pytest.mark.skipif(
    not URL.rsplit("/", 1)[-1].split("?")[0].endswith("_test"),
    reason="TEST_DATABASE_URL (database *_test) tidak diisi",
)


@pytest.fixture
def pg():
    repo = PostgresRepository(URL)
    repo.apply_schema(ROOT / "sql" / "schema.sql")
    repo.load_criteria_dir(ROOT / "criteria")
    with repo._connect() as conn:
        conn.execute("TRUNCATE kandidat, audit_hapus RESTART IDENTITY CASCADE")
    state = AppState(repo, KEY, lambda d: ScriptedClient(False), FakeEmbedder(), 60,
                     dashboard_user="hr", dashboard_password="sandi",
                     session_secret=SESSION_SECRET)  # fmt: skip
    with TestClient(create_app(state)) as client:
        login(client, "hr", "sandi")
        assert submit(client, make_pdf(CV))["status"] == "selesai"
        assert submit(client, make_pdf(CV + "\nKandidat kedua"))["status"] == "selesai"
        client.post("/kandidat/1/keputusan",
                    data={"tindakan": "tunda", "oleh": "Sari", "alasan": "cocok"})  # fmt: skip
        yield client, repo


def counts(repo: PostgresRepository, kandidat_id: int) -> dict[str, int]:
    with repo._connect() as conn:
        out = {"kandidat": conn.execute("SELECT count(*) AS n FROM kandidat WHERE id = %s",
                                        (kandidat_id,)).fetchone()["n"]}  # fmt: skip
        for table in TABLES:
            row = conn.execute(f"SELECT count(*) AS n FROM {table} WHERE kandidat_id = %s",
                               (kandidat_id,)).fetchone()  # fmt: skip
            out[table] = row["n"]
    return out


def test_delete_removes_every_table_and_writes_audit(pg) -> None:
    client, repo = pg
    assert all(n > 0 for n in counts(repo, 1).values())
    data = {"konfirmasi_id": "1", "oleh": "Sari", "alasan": "permintaan kandidat"}
    assert client.post("/kandidat/1/hapus", data=data, follow_redirects=False).status_code == 303
    assert set(counts(repo, 1).values()) == {0}
    assert counts(repo, 2)["kandidat"] == 1  # kandidat lain tidak tersentuh
    with repo._connect() as conn:
        rows = conn.execute("SELECT * FROM audit_hapus").fetchall()
    assert len(rows) == 1
    audit = rows[0]
    assert set(audit) == {"id", "kandidat_id", "lowongan_id", "dihapus_pada", "oleh", "alasan",
                          "jenis"}  # fmt: skip
    assert (audit["kandidat_id"], audit["jenis"], audit["oleh"]) == (1, "manual", "Sari")
    for value in ("Rina", "rina@gmail.com", "Rina Kartika CV"):
        assert value not in str(dict(audit))


def test_retention_sql(pg) -> None:
    _, repo = pg
    assert repo.expired_candidates(1) == []
    with repo._connect() as conn:
        conn.execute("UPDATE kandidat SET diterima_pada = now() - %s WHERE id = 1",
                     (timedelta(days=40),))  # fmt: skip
    assert repo.expired_candidates(30) == [1]
    assert run_retention(repo, FileLocations(), None) == []
    assert run_retention(repo, FileLocations(), 30) == [1]
    assert set(counts(repo, 1).values()) == {0} and counts(repo, 2)["kandidat"] == 1
    assert not repo.delete_candidate(1, "sistem", "ulang", "retensi")  # sudah tidak ada


def test_original_cv_kept_for_every_source_and_served_from_storage(pg) -> None:
    client, repo = pg
    pdf = repo.original_file(1)
    with repo._connect() as conn:
        expected = conn.execute("SELECT file_sha256 FROM kandidat WHERE id = 1").fetchone()
    assert repo.has_original_file(1) and pdf is not None  # jalur form
    assert hashlib.sha256(pdf).hexdigest() == expected["file_sha256"]
    response = client.get("/kandidat/1/cv")
    assert response.status_code == 200 and response.content == pdf
    assert response.headers["content-type"] == "application/pdf"
    assert client.get("/kandidat/99/cv").status_code == 404
