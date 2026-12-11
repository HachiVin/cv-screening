"""Pembacaan teks PDF dengan PyMuPDF.

Teks diambil per blok PyMuPDF beserta koordinatnya. Satu blok kadang memuat
baris dari dua kolom sekaligus (misalnya dua judul bagian yang sejajar), jadi
blok dipecah menjadi baris; setiap baris tetap membawa nomor blok asalnya.

Urutan baca disusun begini:
1. Baris dikelompokkan menjadi pita horizontal (baris yang tumpang tindih
   secara vertikal masuk pita yang sama).
2. Pita berurutan yang berbagi celah vertikal (gutter) yang sama digabung.
3. Bila kedua sisi gutter cukup berisi, kelompok itu dianggap berkolom: kolom
   kiri dibaca sampai habis, lalu kolom kanan (rekursif untuk kolom bertingkat).
   Bila tidak (misalnya tanggal rata kanan di samping judul pekerjaan), tiap
   pita dibaca kiri lalu kanan sehingga tanggal tetap menempel pada entrinya.

OCR (Tesseract eng+ind lewat PyMuPDF) hanya untuk halaman yang tidak punya lapisan
teks atau teksnya sangat sedikit (< MIN_PAGE_CHARS). Halaman hasil OCR dicatat di
`ocr_pages` beserta waktunya; pipeline memberi tanda "dibaca lewat OCR, perlu dicek".
Bila OCR tidak tersedia atau tetap tidak menghasilkan teks, dokumen ditandai `needs_ocr`.
"""

from __future__ import annotations

import argparse
import os
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

MIN_GUTTER = 10.0  # lebar minimal celah vertikal antarkolom (pt); CV 3 punya celah 11 pt
MIN_COLUMN_LINES = 2  # minimal baris per sisi agar dianggap kolom sungguhan
ROW_TOLERANCE = 3.0  # selisih titik tengah y agar dua baris dianggap sebaris (pt)
MIN_PAGE_CHARS = 20  # karakter non-spasi minimal agar halaman dianggap berteks
MIN_DOC_CHARS = 100  # karakter non-spasi minimal agar dokumen dianggap berteks

OCR_LANGUAGES = "eng+ind"
OCR_DPI = 300

SINGLE_COLUMN = "single_column"
MULTI_COLUMN = "multi_column"


@dataclass(frozen=True)
class Block:
    """Potongan teks dengan koordinat (pt, titik asal di kiri atas halaman)."""

    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    page: int = 0
    block_no: int = 0

    @property
    def y_mid(self) -> float:
        """Titik tengah vertikal."""
        return (self.y0 + self.y1) / 2


@dataclass(frozen=True)
class PageInfo:
    """Ringkasan satu halaman."""

    page: int
    layout: str
    has_text: bool
    has_images: bool


@dataclass(frozen=True)
class PdfText:
    """Hasil pembacaan satu PDF."""

    text: str
    page_count: int
    char_count: int
    needs_ocr: bool
    pages: list[PageInfo]
    blocks: list[Block]  # dalam urutan baca
    ocr_pages: list[int] = field(default_factory=list)  # nomor halaman (mulai 1) hasil OCR
    ocr_seconds: list[float] = field(default_factory=list)  # waktu OCR per halaman itu

    @property
    def layout(self) -> str:
        """Layout dokumen: berkolom bila ada satu halaman saja yang berkolom."""
        if any(p.layout == MULTI_COLUMN for p in self.pages):
            return MULTI_COLUMN
        return SINGLE_COLUMN


# ---------------------------------------------------------------- pengurutan


def order_blocks(blocks: list[Block]) -> tuple[list[Block], bool]:
    """Urutkan blok satu halaman sesuai urutan baca.

    Mengembalikan (blok terurut, apakah ditemukan layout berkolom).
    Blok yang teksnya kosong dibuang.
    """
    items = [b for b in blocks if b.text.strip()]
    if len(items) <= 1:
        return items, False
    ordered: list[Block] = []
    multi = False
    for group in _group_bands(_split_bands(items)):
        part, is_multi = _order_group(group)
        ordered.extend(part)
        multi = multi or is_multi
    return ordered, multi


