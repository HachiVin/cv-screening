"""Load test antrean + worker dengan LLM tiruan (batch E4).

    TEST_DATABASE_URL=... python -m screening.loadtest [--cv 50] [--worker 1 2 4]

Hanya memakai database UJI (nama berakhiran `_test`; isinya dikosongkan), TIDAK PERNAH
database utama. Dijalankan di container app supaya Postgres, embedding e5, dan
PyMuPDF sama dengan produksi. Tidak memanggil Groq; tidak ada token sungguhan.

CV-nya CV rekaan buatan script ini (nama "... Rekaan", email *.invalid), tanpa
data pribadi siapa pun.

LLM tiruan memakai angka yang terukur pada panggilan Groq sungguhan (cache lima CV
contoh, data/samples/_extracted_json dan _assessed_json):
- ekstraksi: 3,52 detik per panggilan, 1.948 + 2.623 token;
- penilaian: 4,18 detik per panggilan, 1.432 + 2.854 token.

Dua skenario:
- (a) tanpa batas kuota, waktu nyata;
- (b) batas kuota setara Groq gratis (8.000 token, 30 permintaan per menit): server
  tiruan menjawab 429 + Retry-After, dan app memakai pengatur laju bersama seperti di
  produksi. Supaya satu run tidak memakan satu jam, sumbu waktu LLM dipercepat SKALA
  kali (jendela kuota, latensi, Retry-After, jeda worker). Angka hasil dikalikan
  kembali dengan SKALA. Waktu CPU (baca PDF, embedding, Postgres) TIDAK dipercepat,
  jadi angka (b) sedikit pesimistis (porsi non-LLM ikut terkali SKALA).
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from screening.extract import LlmResponse, QuotaExceededError
from screening.rate_limit import RateLimitedClient, TokenRateLimiter

ROOT = Path(__file__).resolve().parent.parent
SCALE_B = 10.0  # percepatan sumbu waktu LLM di skenario (b)
POLL_SECONDS = 0.2
LLM_STEPS = {"ekstraksi", "penilaian", "kutipan_ulang"}
NOT_WORK = {"notifikasi", "notifikasi_gagal", "antre_ulang", "pindah_berkas"}


@dataclass(frozen=True)
class CallProfile:
    """Latensi dan token satu jenis panggilan (terukur pada Groq sungguhan)."""

    seconds: float
    prompt_tokens: int
    completion_tokens: int

    @property
    def tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


EXTRACT = CallProfile(3.52, 1948, 2623)
ASSESS = CallProfile(4.18, 1432, 2854)
GROQ_FREE = (8000, 30)  # token dan permintaan per menit (PRD 3)


# ---------------------------------------------------------------- CV rekaan


FIRST_NAMES = ("Ayu", "Bima", "Citra", "Dimas", "Eka", "Fajar", "Gita", "Hadi", "Intan", "Joko")


def synthetic_cv(i: int) -> str:
    """Teks CV rekaan ke-i (nama rekaan tanpa angka, supaya dikenali sebagai nama dan
    disamarkan). Baris "Nomor uji beban" membuat hash berkas berbeda."""
    name = f"{FIRST_NAMES[i % 10]} {FIRST_NAMES[i // 10 % 10]} Rekaan"
    return (
        f"{name}\nkandidat{i:03d}@contoh.invalid\n"
        f"Nomor uji beban LT-{i:04d}\nPENGALAMAN\nSite Architect di PT Bangun\n"
        "Jan 2022 - Saat ini\n"
        "Creating shop drawings and supervising construction on site.\n"
        "Drafter di Studio Satu\n2020 - 2021\nKEAHLIAN\nAutoCAD, SketchUp\n"
    )


def synthetic_pdf(i: int) -> bytes:
    """PDF satu halaman berisi CV rekaan ke-i."""
    import pymupdf

    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), synthetic_cv(i), fontsize=10)
        return doc.tobytes()


EXTRACTION_JSON = json.dumps({
    "education": [], "tools": ["AutoCAD", "SketchUp"],
    "experiences": [
        {"jabatan": "Site Architect", "perusahaan": "PT Bangun", "jenis": "tidak_diketahui",
         "mulai": "2022-01", "selesai": "present",
         "deskripsi": "Creating shop drawings and supervising construction on site.",
         "kutipan": "Site Architect di PT Bangun"},
        {"jabatan": "Drafter", "perusahaan": "Studio Satu", "jenis": "tidak_diketahui",
         "mulai": "2020", "selesai": "2021", "deskripsi": None,
         "kutipan": "Drafter di Studio Satu"},
    ],
})  # fmt: skip


def assessment_json(competency_ids: list[str]) -> str:
    """Jawaban penilaian tiruan; semua kutipan ada di CV rekaan."""
    comps = [{"id": c, "nilai": 0, "alasan": "tidak ada", "kutipan": None} for c in competency_ids]
    comps[0] = {"id": competency_ids[0], "nilai": 2, "alasan": "contoh kerja",
                "kutipan": "Creating shop drawings"}  # fmt: skip
    return json.dumps({"pekerjaan": [
        {"index": 0, "label": "relevan", "alasan": "supervisi",
         "kutipan": "supervising construction"},
        {"index": 1, "label": "sebagian", "alasan": "dari jabatan", "kutipan": "Drafter"},
    ], "kompetensi": comps})  # fmt: skip


# ---------------------------------------------------------------- LLM tiruan


class FakeGroq:
    """LLM tiruan: latensi terukur, dan (opsional) server kuota yang menjawab 429."""

    def __init__(self, assessment: str, scale: float = 1.0,
                 quota: TokenRateLimiter | None = None) -> None:  # fmt: skip
        self.assessment, self.scale, self.quota = assessment, scale, quota

    def complete(self, messages: list[dict[str, str]]) -> LlmResponse:
        """Satu panggilan: cek kuota server, tunggu latensi, kembalikan JSON valid."""
        is_assess = "pekerjaan" in messages[-1]["content"]
        profile = ASSESS if is_assess else EXTRACT
        if self.quota is not None:
            wait = self.quota.try_acquire(profile.tokens)
            if wait > 0:
                raise QuotaExceededError("429 tiruan", retry_after=max(wait, 1.0 / self.scale))
        time.sleep(profile.seconds / self.scale)
        content = self.assessment if is_assess else EXTRACTION_JSON
        return LlmResponse(content, "palsu-loadtest", profile.prompt_tokens,
                           profile.completion_tokens)  # fmt: skip


def client_factory(scenario: str, scale: float, assessment: str):
    """Pabrik klien per CV. (b): kuota server tiruan + pengatur laju app bersama."""
    if scenario == "a":
        return lambda deadline: FakeGroq(assessment)
    window = 60.0 / scale
    server = TokenRateLimiter(*GROQ_FREE, window=window)  # sisi Groq: menolak dengan 429
    limiter = TokenRateLimiter(*GROQ_FREE, window=window)  # sisi app: menunggu giliran
    return lambda deadline: RateLimitedClient(FakeGroq(assessment, scale, server), limiter,
                                              deadline)  # fmt: skip


# ---------------------------------------------------------------- menjalankan


def test_repo():
    """Repositori di database uji; menolak database yang namanya tidak berakhiran _test."""
    from screening.db import PostgresRepository

    url = os.getenv("TEST_DATABASE_URL", "")
    if not url.rsplit("/", 1)[-1].split("?")[0].endswith("_test"):
        raise SystemExit("TEST_DATABASE_URL harus menunjuk database uji (*_test)")
    repo = PostgresRepository(url)
    repo.apply_schema(ROOT / "sql" / "schema.sql")
    repo.load_criteria_dir(ROOT / "criteria")
    return repo


def reset(repo) -> None:
    with repo._connect() as conn:
        conn.execute("TRUNCATE kandidat, audit_hapus RESTART IDENTITY CASCADE")


def run_combination(repo, embedder, pdfs: list[bytes], workers: int, scenario: str) -> dict:
    """Satu kombinasi: kirim semua CV lewat /ingest, worker memproses, ukur."""
    from fastapi.testclient import TestClient

    from app.main import AppState, create_app
    from app.worker import IDLE_SECONDS, WorkerPool, process_job

    scale = SCALE_B if scenario == "b" else 1.0
    criteria = repo.get_criteria("junior_architect")
    assessment = assessment_json([k.id for k in criteria.kompetensi])
    reset(repo)
    state = AppState(repo, "kunci-loadtest", client_factory(scenario, scale, assessment),
                     embedder, pipeline_timeout=240.0)  # fmt: skip
    with TestClient(create_app(state)) as client:
        pool = WorkerPool(repo.claim_job,
                          lambda job: process_job(state, client.app.state.notifications, job),
                          workers, idle_seconds=IDLE_SECONDS / scale)  # fmt: skip
        sent = submit_all(client, pdfs)
        pool.start()
        done = wait_all(repo, len(pdfs))
        pool.stop()
    return measure(repo, sent, done, workers, scenario, scale)


def submit_all(client, pdfs: list[bytes]) -> dict[int, float]:
    """POST semua CV (202). Kembalikan {kandidat_id: waktu kirim}."""
    sent = {}
    for i, pdf in enumerate(pdfs):
        at = time.monotonic()
        response = client.post("/ingest", headers={"X-API-Key": "kunci-loadtest"},
                               data={"lowongan_id": "junior_architect", "sumber": "form"},
                               files={"file": (f"cv{i}.pdf", pdf)})  # fmt: skip
        assert response.status_code == 202, response.text
        sent[response.json()["kandidat_id"]] = at
    return sent


def wait_all(repo, n: int, timeout: float = 7200.0) -> dict[int, tuple[float, str]]:
    """Pantau status sampai semua selesai/gagal. {id: (waktu selesai, status)}."""
    done: dict[int, tuple[float, str]] = {}
    end = time.monotonic() + timeout
    while len(done) < n and time.monotonic() < end:
        with repo._connect() as conn:
            rows = conn.execute("SELECT id, status FROM kandidat "
                                "WHERE status IN ('selesai', 'gagal')").fetchall()  # fmt: skip
        now = time.monotonic()
        for row in rows:
            done.setdefault(int(row["id"]), (now, row["status"]))
        time.sleep(POLL_SECONDS)
    return done


def measure(repo, sent: dict, done: dict, workers: int, scenario: str, scale: float) -> dict:
    """Throughput, latensi p50/p95, waktu non-LLM per CV, 429, dan token."""
    latencies = sorted((done[k][0] - sent[k]) * scale for k in done)
    span = (max(t for t, _ in done.values()) - min(sent.values())) * scale
    steps = step_rows(repo)
    non_llm = per_cv(steps, lambda s: s not in LLM_STEPS | NOT_WORK)
    llm = per_cv(steps, lambda s: s in LLM_STEPS)
    with repo._connect() as conn:
        scored = conn.execute("SELECT count(*) AS n FROM skor").fetchone()["n"]
    return {
        "skenario": scenario, "worker": workers, "cv": len(sent),
        "selesai": sum(s == "selesai" for _, s in done.values()),
        "gagal": sum(s == "gagal" for _, s in done.values()), "baris_skor": scored,
        "throughput_cv_per_menit": round(len(done) / span * 60, 2),
        "latensi_p50_detik": round(percentile(latencies, 50), 1),
        "latensi_p95_detik": round(percentile(latencies, 95), 1),
        "non_llm_rata_detik_per_cv": round(statistics.mean(non_llm), 3),
        "non_llm_p95_detik_per_cv": round(percentile(sorted(non_llm), 95), 3),
        "non_llm_per_langkah_rata_detik": step_means(steps, len(sent)),
        "llm_rata_detik_per_cv": round(statistics.mean(llm) * scale, 2),
        "jeda_kuota_total_detik": round(sum(r["jeda"] for r in steps) * scale, 1),
        "antre_ulang_429": sum(r["langkah"] == "antre_ulang" for r in steps),
        "token_tiruan_total": sum(r["token"] for r in steps),
        "skala_waktu_llm": scale,
    }  # fmt: skip


def step_rows(repo) -> list[dict]:
    with repo._connect() as conn:
        return conn.execute(
            "SELECT kandidat_id, langkah, detik::float AS detik, jeda_429_detik::float AS jeda, "
            "coalesce(prompt_tokens, 0) + coalesce(completion_tokens, 0) AS token "
            "FROM jejak_langkah"
        ).fetchall()


def step_means(steps: list[dict], n: int) -> dict[str, float]:
    """Rata-rata detik per CV untuk tiap langkah non-LLM (mencari bottleneck CPU)."""
    totals: dict[str, float] = {}
    for row in steps:
        if row["langkah"] not in LLM_STEPS | NOT_WORK:
            totals[row["langkah"]] = totals.get(row["langkah"], 0.0) + row["detik"]
    return {k: round(v / n, 3) for k, v in sorted(totals.items(), key=lambda x: -x[1])}


def per_cv(steps: list[dict], wanted) -> list[float]:
    """Jumlah detik langkah yang dipilih, per kandidat (semua percobaan)."""
    totals: dict[int, float] = {}
    for row in steps:
        if wanted(row["langkah"]):
            totals[row["kandidat_id"]] = totals.get(row["kandidat_id"], 0.0) + row["detik"]
    return list(totals.values()) or [0.0]


def percentile(values: list[float], p: float) -> float:
    """Persentil dengan metode nearest-rank (nilai sudah terurut)."""
    if not values:
        return 0.0
    rank = max(1, -(-len(values) * p // 100))
    return values[int(rank) - 1]


def _main() -> None:
    parser = argparse.ArgumentParser(description="Load test antrean dengan LLM tiruan.")
    parser.add_argument("--cv", type=int, default=50)
    parser.add_argument("--worker", type=int, nargs="+", default=[1, 2, 4])
    parser.add_argument("--skenario", nargs="+", default=["a", "b"], choices=["a", "b"])
    parser.add_argument("--out", type=Path, default=ROOT / "evaluasi" / "load_test.json")
    args = parser.parse_args()
    from screening.embed import E5Embedder, embedding_available

    repo = test_repo()
    embedder = E5Embedder() if embedding_available() else None
    if embedder is not None:
        embedder.encode(["query: pemanasan"])
    pdfs = [synthetic_pdf(i) for i in range(args.cv)]
    results = []
    for scenario in args.skenario:
        for workers in args.worker:
            started = time.monotonic()
            results.append(run_combination(repo, embedder, pdfs, workers, scenario))
            results[-1]["detik_dinding"] = round(time.monotonic() - started, 1)
            print(json.dumps(results[-1], ensure_ascii=False), flush=True)
    reset(repo)
    write_report(args.out, results, embedder is not None)


def write_report(path: Path, results: list[dict], with_embedding: bool) -> None:
    """Simpan hasil; kesimpulan ditulis terpisah setelah hasil dibaca (lihat PRD 8)."""
    old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    report = {
        "tanggal": date.today().isoformat(),
        "pengaturan": {
            "cv": results[0]["cv"] if results else 0, "embedding_e5": with_embedding,
            "llm_tiruan": {"ekstraksi": EXTRACT.__dict__, "penilaian": ASSESS.__dict__,
                           "sumber": "rata-rata panggilan Groq sungguhan di cache 5 CV contoh"},
            "kuota_b": {"token_per_menit": GROQ_FREE[0], "permintaan_per_menit": GROQ_FREE[1],
                        "skala_waktu_llm": SCALE_B},
            "catatan": __doc__.split("Dua skenario:")[1].strip(),
        },
        "hasil": results,
        "kesimpulan": old.get("kesimpulan", []),
    }  # fmt: skip
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    _main()
