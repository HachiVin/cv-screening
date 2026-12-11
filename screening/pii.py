"""Penyamaran data pribadi sebelum teks CV dikirim ke LLM (PRD bagian 7).

`mask_pii` mengembalikan teks tersamar dan data asli yang ditemukan secara
terpisah. Data asli tidak boleh ikut ke LLM; nantinya disimpan di tabel
tersendiri. `find_leaks` memeriksa ulang bahwa data yang ditemukan tidak lagi
muncul di teks tersamar.

Urutan penyamaran penting: email dan link lebih dulu (sering memuat nama),
lalu telepon, tanggal lahir, alamat, dan terakhir nama.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from screening.tool_evidence import heading_kind

NAME_TAG = "[NAMA]"
EMAIL_TAG = "[EMAIL]"
PHONE_TAG = "[TELEPON]"
BIRTH_TAG = "[TANGGAL_LAHIR]"
ADDRESS_TAG = "[ALAMAT]"
LINK_TAG = "[LINK]"

HEADER_LINES = 6  # nama dan kontak dicari di baris-baris teratas
HEADER_MAX_LINE = 90  # baris lebih panjang dianggap paragraf; header berakhir di situ
PROSE_MIN_WORDS = 8
ADDRESS_MAX_SEGMENT = 80

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")

PROFILE_DOMAINS = (
    r"linkedin\.com|github\.com|behance\.net|dribbble\.com|instagram\.com|facebook\.com"
    r"|twitter\.com|x\.com|tiktok\.com|youtube\.com|issuu\.com|medium\.com|wa\.me|t\.me"
)
LINK_RE = re.compile(
    rf"(?i:https?://\S+|www\.\S+|(?:[\w-]+\.)?(?:{PROFILE_DOMAINS})/\S*)"
    r"|(?i:\b(?:linkedin|instagram|github|behance|ig)\s*:\s*)\S+"
)

# HP Indonesia: +62 / 62 / 0, lalu 8xx; boleh spasi, tanda hubung, titik, kurung.
PHONE_RE = re.compile(
    r"(?<![\w+(])(?:\(?\+\s?62\)?|\(?62\)?|\(?0)[\s.\-]?\(?8\d{1,3}\)?(?:[\s.\-]?\d){5,10}(?!\d)"
)

MONTHS = (
    r"jan(?:uari|uary)?|feb(?:ruari|ruary)?|mar(?:et|ch)?|apr(?:il)?|mei|may"
    r"|jun(?:i|e)?|jul(?:i|y)?|agu(?:stus)?|aug(?:ust)?|sep(?:t(?:ember)?)?"
    r"|okt(?:ober)?|oct(?:ober)?|nov(?:ember)?|des(?:ember)?|dec(?:ember)?"
)
DATE = (
    rf"(?i:\d{{1,2}}[\s./-]*(?:{MONTHS})\.?[\s./-]*\d{{4}}"
    rf"|(?:{MONTHS})\.?\s+\d{{1,2}},?\s+\d{{4}}"
    r"|\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{4}-\d{2}-\d{2})"
)
PLACE = r"[A-Z][\w.'-]*(?:[ ][A-Z][\w.'-]*){0,3}"
BIRTH_LABEL = (
    r"(?i:tempat\s*(?:[,/&-]|dan)?\s*tanggal\s+lahir|tempat\s*/\s*tgl\.?\s*lahir"
    r"|\bttl\b|tanggal\s+lahir|tgl\.?\s*lahir|place\s*(?:[,/&]|and)?\s*date\s+of\s+birth"
    r"|date\s+of\s+birth|birth\s*date|\bdob\b)"
)
BIRTH_RES = (
    re.compile(rf"(?P<label>{BIRTH_LABEL}\s*[:\-]?\s*)(?P<value>(?:{PLACE}\s*,\s*)?{DATE})"),
    re.compile(
        rf"(?P<label>(?i:\bborn|\blahir)(?i:\s+(?:in|at|on|di|pada))?\s+)"
        rf"(?P<value>(?:{PLACE}\s*,?\s*(?i:(?:on|pada)\s+)?)?{DATE})"
    ),
    re.compile(
        r"(?P<label>(?i:\b(?:usia|umur|age)\s*[:\-]\s*))"
        r"(?P<value>\d{2}(?i:\s*(?:tahun|th|years?(?:\s+old)?))?)\b"
    ),
)

ADDRESS_LABEL_RE = re.compile(r"(?i:\b(?:alamat|address|domisili)\s*[:\-]\s*)(?P<value>[^|\n]+)")
STREET_RE = re.compile(
    r"(?i:\b(?:jl|jln|jalan|gg|gang|komp|kompleks|komplek|perum|perumahan|blok|street|road"
    r"|kav|kel|kelurahan|kec|kecamatan|desa|dusun|apartemen|apartment)\b"
    r"|\b(?:no|nomor|rt|rw|block)\.?\s*\d)"
)
HOUSE_NUMBER_RE = re.compile(r"\b\d{1,3}[A-Za-z]?\b")  # maks. 3 digit: tahun tidak ikut
POSTAL_RE = re.compile(r"\b\d{5}\b")

NAME_TOKEN_RE = re.compile(r"[^\W\d_][^\W\d_'.\-]*\.?", re.UNICODE)
NAME_LABEL_RE = re.compile(r"(?i)^\s*(?:nama(?:\s+lengkap)?|name|full\s+name)\s*[:\-]\s*")
NOT_NAME_WORDS = {
    "curriculum", "vitae", "resume", "cv", "profile", "profil", "architect", "architectural",
    "drafter", "designer", "design", "interior", "engineer", "junior", "senior", "intern",
    "visualization", "about", "me", "contact", "kontak", "ringkasan", "summary", "data",
    "pribadi", "personal", "information", "portfolio", "experience", "experiences",
    "education", "skills", "pendidikan", "pengalaman", "keahlian", "work", "kerja",
    "objective", "riwayat", "hidup", "daftar",
}  # fmt: skip
NAME_PARTICLES = {"bin", "binti", "van", "von", "de", "da", "al"}
NAME_MAX_WORDS = 4
# Kata umum Indonesia dan Inggris. Baris yang memuatnya bukan nama, dan kata ini TIDAK
# PERNAH disamarkan sebagai bagian nama. Hanya kata fungsi: kata satu huruf ("a", "i")
# sengaja tidak dimasukkan supaya inisial nama ("Budi A.") tetap dikenali.
STOPWORDS = {
    # Indonesia
    "yang", "dan", "di", "ke", "dari", "untuk", "dengan", "pada", "dalam", "atau", "ini",
    "itu", "adalah", "sebagai", "saya", "kami", "kita", "oleh", "juga", "tidak", "akan",
    "serta", "para", "bagi", "tentang", "hingga", "sampai", "karena", "agar", "secara",
    "yaitu", "telah", "sudah", "dapat", "bisa", "lebih", "sangat", "antara", "atas",
    "bawah", "setiap", "semua", "tersebut", "melalui", "terhadap", "baik", "sedang",
    # Inggris
    "the", "and", "of", "to", "in", "for", "with", "on", "at", "by", "from", "as", "an",
    "is", "are", "was", "were", "be", "been", "or", "my", "me", "our", "your", "that",
    "this", "these", "those", "into", "about", "over", "under", "through", "not", "it",
    "its", "has", "have", "had", "will", "can", "while", "who", "which", "all", "both",
}  # fmt: skip
NAME_NOT_FOUND_FLAG = "nama tidak terdeteksi"


@dataclass
class PiiFound:
    """Data pribadi asli yang ditemukan. Tidak pernah dikirim ke LLM."""

    names: list[str] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    birth_dates: list[str] = field(default_factory=list)
    addresses: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class MaskResult:
    """Teks tersamar dan data asli, terpisah."""

    masked_text: str
    found: PiiFound


def mask_pii(text: str) -> MaskResult:
    """Samarkan nama, email, telepon, tanggal lahir, alamat, dan link profil."""
    found = PiiFound()
    names = detect_names(text)
    text = _replace(EMAIL_RE, text, EMAIL_TAG, found.emails)
    text = _replace(LINK_RE, text, LINK_TAG, found.links)
    text = _replace(PHONE_RE, text, PHONE_TAG, found.phones)
    for pattern in BIRTH_RES:
        text = _replace_value(pattern, text, BIRTH_TAG, found.birth_dates)
    text = mask_addresses(text, found.addresses)
    text = mask_names(text, names, found.names)
    return MaskResult(text, found)


def _replace(pattern: re.Pattern[str], text: str, tag: str, sink: list[str]) -> str:
    """Ganti seluruh kecocokan dengan tag; catat nilai aslinya."""

    def repl(match: re.Match[str]) -> str:
        _remember(sink, match.group(0).strip())
        return tag

    return pattern.sub(repl, text)


def _replace_value(pattern: re.Pattern[str], text: str, tag: str, sink: list[str]) -> str:
    """Ganti hanya grup `value`; label seperti "born in" tetap terbaca."""

    def repl(match: re.Match[str]) -> str:
        _remember(sink, match.group("value").strip())
        return match.group("label") + tag

    return pattern.sub(repl, text)


def _remember(sink: list[str], value: str) -> None:
    if value and value not in sink:
        sink.append(value)


# ---------------------------------------------------------------- alamat


def mask_addresses(text: str, sink: list[str]) -> str:
    """Samarkan alamat di header dan di baris berlabel (Alamat/Address/Domisili).

    Hanya bagian jalan, nomor rumah, kelurahan/kecamatan, dan kode pos yang
    disamarkan; nama kota/kabupaten dan provinsi tetap terbaca.
    """

    def labeled(match: re.Match[str]) -> str:
        value = match.group("value")
        return match.group(0).replace(value, _mask_address_segment(value, sink, labeled=True))

    text = ADDRESS_LABEL_RE.sub(labeled, text)
    lines = text.split("\n")
    for i in range(min(HEADER_LINES, len(lines))):
        if _is_prose(lines[i]):
            break
        segments = lines[i].split("|")
        lines[i] = "|".join(_mask_address_segment(s, sink, labeled=False) for s in segments)
    return "\n".join(lines)


def _is_prose(line: str) -> bool:
    """Baris paragraf (bukan kontak/alamat): header dianggap berakhir di sini."""
    if len(line) > HEADER_MAX_LINE:
        return True
    looks_contact = "|" in line or STREET_RE.search(line) or POSTAL_RE.search(line)
    return len(line.split()) >= PROSE_MIN_WORDS and not looks_contact


def _mask_address_segment(segment: str, sink: list[str], labeled: bool) -> str:
    """Samarkan satu potongan alamat yang dipisah koma."""
    if not _looks_like_address(segment, labeled):
        return segment
    parts = segment.split(",")
    masked: list[str] = []
    for part in parts:
        if STREET_RE.search(part) or HOUSE_NUMBER_RE.search(POSTAL_RE.sub("", part)):
            _remember(sink, part.strip())
            lead = part[: len(part) - len(part.lstrip())]
            masked.append(lead + ADDRESS_TAG)
            continue
        masked.append(_mask_postal(part, sink))
    return ",".join(_collapse_tags(masked))


def _looks_like_address(segment: str, labeled: bool) -> bool:
    """Potongan header dianggap alamat bila ada kata jalan, kode pos, atau koma+nomor."""
    if labeled:
        return True
    if len(segment) > ADDRESS_MAX_SEGMENT:
        return False
    has_number = HOUSE_NUMBER_RE.search(segment) is not None
    return bool(
        STREET_RE.search(segment) or POSTAL_RE.search(segment) or ("," in segment and has_number)
    )


def _mask_postal(part: str, sink: list[str]) -> str:
    def repl(match: re.Match[str]) -> str:
        _remember(sink, match.group(0))
        return ADDRESS_TAG

    return POSTAL_RE.sub(repl, part)


def _collapse_tags(parts: list[str]) -> list[str]:
    """Gabungkan [ALAMAT] berurutan agar jumlah bagian alamat tidak terbaca."""
    out: list[str] = []
    for part in parts:
        if out and part.strip() == ADDRESS_TAG and out[-1].strip() == ADDRESS_TAG:
            continue
        out.append(part)
    return out


# ---------------------------------------------------------------- nama


def detect_names(text: str) -> list[str]:
    """Ambil nama dari baris teratas CV, atau dari baris berlabel Nama/Name."""
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    names: list[str] = []
    for line in lines:
        if NAME_LABEL_RE.match(line):
            _remember(names, _name_candidate(NAME_LABEL_RE.sub("", line)) or "")
    for line in lines[:HEADER_LINES]:
        candidate = _name_candidate(line)
        if candidate:
            _remember(names, candidate)
            break
    return names


def _name_candidate(line: str) -> str | None:
    """Kembalikan baris sebagai nama hanya bila lolos validasi: 1-4 kata, tiap kata
    berhuruf awal kapital (atau seluruhnya kapital; partikel seperti "bin" boleh kecil),
    tanpa angka, bukan judul bagian, dan tanpa kata umum. Selain itu None: tidak menebak."""
    head = line.split(",")[0].strip()  # buang gelar setelah koma: "Yoga, S.T."
    tokens = head.split()
    if not 1 <= len(tokens) <= NAME_MAX_WORDS or heading_kind(head) is not None:
        return None
    if not all(NAME_TOKEN_RE.fullmatch(t) for t in tokens):  # juga menolak angka
        return None
    if all(len(t.strip(".")) == 1 for t in tokens):  # judul renggang "P R O F I L E"
        return None
    words = [t.lower().strip(".") for t in tokens]
    if any(w in NOT_NAME_WORDS or w in STOPWORDS for w in words):
        return None
    if not all(t[0].isupper() or t.lower() in NAME_PARTICLES for t in tokens):
        return None
    return head


def name_patterns(name: str) -> list[re.Pattern[str]]:
    """Pola pencarian nama: nama lengkap lalu tiap kata nama (>= 3 huruf).

    Huruf besar/kecil diabaikan, dan boleh ada satu spasi di antara huruf
    (spasi rusak dari PDF, misalnya "R udi").
    """
    tokens = [t.strip(".") for t in name.split()]
    words = [
        t for t in tokens
        if len(t) >= 3 and t.lower() not in NAME_PARTICLES and t.lower() not in STOPWORDS
    ]  # fmt: skip
    variants = [name, *words] if len(tokens) > 1 else [name]
    return [_spaced_pattern(v) for v in variants]


def _spaced_pattern(value: str) -> re.Pattern[str]:
    letters = [re.escape(ch) for ch in value if not ch.isspace()]
    return re.compile(r"(?<!\w)" + r"[ ]?".join(letters) + r"(?!\w)", re.IGNORECASE)


def mask_names(text: str, names: list[str], sink: list[str]) -> str:
    """Ganti setiap kemunculan nama (dan kata-kata penyusunnya) dengan [NAMA]."""
    for name in names:
        _remember(sink, name)
        for pattern in name_patterns(name):
            text = pattern.sub(NAME_TAG, text)
    return text


# ---------------------------------------------------------------- kebocoran


def find_leaks(masked_text: str, found: PiiFound) -> list[str]:
    """Data asli yang masih muncul di teks tersamar. Kosong berarti aman."""
    leaks: list[str] = []
    lowered = masked_text.lower()
    for name in found.names:
        if any(p.search(masked_text) for p in name_patterns(name)):
            leaks.append(f"nama: {name}")
        if len(name.split()) > 1 and "".join(name.split()).lower() in lowered:
            leaks.append(f"nama (tanpa spasi): {name}")
    for value in found.emails + found.birth_dates + found.links + found.addresses:
        if value.lower() in lowered:
            leaks.append(f"nilai: {value}")
    digits_only = re.sub(r"\D", "", masked_text)
    for phone in found.phones:
        tail = re.sub(r"\D", "", phone)[-8:]
        if tail in digits_only:
            leaks.append(f"telepon: {phone}")
    return leaks


def _main() -> None:
    """CLI: python -m screening.pii CV.pdf ... --out folder"""
    from screening.pdf_reader import read_pdf

    parser = argparse.ArgumentParser(description="Samarkan data pribadi CV.")
    parser.add_argument("pdfs", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    for pdf in args.pdfs:
        result = mask_pii(read_pdf(pdf).text)
        (args.out / f"{pdf.stem}.txt").write_text(result.masked_text, encoding="utf-8")
        found = json.dumps(asdict(result.found), ensure_ascii=False, indent=2)
        (args.out / f"{pdf.stem}.found.json").write_text(found, encoding="utf-8")
        leaks = find_leaks(result.masked_text, result.found)
        print(f"== {pdf.name}\n{found}\nkebocoran: {leaks or 'tidak ada'}")


if __name__ == "__main__":
    _main()
