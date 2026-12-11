"""Perhitungan halaman /audit: sebaran hasil per kelompok, kesepakatan sistem vs HR, dan
sebaran tanda. Fungsi murni (tanpa database) supaya mudah dites.

Pengelompokan HANYA memakai atribut proses yang dicatat sistem sendiri: bahasa CV
(dideteksi kode), sumber (form/folder), dan format (pdf/docx). Atribut sensitif (usia,
jenis kelamin, agama, status pernikahan, foto, nama kampus) tidak dikumpulkan dan tidak
ditebak (PRD 7); alasannya ditulis di halaman audit.
"""

from __future__ import annotations

from collections import Counter

from app.views import CATEGORIES, FLAG_KINDS, FLAG_LABELS, final_category, flag_kind
from screening.language import language_name

MIN_SAMPLE = 10  # di bawah ini: "sampel terlalu kecil untuk disimpulkan"
SMALL_SAMPLE_WARNING = "sampel terlalu kecil untuk disimpulkan"
GROUPINGS = (("bahasa", "Bahasa CV"), ("sumber", "Sumber"), ("format", "Format"))


def audit_rows(rows: list[dict]) -> list[dict]:
    """Kandidat selesai beserta atribut audit. Kandidat gagal/diproses tidak dihitung."""
    out = []
    for row in rows:
        if row["status"] != "selesai" or row.get("total") is None:
            continue
        out.append({
            "bahasa": language_name(row.get("bahasa_cv")),
            "sumber": row["sumber"],
            "format": "docx" if row.get("layout") == "docx" else "pdf",
            "kategori": row["kategori"],
            "total": float(row["total"]),
            "kategori_hr": final_category(row.get("keputusan"), row["kategori"]),
            "jenis_tanda": {flag_kind(f) for f in row.get("tanda") or []},
        })  # fmt: skip
    return out


def percent(part: int, whole: int) -> float:
    """Persen 1 desimal; 0 bila tidak ada data."""
    return round(100 * part / whole, 1) if whole else 0.0


def group_stats(rows: list[dict], key: str) -> list[dict]:
    """Per nilai `key`: jumlah, persen per kategori, rata-rata skor, peringatan sampel kecil."""
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row[key], []).append(row)
    out = []
    for name in sorted(groups):
        items = groups[name]
        counts = Counter(r["kategori"] for r in items)
        out.append({
            "grup": name, "n": len(items),
            "persen": {c: percent(counts[c], len(items)) for c in CATEGORIES},
            "rata_skor": round(sum(r["total"] for r in items) / len(items), 1),
            "peringatan": SMALL_SAMPLE_WARNING if len(items) < MIN_SAMPLE else None,
        })  # fmt: skip
    return out


def agreement(rows: list[dict]) -> dict:
    """Kesepakatan sistem vs HR untuk kandidat yang sudah diputuskan HR.

    Setuju = kategori akhir HR sama dengan kategori sistem (termasuk "tolak" untuk kandidat
    yang memang Tidak lolos); diubah = berbeda. Matriks: kategori sistem x kategori akhir HR."""
    decided = [r for r in rows if r["kategori_hr"] is not None]
    same = sum(r["kategori_hr"] == r["kategori"] for r in decided)
    matrix = {s: {h: 0 for h in CATEGORIES} for s in CATEGORIES}
    for row in decided:
        matrix[row["kategori"]][row["kategori_hr"]] += 1
    return {
        "n": len(decided), "belum_diputuskan": len(rows) - len(decided),
        "setuju": same, "diubah": len(decided) - same,
        "persen_setuju": percent(same, len(decided)),
        "persen_diubah": percent(len(decided) - same, len(decided)),
        "matriks": matrix,
        "peringatan": SMALL_SAMPLE_WARNING if len(decided) < MIN_SAMPLE else None,
    }  # fmt: skip


def flag_distribution(rows: list[dict]) -> list[dict]:
    """Jumlah kandidat per jenis tanda (satu kandidat dihitung sekali per jenis)."""
    counts = Counter(kind for row in rows for kind in row["jenis_tanda"])
    kinds = [key for key, _, _ in FLAG_KINDS] + ["lainnya"]
    return [
        {"jenis": FLAG_LABELS[k], "kandidat": counts[k], "persen": percent(counts[k], len(rows))}
        for k in kinds
        if counts[k]
    ]


def audit_view(rows: list[dict]) -> dict:
    """Semua bagian halaman audit dari daftar kandidat (repo.list_candidates)."""
    data = audit_rows(rows)
    return {
        "n": len(data),
        "peringatan_total": SMALL_SAMPLE_WARNING if len(data) < MIN_SAMPLE else None,
        "kelompok": [(label, group_stats(data, key)) for key, label in GROUPINGS],
        "kesepakatan": agreement(data),
        "tanda": flag_distribution(data),
        "min_sampel": MIN_SAMPLE,
    }