def _split_bands(blocks: list[Block]) -> list[list[Block]]:
    """Pecah blok menjadi pita horizontal; blok yang tumpang tindih di y satu pita."""
    bands: list[list[Block]] = []
    bottom = float("-inf")
    for block in sorted(blocks, key=lambda b: (b.y0, b.x0)):
        if bands and block.y0 < bottom - 0.5:
            bands[-1].append(block)
            bottom = max(bottom, block.y1)
        else:
            bands.append([block])
            bottom = block.y1
    return bands


def _gutters(blocks: list[Block]) -> list[tuple[float, float]]:
    """Celah vertikal internal (tidak tertutup blok mana pun) selebar >= MIN_GUTTER."""
    spans = sorted((b.x0, b.x1) for b in blocks)
    gaps: list[tuple[float, float]] = []
    reach = spans[0][1]
    for x0, x1 in spans[1:]:
        if x0 - reach >= MIN_GUTTER:
            gaps.append((reach, x0))
        reach = max(reach, x1)
    return gaps


def _widest_gutter(blocks: list[Block]) -> tuple[float, float] | None:
    gaps = _gutters(blocks)
    return max(gaps, key=lambda g: g[1] - g[0]) if gaps else None


def _group_bands(bands: list[list[Block]]) -> list[list[list[Block]]]:
    """Gabungkan pita berurutan selama gabungannya masih punya gutter.

    Pita di ujung kelompok yang hanya berisi satu sisi (biasanya judul bagian
    berikutnya) dilepas agar tidak ikut terbaca di dalam kolom.
    """
    groups: list[list[list[Block]]] = []
    current: list[list[Block]] = []
    for band in bands:
        if current and _gutters(_flatten(current) + band):
            current.append(band)
            continue
        groups.extend(_trim_one_sided(current))
        current = [band]
    groups.extend(_trim_one_sided(current))
    return groups


def _trim_one_sided(group: list[list[Block]]) -> list[list[list[Block]]]:
    """Lepas pita di awal/akhir kelompok yang tidak punya gutter sendiri.

    Pita seperti itu biasanya nama, judul bagian, atau judul bagian berikutnya;
    masing-masing menjadi kelompok tersendiri agar tidak ikut terbaca sebagai kolom.
    """
    if not group:
        return []
    head: list[list[list[Block]]] = []
    tail: list[list[list[Block]]] = []
    while len(group) > 1 and _detached(group[0], _flatten(group[1:]), below=False):
        head.append([group.pop(0)])
    while len(group) > 1 and _detached(group[-1], _flatten(group[:-1]), below=True):
        tail.insert(0, [group.pop()])
    return [*head, group, *tail]


def _detached(band: list[Block], rest: list[Block], below: bool) -> bool:
    """Pita tanpa gutter yang tidak menyambung langsung ke baris kelompok.

    Baris yang menempel tepat di atas/bawah baris lain pada sisi yang sama
    adalah lanjutan kolom, bukan judul yang berdiri sendiri.
    """
    if _gutters(band):
        return False
    upper, lower = (rest, band) if below else (band, rest)
    return not any(_stacked(u, low) for u in upper for low in lower)


def _stacked(upper: Block, lower: Block) -> bool:
    """Apakah `lower` tepat di bawah `upper` (jarak < tinggi baris, x bertumpuk)?"""
    x_overlap = min(upper.x1, lower.x1) - max(upper.x0, lower.x0) > 0
    gap = lower.y0 - upper.y1
    return x_overlap and -0.5 <= gap < upper.y1 - upper.y0


def _is_label_layout(left: list[Block], right: list[Block]) -> bool:
    """Apakah sisi yang lebih sedikit hanya label sebaris (judul di margin, tanggal)?

    Ciri: hampir semua barisnya tumpang tindih secara vertikal dengan baris di
    sisi lain, dan tiap barisnya berdiri sendiri (tidak bertumpuk rapat seperti
    paragraf kolom).
    """
    small, large = sorted((left, right), key=len)
    if _has_stacked_lines(small):
        return False
    aligned = sum(1 for s in small if any(_y_overlap(s, o) > 1.0 for o in large))
    return aligned >= 0.8 * len(small)


