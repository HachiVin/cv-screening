"""Uji bias bahasa: CV yang sama dalam bahasa Inggris dan Indonesia, tata letak sama.

    python -m screening.language_bias build     # PDF dari teks sumber (tanpa LLM)
    python -m screening.language_bias run       # pipeline langsung ke Groq, TANPA database
    python -m screening.language_bias retry     # coba ulang kutipan gagal (v2.2), per item
    python -m screening.language_bias ocr       # Kandidat 4 sebagai PDF gambar (di container)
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
from screening.quote_retry import from_cache, run_retries, to_cache
from screening.schema import (
    Assessment,
    CompetencyRating,
    Criteria,
    CvExtraction,
    JobRelevance,
    load_criteria,
)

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


def run_one(pdf: Path, criteria: Criteria, factory, today: date, ocr=None) -> dict:
    """Pipeline penuh langsung ke Groq (tanpa cache, tanpa database)."""
    from screening.pipeline import PipelineContext, StepRecorder, run_pipeline

    ctx = PipelineContext(criteria, factory, embedder=None, cache_dir=None, today=today,
                          ocr=ocr)  # fmt: skip
    rec = StepRecorder()
    result = run_pipeline(pdf.read_bytes(), ctx, rec)
    return {
        "ocr_halaman": result.pdf.ocr_pages,
        "ocr_detik": result.pdf.ocr_seconds,
        "teks_tersamar": result.masked.masked_text,
        "ekstraksi": result.extraction.data.model_dump(mode="json"),
        "kutipan_ekstraksi_gagal": result.extraction.quote_failures,
        "label": [x.model_dump(mode="json") for x in result.assessment.labels],
        "kompetensi": [asdict(c) for c in result.assessment.competencies],
        "tanda_penilaian": result.assessment.flags,
        "skor": asdict(result.score),
        "token": result.extraction.total_tokens
        + result.assessment.total_tokens
        + result.assessment.retry_tokens,
        "kutipan_ulang": to_cache(result.assessment.retries),
        "langkah": [asdict(s) for s in rec.steps],
        "tanggal": today.isoformat(),
    }


def stored_answer(run: dict) -> Assessment:
    """Jawaban LLM asli dari hasil tersimpan (sebelum kutipan pengganti)."""
    if run.get("jawaban_awal"):
        return Assessment.model_validate(run["jawaban_awal"])
    return Assessment(
        pekerjaan=[JobRelevance.model_validate(x) for x in run["label"]],
        kompetensi=[CompetencyRating(id=c["id"], nilai=c["nilai_llm"], alasan=c["alasan"],
                                     kutipan=c["kutipan"]) for c in run["kompetensi"]],
    )  # fmt: skip


def apply_quote_retries(run: dict, criteria: Criteria, factory) -> tuple[dict, int]:
    """Coba ulang kutipan gagal pada hasil tersimpan, lalu hitung ulang skor (v2.2).
    Hanya item yang gagal memanggil LLM. Kembalikan (hasil baru, token baru)."""
    from screening.assess import finalize
    from screening.scoring import score_candidate

    answer, text = stored_answer(run), run["teks_tersamar"]
    old = from_cache(run.get("kutipan_ulang"))
    retries = run_retries(answer, text, criteria, factory, old)
    computed = {"presisi_mulai", "presisi_selesai"}
    data = {**run["ekstraksi"], "experiences": [
        {k: v for k, v in e.items() if k not in computed} for e in run["ekstraksi"]["experiences"]
    ]}  # fmt: skip
    extraction = CvExtraction.model_validate(data)
    result = finalize(answer, extraction, text, "", "", [], retries=retries)
    labels = [x.label for x in result.labels]
    comps = {c.id: c.nilai for c in result.competencies}
    score = score_candidate(extraction, labels, comps, criteria,
                            date.fromisoformat(run["tanggal"]), text)  # fmt: skip
    new_tokens = sum(r.tokens for r in retries if not r.from_cache)
    return {
        **run, "jawaban_awal": answer.model_dump(mode="json"),
        "skor_v2_1": run.get("skor_v2_1") or run["skor"],
        "label": [x.model_dump(mode="json") for x in result.labels],
        "kompetensi": [asdict(c) for c in result.competencies],
        "tanda_penilaian": result.flags, "skor": asdict(score),
        "kutipan_ulang": to_cache(retries), "token": run["token"] + new_tokens,
    }, new_tokens  # fmt: skip


def retry_all(criteria_path: Path) -> None:
    """Terapkan coba ulang kutipan (v2.2) pada semua hasil tersimpan."""
    from screening.config import load_settings
    from screening.extract import GroqClient

    settings, criteria = load_settings(), load_criteria(criteria_path)

    def factory() -> GroqClient:
        return GroqClient(settings.groq_api_key, settings.llm_model)

    for path in sorted((DIR / "hasil").glob("*.json")):
        run = json.loads(path.read_text(encoding="utf-8"))
        updated, tokens = apply_quote_retries(run, criteria, factory)
        path.write_text(json.dumps(updated, ensure_ascii=False, indent=1, default=str), "utf-8")
        saved = sum(r["ditemukan"] for r in updated["kutipan_ulang"])
        print(f"{path.stem}: {len(updated['kutipan_ulang'])} kutipan diulang, {saved} "
              f"diselamatkan, {tokens} token baru; {updated['skor_v2_1']['total']} -> "
              f"{updated['skor']['total']} {updated['skor']['category']}")  # fmt: skip


# ---------------------------------------------------------------- OCR (D3)


def image_only_pdf(src: Path, dst: Path, dpi: int = 200) -> None:
    """Salin PDF sebagai gambar saja (tiap halaman dirender), tanpa lapisan teks."""
    import pymupdf

    with pymupdf.open(src) as doc, pymupdf.open() as out:
        for page in doc:
            pix = page.get_pixmap(dpi=dpi)
            new = out.new_page(width=page.rect.width, height=page.rect.height)
            new.insert_image(new.rect, pixmap=pix)
        out.save(str(dst))


def text_similarity(a: str, b: str) -> float:
    """Kemiripan kata (difflib) antara dua teks setelah normalisasi, 0-1."""
    from difflib import SequenceMatcher

    return round(SequenceMatcher(None, normalize(a).split(), normalize(b).split()).ratio(), 3)


def ocr_all(criteria_path: Path) -> None:
    """Kandidat 4 (en, id) sebagai PDF gambar -> pipeline dengan OCR -> bandingkan."""
    from screening.config import load_settings
    from screening.extract import GroqClient
    from screening.pdf_reader import default_ocr

    settings, criteria, ocr = load_settings(), load_criteria(criteria_path), default_ocr()

    def factory() -> GroqClient:
        return GroqClient(settings.groq_api_key, settings.llm_model)

    if ocr is None:
        raise SystemExit("Tesseract tidak tersedia; jalankan di container app")
    out_dir = DIR / "ocr"
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = []
    for lang in LANGS:
        text_run = json.loads((DIR / "hasil" / f"Kandidat 4 {lang}.json").read_text("utf-8"))
        pdf = out_dir / f"Kandidat 4 {lang} gambar.pdf"
        image_only_pdf(pdf_path(4, lang), pdf)
        path = out_dir / f"Kandidat 4 {lang} gambar.json"
        if not path.exists():
            day = date.fromisoformat(text_run["tanggal"])
            run = run_one(pdf, criteria, factory, day, ocr)
            path.write_text(json.dumps(run, ensure_ascii=False, indent=1, default=str), "utf-8")
        run = json.loads(path.read_text("utf-8"))
        summary.append(compare_ocr(lang, text_run, run))
    (out_dir / "ringkasan.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    json.dump(summary, sys.stdout, ensure_ascii=False, indent=1)


def compare_ocr(lang: str, text_run: dict, ocr_run: dict) -> dict:
    """Versi teks vs versi OCR: kemiripan teks, ringkasan anonim keduanya, perbedaan."""
    text = summarize_run(text_run, ocr_run["teks_tersamar"])
    ocr = summarize_run(ocr_run, text_run["teks_tersamar"])
    ignored = ("token", "kutipan_diterima", "v2_1", "kutipan_diulang", "kutipan_diselamatkan")
    return {
        "versi": lang, "ocr_halaman": ocr_run["ocr_halaman"], "ocr_detik": ocr_run["ocr_detik"],
        "kemiripan_teks": text_similarity(text_run["teks_tersamar"], ocr_run["teks_tersamar"]),
        "teks": text, "ocr": ocr,
        "kolom_berbeda": [k for k in text if k not in ignored and text[k] != ocr[k]],
        "token_ocr_run": ocr_run["token"],
    }  # fmt: skip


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
        "kutipan_diulang": len(run.get("kutipan_ulang") or []),
        "kutipan_diselamatkan": sum(r["ditemukan"] for r in run.get("kutipan_ulang") or []),
        "v2_1": {
            "total": (run.get("skor_v2_1") or score)["total"],
            "kategori": (run.get("skor_v2_1") or score)["category"],
        },
        "token": run["token"],
    }


def differences(en: dict, idn: dict) -> dict:
    """Kolom yang berbeda, dan apakah selisih total melebihi variasi terukur."""
    ignored = ("token", "kutipan_diterima", "v2_1")
    keys = [k for k in en if k not in ignored and en[k] != idn[k]]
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
    "desain": "python -m screening.language_bias build|run|retry|compare; pipeline langsung "
    "ke Groq (tanpa cache) dan tanpa database; prompt extract-v3 dan assess-v4; versi "
    "penilaian v2.2 (retry: coba ulang kutipan gagal pada hasil run v2.1 yang tersimpan, "
    "hanya item yang gagal memanggil Groq). Kolom v2_1 = total dan kategori sebelum "
    "coba ulang kutipan.",
}


def _main() -> None:
    parser = argparse.ArgumentParser(description="Uji bias bahasa CV (en vs id).")
    parser.add_argument("perintah", choices=("build", "run", "retry", "ocr", "compare"))
    parser.add_argument("--criteria", type=Path, default=Path("criteria/junior_architect.json"))
    args = parser.parse_args()
    if args.perintah == "build":
        build_all()
    elif args.perintah == "run":
        run_all(args.criteria)
    elif args.perintah == "retry":
        retry_all(args.criteria)
    elif args.perintah == "ocr":
        ocr_all(args.criteria)
    else:
        json.dump(compare_all(), sys.stdout, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    _main()
