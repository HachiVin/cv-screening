"""Mode demo anonim (DEMO_ANONIM=1), untuk presentasi dan screenshot.

Hanya tampilan yang diubah (dashboard, CSV, DingTalk); data di database tidak diubah.
- Nama kandidat menjadi "Kandidat N", dengan N dari nama berkas "CV Sample N";
  bila tidak ada, "Kandidat #<id>".
- Nama perusahaan dari pengalaman kerja menjadi "Perusahaan A, B, ..." per kandidat,
  di semua teks yang tampil (pekerjaan, tanda, alasan, kutipan, pertanyaan wawancara).
- Email, telepon, tautan, alamat, dan tanggal lahir yang masih tersisa di teks diganti
  penanda; panel data pribadi disembunyikan (templat detail).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any

from screening.notify import Notice

HIDDEN_NOTE = "Data pribadi disembunyikan dalam mode demo."
SAMPLE_RE = re.compile(r"cv[\s_-]*sample[\s_-]*(\d+)", re.IGNORECASE)
LEGAL_PREFIX = r"(?:pt|cv|ud|pd|fa|yayasan)\.?\s+"
LEGAL_SUFFIX = r",?\s+(?:tbk|ltd|inc|llc|co)\.?"
LEGAL_PREFIX_RE = re.compile(rf"^{LEGAL_PREFIX}", re.IGNORECASE)
LEGAL_SUFFIX_RE = re.compile(rf"{LEGAL_SUFFIX}$", re.IGNORECASE)
MIN_CORE = 4  # inti nama perusahaan (tanpa PT/Tbk) yang lebih pendek tidak diganti sendiri
MIN_NAME_PART = 3  # potongan nama sependek ini tidak diganti sendiri
PLACEHOLDERS = {
    "email": "[email]", "telepon": "[telepon]", "link": "[tautan]",
    "alamat": "[alamat]", "tanggal_lahir": "[tanggal lahir]",
}  # fmt: skip


def candidate_label(kandidat_id: int, nama_file: str | None) -> str:
    """'Kandidat N' dari nama berkas 'CV Sample N', selain itu 'Kandidat #<id>'."""
    match = SAMPLE_RE.search(nama_file or "")
    return f"Kandidat {int(match.group(1))}" if match else f"Kandidat #{kandidat_id}"


def letter(index: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA."""
    text = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        text = chr(65 + rest) + text
    return text


def company_labels(companies: list[str | None]) -> dict[str, str]:
    """{nama perusahaan: 'Perusahaan A'} sesuai urutan muncul; nama yang sama (beda huruf
    besar/spasi) mendapat huruf yang sama."""
    labels: dict[str, str] = {}
    seen: dict[str, str] = {}
    for name in companies:
        key = " ".join((name or "").split()).casefold()
        if not key:
            continue
        seen.setdefault(key, f"Perusahaan {letter(len(seen))}")
        labels[name] = seen[key]
    return labels


def _words(value: str) -> str:
    """Kata-kata `value` sebagai pola regex; spasi apa saja di antaranya."""
    return r"\s+".join(re.escape(w) for w in value.split())


def _pattern(value: str) -> re.Pattern[str] | None:
    """Pola tidak peka huruf besar dan spasi, hanya utuh per kata."""
    if not value.split():
        return None
    return re.compile(rf"(?<!\w){_words(value)}(?!\w)", re.IGNORECASE)


def _company_pattern(name: str) -> re.Pattern[str] | None:
    """Inti nama perusahaan dengan bentuk badan usaha (PT, PT., CV, Tbk, ...) opsional,
    jadi "PT Bangun", "PT. Bangun", dan "Bangun" sama-sama diganti."""
    core = LEGAL_SUFFIX_RE.sub("", LEGAL_PREFIX_RE.sub("", name.strip())).strip()
    if len(core) < MIN_CORE:
        return _pattern(name)
    return re.compile(rf"(?<!\w)(?:{LEGAL_PREFIX})?{_words(core)}(?:{LEGAL_SUFFIX})?(?!\w)",
                      re.IGNORECASE)  # fmt: skip