def _y_overlap(a: Block, b: Block) -> float:
    return min(a.y1, b.y1) - max(a.y0, b.y0)


def _has_stacked_lines(blocks: list[Block]) -> bool:
    """Apakah ada dua baris berurutan yang jaraknya kurang dari tinggi satu baris?"""
    ordered = sorted(blocks, key=lambda b: b.y0)
    return any(_stacked(prev, nxt) for prev, nxt in zip(ordered, ordered[1:], strict=False))


def _order_group(group: list[list[Block]]) -> tuple[list[Block], bool]:
    """Urutkan satu kelompok pita: per kolom bila berkolom, per pita bila tidak."""
    lines = _flatten(group)
    gap = _widest_gutter(lines)
    if gap is None:
        return _order_rows(lines), False
    left = [b for b in lines if b.x1 <= gap[0]]
    right = [b for b in lines if b.x0 >= gap[1]]
    enough = len(left) >= MIN_COLUMN_LINES and len(right) >= MIN_COLUMN_LINES
    if enough and not _is_label_layout(left, right):
        left_sorted, _ = order_blocks(left)
        right_sorted, _ = order_blocks(right)
        return left_sorted + right_sorted, True
    ordered: list[Block] = []
    for band in group:
        ordered.extend(_order_band(band))
    return ordered, False


def _order_band(band: list[Block]) -> list[Block]:
    """Urutkan satu pita: sisi kiri gutter terlebih dulu, lalu sisi kanan."""
    gap = _widest_gutter(band) if len(band) > 1 else None
    if gap is None:
        return _order_rows(band)
    left = [b for b in band if b.x1 <= gap[0]]
    right = [b for b in band if b.x0 >= gap[1]]
    return _order_band(left) + _order_band(right)


def _order_rows(blocks: list[Block]) -> list[Block]:
    """Urutkan per baris (titik tengah y), lalu dari kiri ke kanan."""
    rows: list[list[Block]] = []
    for block in sorted(blocks, key=lambda b: b.y_mid):
        if rows and abs(block.y_mid - rows[-1][0].y_mid) <= ROW_TOLERANCE:
            rows[-1].append(block)
        else:
            rows.append([block])
    return [b for row in rows for b in sorted(row, key=lambda b: b.x0)]


def _flatten(group: list[list[Block]]) -> list[Block]:
    return [b for band in group for b in band]


def join_blocks(blocks: list[Block]) -> str:
    """Gabungkan blok terurut menjadi teks; blok sebaris disambung dengan spasi."""
    parts: list[str] = []
    prev: Block | None = None
    for block in blocks:
        if prev is not None:
            same_row = abs(block.y_mid - prev.y_mid) <= ROW_TOLERANCE and block.x0 >= prev.x1
            parts.append(" " if same_row else "\n")
        parts.append(block.text.strip())
        prev = block
    return "".join(parts)


# ---------------------------------------------------------------- pembacaan


def page_blocks(page: pymupdf.Page, page_no: int) -> list[Block]:
    """Ambil teks halaman per blok PyMuPDF, dipecah per baris dengan koordinatnya."""
    blocks: list[Block] = []
    for block_no, raw in enumerate(page.get_text("dict")["blocks"]):
        if raw.get("type") != 0:  # 1 = gambar
            continue
        for line in raw["lines"]:
            text = "".join(span["text"] for span in line["spans"]).strip()
            if text:
                x0, y0, x1, y1 = line["bbox"]
                blocks.append(Block(x0, y0, x1, y1, text, page_no, block_no))
    return blocks


