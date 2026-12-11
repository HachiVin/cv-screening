"""Reset untuk demo: database utama berisi 5 CV contoh lagi, dari cache, tanpa Groq.

    python -m screening.demo_reset [--mode-demo]

Dijalankan di host (perlu Docker Compose dan .venv), dari folder project:
1. periksa cache LLM kelima CV contoh ada (bila tidak, berhenti sebelum mengubah apa pun);
2. hentikan app (supaya tidak ada worker yang mengambil CV di tengah reset);
3. backup data database utama (pg_dump) ke data/samples/_backup/demo_reset_<waktu>.sql;
4. kosongkan kandidat (TRUNCATE ... CASCADE; audit hapus tetap) dan inbox (berkas
   dipindah ke data/samples/_backup/demo_reset_<waktu>_inbox/, tidak dihapus);
5. jalankan app sementara dalam mode cache, DingTalk dimatikan, dan GROQ_API_KEY diganti
   nilai palsu: bila cache ternyata tidak cocok, CV gagal, bukan memakai kuota Groq;
6. kirim CV Sample 1-5 lewat /ingest dan tunggu selesai;
7. kembalikan app ke mode dari .env (atau mode demo anonim bila --mode-demo).

Mode demo dimatikan lagi dengan: docker compose up -d app
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path

from screening.config import ROOT

SAMPLES = ROOT / "data" / "samples"
BACKUP_DIR = SAMPLES / "_backup"
INBOX_DIR = ROOT / "data" / "inbox"
SAMPLE_NAMES = [f"CV Sample {i}" for i in range(1, 6)]
CACHE_FOLDERS = ("_extracted_json", "_assessed_json")
DB = ("-U", "cv", "-d", "cv_screening")  # sesuai docker-compose.yml
FAKE_GROQ_KEY = "demo-reset-tanpa-groq"
RESET_ENV = {
    "LLM_CACHE_DIR": "data/samples", "DINGTALK_WEBHOOK_URL": "", "DINGTALK_SECRET": "",
    "GROQ_API_KEY": FAKE_GROQ_KEY, "DEMO_ANONIM": "0",
}  # fmt: skip

Runner = Callable[..., subprocess.CompletedProcess]


def missing_cache(samples: Path | None = None) -> list[str]:
    """Berkas yang harus ada sebelum reset: PDF dan dua cache LLM per CV contoh."""
    samples = samples or SAMPLES
    needed = [samples / f"{n}.pdf" for n in SAMPLE_NAMES]
    needed += [samples / folder / f"{n}.json" for folder in CACHE_FOLDERS for n in SAMPLE_NAMES]
    return [str(p.relative_to(samples)) for p in needed if not p.exists()]


def override_file(env: dict[str, str], folder: Path) -> Path:
    """File compose tambahan yang mengganti environment app (tanpa mengubah .env)."""
    lines = ["services:", "  app:", "    environment:"]
    lines += [f'      {key}: "{value}"' for key, value in env.items()]
    path = folder / "demo-reset.yml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def compose(run: Runner, *args: str, override: Path | None = None, **kwargs):
    """docker compose [-f docker-compose.yml -f override] ..."""
    files = ["-f", "docker-compose.yml", "-f", str(override)] if override else []
    return run(["docker", "compose", *files, *args], cwd=ROOT, check=True, **kwargs)


def backup_database(run: Runner, target: Path) -> Path:
    """pg_dump data saja ke `target` (berisi data pribadi: tetap di folder .gitignore)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as out:
        compose(run, "exec", "-T", "postgres", "pg_dump", *DB, "--data-only", stdout=out)
    return target


def empty_inbox(inbox: Path, target: Path) -> int:
    """Pindahkan semua berkas di inbox (termasuk diproses/ dan gagal/) ke `target`."""
    moved = 0
    for path in sorted(p for p in inbox.rglob("*") if p.is_file()):
        destination = target / path.relative_to(inbox)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), destination)
        moved += 1
    return moved