@dataclass(frozen=True)
class DemoMask:
    """Pengganti teks untuk satu kandidat."""

    label: str
    rules: tuple[tuple[re.Pattern[str], str], ...]

    @classmethod
    def build(cls, kandidat_id: int, nama_file: str | None, personal: dict[str, Any] | None,
              experiences: list[dict] | None) -> DemoMask:  # fmt: skip
        """Dari data pribadi (kolom tabel pribadi) dan pengalaman hasil ekstraksi."""
        personal = personal or {}
        label = candidate_label(kandidat_id, nama_file)
        companies = company_labels([e.get("perusahaan") for e in experiences or []])
        found = [(c, _company_pattern(c), text) for c, text in companies.items()]
        for name in personal.get("nama") or []:
            found.append((name, _pattern(name), label))
            found += [(w, _pattern(w), label) for w in name.split() if len(w) >= MIN_NAME_PART]
        for column, text in PLACEHOLDERS.items():
            found += [(value, _pattern(value), text) for value in personal.get(column) or []]
        found.sort(key=lambda f: -len(f[0]))  # yang panjang dulu: nama lengkap sebelum potongan
        return cls(label, tuple((p, text) for _, p, text in found if p is not None))

    def text(self, value: str) -> str:
        """Ganti semua nilai yang dikenal di satu teks."""
        for pattern, replacement in self.rules:
            value = pattern.sub(replacement, value)
        return value

    def apply(self, value: Any) -> Any:
        """Ganti di semua teks dalam dict/list/tuple (objek lain dibiarkan)."""
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {k: self.apply(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return type(value)(self.apply(v) for v in value)
        return value


def mask_for_detail(detail: dict) -> DemoMask:
    """Pengganti dari data `get_candidate` (data pribadi + pengalaman tersimpan)."""
    personal = detail.get("pribadi") or {}
    data = (detail.get("ekstraksi") or {}).get("data") or {}
    return DemoMask.build(detail["kandidat"]["id"], personal.get("nama_file"), personal,
                          data.get("experiences"))  # fmt: skip


def anonymize_detail(context: dict, detail: dict) -> dict:
    """Konteks halaman detail versi demo: nama, perusahaan, dan data pribadi diganti."""
    mask = mask_for_detail(detail)
    return {**mask.apply(context), "nama": mask.label, "pribadi": {}, "demo": True}


def anonymize_list_row(row: dict) -> dict:
    """Baris daftar kandidat: nama menjadi label (daftar tidak memuat nama perusahaan)."""
    mask = DemoMask.build(row["id"], row.get("nama_file"), {"nama": row.get("nama")}, [])
    return {**mask.apply(row), "nama": [mask.label]}


def anonymize_export(
    rows: list[dict], questions: dict[int, list[str]], details: dict[int, dict]
) -> tuple[list[dict], dict[int, list[str]]]:
    """Baris dan pertanyaan CSV versi demo (per kandidat, termasuk nama perusahaan)."""
    out_rows, out_questions = [], {}
    for row in rows:
        detail = details.get(row["id"])
        if not detail:
            out_rows.append(anonymize_list_row(row))
            continue
        mask = mask_for_detail(detail)
        out_rows.append({**mask.apply(row), "nama": [mask.label]})
        out_questions[row["id"]] = mask.apply(questions.get(row["id"], []))
    return out_rows, out_questions


def anonymize_notice(notice: Notice | None, mask: DemoMask) -> Notice | None:
    """Notifikasi DingTalk versi demo. Untuk CV gagal, kolom nama (nama berkas) juga
    diganti label, karena nama berkas bisa memuat nama kandidat."""
    if notice is None:
        return None
    return replace(
        notice, nama=mask.label, alasan=mask.text(notice.alasan), profil=mask.apply(notice.profil),
        konfirmasi=mask.apply(notice.konfirmasi),
        pertanyaan=mask.apply(notice.pertanyaan), saran=mask.text(notice.saran),
    )  # fmt: skip
