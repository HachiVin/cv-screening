"""Uji bias bahasa: CV yang sama dalam bahasa Inggris dan Indonesia, tata letak sama.

    python -m screening.language_bias build     # PDF dari teks sumber (tanpa LLM)
    python -m screening.language_bias run       # pipeline langsung ke Groq, TANPA database
    python -m screening.language_bias compare > evaluasi/uji_bahasa.json

Teks sumber `data/samples/_bias_bahasa/teks.json` (gitignored, tidak di-commit):
    {"kandidat": [{"nomor": 4, "blok": [{"jenis": "judul"|"teks", "en": "...", "id": "..."}]}]}
Teks sumber berasal dari teks CV yang SUDAH disamarkan, jadi PDF uji tidak memuat data
pribadi. Kedua versi memakai template yang sama (satu kolom, huruf dan ukuran sama),
sehingga yang berbeda hanya bahasanya.

`run` menyimpan hasil lengkap per PDF di `_bias_bahasa/hasil/` (gitignored) dan tidak
menulis ke database. `compare` hanya mengeluarkan angka dan status: tanpa nama, kontak,
jabatan, perusahaan, maupun kutipan.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path

from screening.extract import normalize
from screening.schema import Criteria, load_criteria

DIR = Path("data/samples/_bias_bahasa")
LANGS = ("en", "id")
# Variasi skor antar-run yang terukur (uji kestabilan, PRD 5.3).
MEASURED_VARIATION = 2.5
# Template: A4 satu kolom, Helvetica (font bawaan PDF, tanpa ligatur "fi"/"fl" yang
# akan mengubah teks hasil baca).
PAGE_W, PAGE_H, MARGIN = 595, 842, 50
STYLES = {"judul": ("hebo", 12, 8.0), "teks": ("helv", 10, 2.0)}  # font, ukuran, jarak atas
# Baris pertama CV uji: nama rekaan supaya penyamaran bekerja seperti pada CV asli (nama di
# baris teratas). Tanpa nama, penyamar bisa salah mengambil baris pendek lain sebagai nama.
FICTITIOUS_NAME = "Zarqa Rekaan"


# ---------------------------------------------------------------- PDF


def wrap(text: str, font: str, size: float, width: float) -> list[str]:
    """Pecah teks menjadi baris selebar `width` poin."""
    import pymupdf

    lines, current = [], ""
    for word in text.split():
        trial = f"{current} {word}".strip()
        if current and pymupdf.get_text_length(trial, fontname=font, fontsize=size) > width:
            lines.append(current)
            current = word
        else:
            current = trial
    return lines + ([current] if current else [])


def build_pdf(blocks: list[dict], lang: str, out: Path) -> None:
    """Tulis PDF dari blok teks dengan template yang sama untuk kedua bahasa."""
    import pymupdf

    doc, page, y = pymupdf.open(), None, float(PAGE_H)
    for block in blocks:
        font, size, gap = STYLES[block["jenis"]]
        y += gap
        for line in wrap(block[lang], font, size, PAGE_W - 2 * MARGIN):
            if page is None or y + size > PAGE_H - MARGIN:
                page, y = doc.new_page(width=PAGE_W, height=PAGE_H), float(MARGIN)
            page.insert_text((MARGIN, y + size), line, fontname=font, fontsize=size)
            y += size * 1.35
    doc.save(str(out))
    doc.close()


def pdf_path(nomor: int, lang: str) -> Path:
    return DIR / f"Kandidat {nomor} {lang}.pdf"


def build_all() -> None:
    """Buat dua PDF (en, id) per kandidat dari teks sumber."""
    source = json.loads((DIR / "teks.json").read_text(encoding="utf-8"))
    for item in source["kandidat"]:
        for lang in LANGS:
            build_pdf(item["blok"], lang, pdf_path(item["nomor"], lang))
            print(f"{pdf_path(item['nomor'], lang).name}: {len(item['blok'])} blok")


# ---------------------------------------------------------------- run (Groq, tanpa DB)


def run_one(pdf: Path, criteria: Criteria, factory, today: date) -> dict:
    """Pipeline penuh langsung ke Groq (tanpa cache, tanpa database)."""
    from screening.pipeline import PipelineContext, StepRecorder, run_pipeline

    ctx = PipelineContext(criteria, factory, embedder=None, cache_dir=None, today=today)
    rec = StepRecorder()
    result = run_pipeline(pdf.read_bytes(), ctx, rec)
    return {
        "teks_tersamar": result.masked.masked_text,
        "ekstraksi": result.extraction.data.model_dump(mode="json"),
        "kutipan_ekstraksi_gagal": result.extraction.quote_failures,
        "label": [x.model_dump(mode="json") for x in result.assessment.labels],
        "kompetensi": [asdict(c) for c in result.assessment.competencies],
        "tanda_penilaian": result.assessment.flags,
        "skor": asdict(result.score),
        "token": result.extraction.total_tokens + result.assessment.total_tokens,
        "langkah": [asdict(s) for s in rec.steps],
        "tanggal": today.isoformat(),
    }


def run_all(criteria_path: Path) -> None:
    """Jalankan semua PDF uji. Hasil yang sudah ada dilewati (bisa dilanjutkan setelah 429)."""
    from screening.config import load_settings
    from screening.extract import GroqClient

    settings, criteria = load_settings(), load_criteria(criteria_path)
    out_dir = DIR / "hasil"
    out_dir.mkdir(parents=True, exist_ok=True)

    def factory() -> GroqClient:
        return GroqClient(settings.groq_api_key, settings.llm_model)

    for pdf in sorted(DIR.glob("Kandidat * *.pdf")):
        out = out_dir / f"{pdf.stem}.json"
        if out.exists():
            continue
        result = run_one(pdf, criteria, factory, date.today())
        out.write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str), "utf-8")
        print(f"{pdf.stem}: {result['skor']['category']} {result['skor']['total']}, "
              f"{result['token']} token")  # fmt: skip


# ---------------------------------------------------------------- ringkasan anonim


def quote_languages(run: dict, other_text: str) -> dict:
    """Kutipan kompetensi/label yang diterima: berapa yang JUGA ada persis di teks versi
    bahasa lain (netral bahasa, mis. nama software) dan berapa yang hanya ada di versi ini."""
    other = normalize(other_text)
    quotes = [c["kutipan"] for c in run["kompetensi"] if c["nilai"] > 0]
    quotes += [x["kutipan"] for x in run["label"]]
    shared = sum(1 for q in quotes if normalize(q) in other)
    return {"jumlah": len(quotes), "hanya_di_versi_ini": len(quotes) - shared,
            "sama_persis_dengan_versi_lain": shared}  # fmt: skip


def summarize_run(run: dict, other_text: str) -> dict:
    """Angka dan status satu run (tanpa teks CV, jabatan, perusahaan, kutipan)."""
    score, ex = run["skor"], run["ekstraksi"]
    return {
        "bulan": {k: score["months"][k] for k in ("relevan", "sebagian", "tidak", "total")},
        "bulan_efektif": score["effective_months"],
        "jumlah_pekerjaan": len(ex["experiences"]),
        "pendidikan": [{"jenjang": e["jenjang"], "status": e["status"]} for e in ex["education"]],
        "kelas_jurusan": score["major"]["kelas"],
        "tools_ekstraksi": score["tools"],
        "label": [x["label"] for x in run["label"]],
        "kompetensi": {c["id"]: c["nilai"] for c in run["kompetensi"]},
        "kompetensi_dibatalkan": [c["id"] for c in run["kompetensi"] if c["dibatalkan"]],
        "kutipan_label_ditolak": sum("kutipan label" in f for f in run["tanda_penilaian"]),
        "kutipan_ekstraksi_gagal": len(run["kutipan_ekstraksi_gagal"]),
        "kutipan_diterima": quote_languages(run, other_text),
        "bukti_tools": score["tool_evidence"],
        "komponen": {k: round(v, 2) for k, v in score["components"].items()},
        "gerbang": {k: v["status"] for k, v in score["gates"].items()},
        "total": score["total"],
        "kategori": score["category"],
        "token": run["token"],
    }


def differences(en: dict, idn: dict) -> dict:
    """Kolom yang berbeda, dan apakah selisih total melebihi variasi terukur."""
    keys = [k for k in en if k not in ("token", "kutipan_diterima") and en[k] != idn[k]]
    gap = round(idn["total"] - en["total"], 1)
    return {"kolom_berbeda": keys, "selisih_total_id_minus_en": gap,
            "lebih_besar_dari_variasi": abs(gap) > MEASURED_VARIATION,
            "kategori_berbeda": en["kategori"] != idn["kategori"],
            "sumber_selisih": explain(en, idn)}  # fmt: skip


def explain(en: dict, idn: dict) -> list[str]:
    """Asal selisih kompetensi: nilai LLM berbeda, atau kutipan ditolak pemeriksaan kode."""
    out = []
    for cid in en["kompetensi"]:
        a, b = en["kompetensi"][cid], idn["kompetensi"][cid]
        if a == b:
            continue
        rejected = [lang for lang, run in (("en", en), ("id", idn))
                    if cid in run["kompetensi_dibatalkan"]]  # fmt: skip
        why = (f"kutipan ditolak pemeriksaan kode di versi {', '.join(rejected)}" if rejected
               else "nilai dari LLM berbeda")  # fmt: skip
        out.append(f"{cid}: en {a}, id {b} ({why})")
    return out


def compare_all() -> dict:
    """Ringkasan anonim semua kandidat uji."""
    out = []
    for nomor in sorted({int(p.stem.split()[1]) for p in (DIR / "hasil").glob("*.json")}):
        runs = {lang: json.loads((DIR / "hasil" / f"Kandidat {nomor} {lang}.json")
                                 .read_text(encoding="utf-8")) for lang in LANGS}  # fmt: skip
        en = summarize_run(runs["en"], runs["id"]["teks_tersamar"])
        idn = summarize_run(runs["id"], runs["en"]["teks_tersamar"])
        out.append({"kandidat": nomor, "tanggal_run": runs["en"]["tanggal"], "en": en, "id": idn,
                    "perbedaan": differences(en, idn)})  # fmt: skip
    return {**NOTES, "variasi_terukur": MEASURED_VARIATION, "kandidat": out}


NOTES = {
    "catatan": [
        "Indikatif, bukan bukti statistik: n = 2 kandidat, satu run per versi bahasa.",
        "Terjemahan Indonesia dibuat oleh AI (asisten pengembang, bukan Groq) dan belum "
        "diperiksa penerjemah manusia.",
        "Tanggal, angka, nama perusahaan/institusi, nama software, dan nama jurusan tidak "
        "diubah, jadi bulan tetap tertulis 'Oct 2021', 'present', dst. di versi Indonesia.",
        "Kedua versi dibuat dari teks CV yang sudah disamarkan, dengan template PDF yang sama "
        "(satu kolom, Helvetica). Baris pertama diganti nama rekaan supaya penyamaran "
        "berjalan seperti pada CV asli.",
        "Variasi terukur ±2,5 berasal dari uji kestabilan pada CV asli (satu tingkat "
        "kompetensi). Selisih di atas itu ditandai lebih_besar_dari_variasi.",
        "kutipan_diterima.hanya_di_versi_ini = kutipan yang tidak ada persis di teks versi "
        "bahasa lain; untuk versi id, ini menandakan kutipan berbahasa Indonesia.",
    ],
    "desain": "python -m screening.language_bias build|run|compare; pipeline langsung ke "
    "Groq (tanpa cache) dan tanpa database; prompt extract-v3 dan assess-v4; versi "
    "penilaian v2.1.",
}


def _main() -> None:
    parser = argparse.ArgumentParser(description="Uji bias bahasa CV (en vs id).")
    parser.add_argument("perintah", choices=("build", "run", "compare"))
    parser.add_argument("--criteria", type=Path, default=Path("criteria/junior_architect.json"))
    args = parser.parse_args()
    if args.perintah == "build":
        build_all()
    elif args.perintah == "run":
        run_all(args.criteria)
    else:
        json.dump(compare_all(), sys.stdout, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    _main()
