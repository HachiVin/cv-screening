"""Hapus data kandidat (manual oleh HR) dan retensi otomatis.

Yang dihapus untuk satu kandidat:
- semua baris di database (kandidat dan tabel turunannya lewat ON DELETE CASCADE,
  termasuk pribadi.data_pribadi), lalu satu baris audit tanpa data pribadi;
- cache LLM kandidat (mode cache): `_extracted_json/<nama>.json` hanya bila sidik
  teks tersamarnya cocok, beserta `_assessed_json/<nama>.json`;
- berkas CV di `inbox/<lowongan>/diproses/` dan `inbox/<lowongan>/gagal/` yang
  hash SHA-256-nya sama dengan CV kandidat.

Berkas dihapus lebih dulu. Bila gagal, database tidak disentuh, jadi bisa diulang.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from screening.db import Repository
from screening.extract import text_hash

MANUAL, RETENTION = "manual", "retensi"
INBOX_TARGETS = ("diproses", "gagal")


@dataclass(frozen=True)
class FileLocations:
    """Folder berkas yang ikut dibersihkan; None = fitur itu tidak aktif."""

    cache_dir: Path | None = None
    inbox_dir: Path | None = None


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def cache_files(cache_dir: Path | None, target: dict) -> list[Path]:
    """Cache LLM milik kandidat. Dicocokkan lewat nama dan sidik teks tersamar."""
    if cache_dir is None or not target.get("nama_file") or not target.get("teks_tersamar"):
        return []
    stem = Path(target["nama_file"]).stem
    extracted = cache_dir / "_extracted_json" / f"{stem}.json"
    if not extracted.is_file():
        return []
    try:
        raw = json.loads(extracted.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if raw.get("text_sha256") != text_hash(target["teks_tersamar"]):
        return []  # nama sama, tapi CV lain: jangan disentuh
    assessed = cache_dir / "_assessed_json" / f"{stem}.json"
    return [extracted] + ([assessed] if assessed.is_file() else [])


def inbox_files(inbox_dir: Path | None, target: dict) -> list[Path]:
    """CV kandidat di inbox/<lowongan>/diproses dan gagal (dicocokkan lewat hash)."""
    if inbox_dir is None:
        return []
    found: list[Path] = []
    for name in INBOX_TARGETS:
        folder = inbox_dir / target["lowongan_id"] / name
        if not folder.is_dir() or folder.is_symlink():
            continue
        for path in sorted(folder.iterdir()):
            if path.is_file() and not path.is_symlink():
                if _sha256_file(path) == target["file_sha256"]:
                    found.append(path)
    return found


def delete_candidate_data(
    repo: Repository, places: FileLocations, kandidat_id: int, oleh: str, alasan: str,
    jenis: str = MANUAL,
) -> bool:  # fmt: skip
    """Hapus satu kandidat beserta berkasnya. False bila kandidat tidak ada."""
    target = repo.deletion_target(kandidat_id)
    if target is None:
        return False
    for path in cache_files(places.cache_dir, target) + inbox_files(places.inbox_dir, target):
        path.unlink(missing_ok=True)
    return repo.delete_candidate(kandidat_id, oleh.strip(), alasan.strip(), jenis)


def run_retention(repo: Repository, places: FileLocations, days: int | None) -> list[int]:
    """Hapus kandidat yang lebih tua dari `days` hari. None = retensi nonaktif."""
    if days is None:
        return []
    deleted = []
    for kandidat_id in repo.expired_candidates(days):
        reason = f"retensi otomatis: lebih dari {days} hari"
        if delete_candidate_data(repo, places, kandidat_id, "sistem", reason, RETENTION):
            deleted.append(kandidat_id)
    return deleted