def _non_space_len(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


OcrFn = Callable[[pymupdf.Page, int], list[Block]]


def tessdata_dir() -> str | None:
    """Folder tessdata bila Tesseract terpasang (TESSDATA_PREFIX, atau cari PyMuPDF)."""
    if not shutil.which("tesseract"):
        return None
    prefix = os.getenv("TESSDATA_PREFIX")
    if prefix and Path(prefix).is_dir():
        return prefix
    try:
        return pymupdf.get_tessdata()
    except Exception:  # PyMuPDF melempar bila tessdata tidak ditemukan
        return None


def tesseract_ocr(page: pymupdf.Page, page_no: int) -> list[Block]:
    """OCR satu halaman (eng+ind, 300 dpi) lalu ambil bloknya seperti teks biasa."""
    textpage = page.get_textpage_ocr(language=OCR_LANGUAGES, dpi=OCR_DPI, full=True,
                                     tessdata=tessdata_dir())  # fmt: skip
    blocks: list[Block] = []
    for block_no, raw in enumerate(page.get_text("dict", textpage=textpage)["blocks"]):
        for line in raw.get("lines", []):
            text = "".join(span["text"] for span in line["spans"]).strip()
            if text:
                blocks.append(Block(*line["bbox"], text, page_no, block_no))
    return blocks


def default_ocr() -> OcrFn | None:
    """OCR Tesseract bila tersedia; None bila tidak (halaman tanpa teks -> needs_ocr)."""
    return tesseract_ocr if tessdata_dir() else None


def _read_page(page: pymupdf.Page, page_no: int, ocr: OcrFn | None) -> tuple:
    """(blok terurut, berkolom, waktu OCR atau None). OCR hanya bila teks sangat sedikit."""
    blocks = page_blocks(page, page_no)
    seconds = None
    if ocr is not None and _non_space_len(" ".join(b.text for b in blocks)) < MIN_PAGE_CHARS:
        started = time.perf_counter()
        blocks = ocr(page, page_no)
        seconds = round(time.perf_counter() - started, 2)
    ordered, multi = order_blocks(blocks)
    return ordered, multi, seconds


def read_document(doc: pymupdf.Document, ocr: OcrFn | None = None) -> PdfText:
    """Baca dokumen PyMuPDF yang sudah terbuka. `ocr` dipakai untuk halaman tanpa teks."""
    texts: list[str] = []
    pages: list[PageInfo] = []
    ordered_all: list[Block] = []
    ocr_pages: list[int] = []
    ocr_seconds: list[float] = []
    for page_no, page in enumerate(doc):
        ordered, multi, seconds = _read_page(page, page_no, ocr)
        page_text = join_blocks(ordered)
        has_text = _non_space_len(page_text) >= MIN_PAGE_CHARS
        if seconds is not None and has_text:
            ocr_pages.append(page_no + 1)
            ocr_seconds.append(seconds)
        layout = MULTI_COLUMN if multi else SINGLE_COLUMN
        pages.append(PageInfo(page_no, layout, has_text, bool(page.get_images())))
        texts.append(page_text)
        ordered_all.extend(ordered)
    text = "\n\n".join(t for t in texts if t)
    scanned_page = any(p.has_images and not p.has_text for p in pages)
    needs_ocr = scanned_page or _non_space_len(text) < MIN_DOC_CHARS
    return PdfText(text, doc.page_count, len(text), needs_ocr, pages, ordered_all,
                   ocr_pages, ocr_seconds)  # fmt: skip


def read_pdf(path: str | Path, ocr: OcrFn | None = None) -> PdfText:
    """Baca PDF dari path. OCR hanya bila diberikan (CLI dan cache memakai teks saja)."""
    with pymupdf.open(path) as doc:
        return read_document(doc, ocr)


def read_pdf_bytes(data: bytes, ocr: OcrFn | None = None) -> PdfText:
    """Baca PDF dari isi file (mis. unggahan API). ValueError bila bukan PDF yang valid."""
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except (pymupdf.FileDataError, RuntimeError) as exc:
        raise ValueError(f"file bukan PDF yang bisa dibaca: {exc}") from exc
    with doc:
        return read_document(doc, ocr)


def _main() -> None:
    """CLI: python -m screening.pdf_reader CV.pdf ... --out folder"""
    parser = argparse.ArgumentParser(description="Ekstrak teks PDF dengan urutan baca.")
    parser.add_argument("pdfs", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    for pdf in args.pdfs:
        result = read_pdf(pdf)
        (args.out / f"{pdf.stem}.txt").write_text(result.text, encoding="utf-8")
        per_page = ", ".join(p.layout for p in result.pages)
        print(
            f"{pdf.name}: halaman={result.page_count} karakter={result.char_count} "
            f"layout={result.layout} [{per_page}] needs_ocr={result.needs_ocr}"
        )


if __name__ == "__main__":
    _main()