def start_app(run: Runner, override: Path | None, health: Callable[[], bool]) -> None:
    """Jalankan ulang container app (dengan override bila ada) dan tunggu sehat."""
    compose(run, "up", "-d", "--force-recreate", "app", override=override)
    for _ in range(90):
        if health():
            return
        time.sleep(2)
    raise SystemExit("app tidak sehat setelah 3 menit; periksa: docker compose logs app")


def reset(run: Runner, health: Callable[[], bool], ingest: Callable[[list[Path]], list[str]],
          stamp: str, demo_mode: bool = False) -> list[str]:  # fmt: skip
    """Seluruh langkah reset; `run`, `health`, dan `ingest` diganti versi palsu di test."""
    missing = missing_cache()
    if missing:
        raise SystemExit(f"cache/CV contoh tidak lengkap, reset dibatalkan: {missing}")
    compose(run, "stop", "app")
    dump = backup_database(run, BACKUP_DIR / f"demo_reset_{stamp}.sql")
    compose(run, "exec", "-T", "postgres", "psql", *DB, "-v", "ON_ERROR_STOP=1", "-c",
            "TRUNCATE kandidat RESTART IDENTITY CASCADE")  # fmt: skip
    moved = empty_inbox(INBOX_DIR, BACKUP_DIR / f"demo_reset_{stamp}_inbox")
    with tempfile.TemporaryDirectory() as folder:
        start_app(run, override_file(RESET_ENV, Path(folder)), health)
        results = ingest([SAMPLES / f"{n}.pdf" for n in SAMPLE_NAMES])
        final = override_file({"DEMO_ANONIM": "1"}, Path(folder)) if demo_mode else None
        start_app(run, final, health)
    return [f"backup: data/samples/_backup/{dump.name}", f"inbox: {moved} berkas dipindah",
            *results]  # fmt: skip


def http_ingest(url: str, key: str) -> Callable[[list[Path]], list[str]]:
    """Kirim CV lewat /ingest (sumber form) dan tunggu semuanya selesai."""
    from screening.e2e import send, summarize, wait_done

    def ingest(pdfs: list[Path]) -> list[str]:
        import httpx

        with httpx.Client(base_url=url, timeout=60) as client:
            sent = [(pdf, *send(client, pdf, key, "junior_architect", "form")) for pdf in pdfs]
            lines = []
            for pdf, status, body in sent:
                if status == 202:
                    body = wait_done(client, body["kandidat_id"], key, 600)
                lines.append(f"{pdf.stem}: HTTP {status}; {summarize(body)}")
            return lines

    return ingest


def http_health(url: str) -> Callable[[], bool]:
    def healthy() -> bool:
        import httpx

        try:
            return httpx.get(f"{url}/health", timeout=5).status_code == 200
        except httpx.HTTPError:
            return False

    return healthy


def _main(argv: Sequence[str] | None = None) -> None:
    from screening.e2e import DEFAULT_URL, load_api_key

    parser = argparse.ArgumentParser(description="Reset database utama untuk demo.")
    parser.add_argument("--mode-demo", action="store_true",
                        help="setelah reset, jalankan app dengan DEMO_ANONIM=1")  # fmt: skip
    parser.add_argument("--url", default=DEFAULT_URL)
    args = parser.parse_args(argv)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    lines = reset(subprocess.run, http_health(args.url), http_ingest(args.url, load_api_key()),
                  stamp, args.mode_demo)  # fmt: skip
    print("\n".join(lines))
    print("mode app:", "demo anonim (matikan: docker compose up -d app)" if args.mode_demo
          else "sesuai .env")  # fmt: skip
    sys.exit(1 if any("gagal" in line or "HTTP 202" not in line
                      for line in lines[2:]) else 0)  # fmt: skip


if __name__ == "__main__":
    _main()
