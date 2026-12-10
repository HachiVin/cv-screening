"""Uji kestabilan penilaian LLM: jalankan assess beberapa kali tanpa cache.

python -m screening.stability data/samples/CV*.pdf [--runs 3] [--out data/samples/_stability]

Hasil tiap run disimpan per CV; run yang sudah ada dilewati sehingga proses bisa
dilanjutkan setelah kuota Groq pulih. Ekstraksi memakai cache tahap 3 (wajib sudah
ada), karena yang diuji hanya kestabilan penilaian.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from screening.assess import assess_cv, save_result
from screening.extract import DEFAULT_CACHE_DIR, QuotaExceededError, load_cached
from screening.pdf_reader import read_pdf
from screening.pii import mask_pii
from screening.schema import Criteria, CvExtraction, load_criteria
from screening.scoring import score_candidate


def run_once(pdf: Path, run: int, out: Path, criteria: Criteria, client_factory) -> bool:
    """Satu penilaian tanpa cache. False bila kuota habis (proses harus berhenti)."""
    path = out / f"run{run}" / f"{pdf.stem}.json"
    if path.exists():
        return True
    masked = mask_pii(read_pdf(pdf).text)
    cached = load_cached(DEFAULT_CACHE_DIR / f"{pdf.stem}.json", masked.masked_text)
    if cached is None:
        raise SystemExit(f"{pdf.name}: belum ada cache ekstraksi; jalankan screening.extract dulu")
    try:
        result = assess_cv(masked, cached.data, criteria, client_factory())
    except QuotaExceededError as exc:
        print(f"BERHENTI di run {run} {pdf.name}: {exc}")
        return False
    save_result(result, path)
    waited = sum(c.rate_limit_wait for c in result.calls)
    print(f"run {run} {pdf.name}: {result.total_tokens} token, jeda 429 {waited:.0f} s")
    return True


def summarize(pdfs: list[Path], runs: int, out: Path, criteria: Criteria) -> None:
    """Cetak label, nilai kompetensi, total, dan kategori tiap run; tandai yang berubah."""
    today = date.today()
    for pdf in pdfs:
        masked = mask_pii(read_pdf(pdf).text)
        extraction = load_cached(DEFAULT_CACHE_DIR / f"{pdf.stem}.json", masked.masked_text)
        rows = [_score_run(out / f"run{r}" / f"{pdf.stem}.json", extraction.data, criteria, today,
                           masked.masked_text)
                for r in range(1, runs + 1)]  # fmt: skip
        present = [r for r in rows if r is not None]
        changed = [k for k in ("labels", "kompetensi", "total", "kategori")
                   if len({json.dumps(r[k]) for r in present}) > 1]  # fmt: skip
        print(f"== {pdf.stem}  berubah: {', '.join(changed) or 'tidak ada'}")
        for run, row in enumerate(rows, start=1):
            print(f"  run{run}: {row if row else '(belum ada)'}")


def _score_run(path: Path, extraction: CvExtraction, criteria: Criteria, today: date,
               masked_text: str):  # fmt: skip
    if not path.exists():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    labels = [x["label"] for x in raw["labels"]]
    competencies = {c["id"]: c["nilai"] for c in raw["competencies"]}
    result = score_candidate(extraction, labels, competencies, criteria, today, masked_text)
    cancelled = [c["id"] for c in raw["competencies"] if c["dibatalkan"]]
    return {
        "labels": labels,
        "kompetensi": list(competencies.values()),
        "dibatalkan": cancelled,
        "total": result.total,
        "kategori": result.category,
        "token": raw["total_tokens"],
    }


def _main() -> None:
    from screening.config import load_settings
    from screening.extract import GroqClient

    parser = argparse.ArgumentParser(description="Uji kestabilan penilaian LLM.")
    parser.add_argument("pdfs", nargs="+", type=Path)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--out", type=Path, default=Path("data/samples/_stability"))
    parser.add_argument("--criteria", type=Path, default=Path("criteria/junior_architect.json"))
    parser.add_argument("--summary-only", action="store_true", help="hanya ringkas hasil yang ada")
    args = parser.parse_args()
    criteria = load_criteria(args.criteria)
    if not args.summary_only:
        settings = load_settings()

        def factory() -> GroqClient:
            return GroqClient(settings.groq_api_key, settings.llm_model)

        for run in range(1, args.runs + 1):
            for pdf in args.pdfs:
                if not run_once(pdf, run, args.out, criteria, factory):
                    sys.exit(2)
    summarize(args.pdfs, args.runs, args.out, criteria)


if __name__ == "__main__":
    _main()
