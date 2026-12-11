"""Ekstraksi data terstruktur dari teks CV yang sudah disamarkan, memakai LLM.

Alur: periksa kebocoran data pribadi -> panggil LLM (JSON) -> validasi Pydantic
-> bila gagal, ulangi dengan pesan error (maks. 2 kali) -> cek kutipan di teks.
Hasil disimpan sebagai cache JSON; CV yang sama tidak memanggil LLM lagi
kecuali dipaksa.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Protocol

from pydantic import ValidationError

from screening.pii import EMAIL_RE, PHONE_RE, MaskResult, find_leaks
from screening.schema import CvExtraction

log = logging.getLogger(__name__)

PROMPT_VERSION = "extract-v3"
MAX_VALIDATION_RETRIES = 2
MAX_RATE_LIMIT_RETRIES = 3
MAX_RATE_LIMIT_WAIT = 90.0  # detik; jeda lebih lama dianggap kuota harian habis
TEMPERATURE = 0.0
REQUEST_TIMEOUT = 90.0  # detik per permintaan HTTP ke Groq
MAX_COMPLETION_TOKENS = 4096  # gpt-oss memakai token penalaran; 2048 (bawaan) terpotong
DEFAULT_CACHE_DIR = Path("data/samples/_extracted_json")

SYSTEM_PROMPT = """Kamu mengekstrak fakta dari teks CV menjadi JSON. Jangan menilai kandidat.

Aturan:
1. Hanya fakta yang tertulis di CV. Jangan menebak. Kolom yang tidak ada di CV diisi null;
   daftar yang tidak ada diisi [].
2. Teks sudah disamarkan: [NAMA], [EMAIL], [TELEPON], [ALAMAT], [TANGGAL_LAHIR], [LINK].
   Biarkan apa adanya; jangan mencoba menebak isinya.
3. Tanggal kerja: "YYYY-MM", misalnya "Sep 2023" -> "2023-09", "Okt 2021" -> "2021-10",
   "November 2021" -> "2021-11". Bila CV hanya menulis tahun, tulis "YYYY" saja (jangan
   mengarang bulan). Bulan bahasa Indonesia: Jan, Feb, Mar, Apr, Mei, Jun, Jul,
   Agu/Agt/Agustus, Sep, Okt/Oktober, Nov, Des/Desember. "Present", "Saat ini", "Sekarang",
   "Now", "Current" untuk tanggal selesai ditulis "present". Jangan menghitung durasi;
   abaikan teks seperti "(1 tahun 2 bulan)".
4. experiences: hanya pekerjaan (karyawan, freelance/independen, magang). Kegiatan organisasi,
   kepanitiaan, relawan, dan proyek kuliah tidak dimasukkan.
   - jenis: "magang" bila Intern/Magang/PKL; "freelance" bila Freelance/Freelancer/
     Independent/Lepas; "penuh_waktu" hanya bila kata Full Time/Penuh Waktu/Karyawan
     Tetap/Kontrak tertulis untuk pekerjaan itu. Jabatan atau nama PT saja BUKAN bukti
     penuh waktu: tulis "tidak_diketahui".
   - perusahaan: nama pemberi kerja. Bila freelance tanpa nama klien/perusahaan, null.
   - deskripsi: gabungan poin-poin tugas dan daftar proyek pekerjaan itu, disalin dari CV.
5. education: jenjang SMA (SMA/High School), SMK (SMK/Vocational High School), D3 (Diploma 3),
   S1 (Sarjana/Bachelor), S2 (Magister/Master), selain itu "lainnya". status:
   "perkiraan_lulus" bila tertulis Expected/Perkiraan/Estimasi; "masih_kuliah" bila tanggal
   selesai Present/Saat ini atau tertulis sedang kuliah; "lulus" bila tertulis tahun/tanggal
   selesai yang sudah lewat dari tanggal pemrosesan tanpa tanda perkiraan; selain itu
   "tidak_diketahui". tahun_mulai/tahun_selesai berupa angka tahun atau null.
6. tools: nama software persis seperti tertulis (termasuk salah ketik, misalnya "Skechup").
   Pisahkan bila beberapa software ditulis dalam satu frasa ("Lumion & Enscape" -> dua item);
   jangan menulis software yang sama dua kali. skills_lain: keahlian non-software.
   bahasa: bahasa yang dikuasai. sertifikasi: sertifikat, uji kompetensi, dan kursus
   bersertifikat.
7. klaim_lama_pengalaman: hanya bila CV secara eksplisit menulis lama pengalaman, misalnya
   "10 years of experience" atau "5 tahun pengalaman". Isi angka tahunnya. Bila tidak ada, null.
8. kutipan: salin karakter demi karakter satu potongan dari SATU baris teks CV (maks. 15
   kata), tanpa meringkas, mengubah ejaan, atau huruf besar/kecil. Untuk pekerjaan dan
   pendidikan, ambil baris yang memuat jabatan/perusahaan/institusi atau tanggalnya.
9. Keluarkan hanya satu objek JSON dengan bentuk berikut, tanpa teks lain dan tanpa kunci lain:

{
  "education": [{"jenjang": "SMA|SMK|D3|S1|S2|lainnya|null", "jurusan": "str|null",
    "institusi": "str|null", "tahun_mulai": "int|null", "tahun_selesai": "int|null",
    "status": "lulus|masih_kuliah|perkiraan_lulus|tidak_diketahui", "kutipan": "str"}],
  "experiences": [{"jabatan": "str|null", "perusahaan": "str|null",
    "jenis": "penuh_waktu|freelance|magang|tidak_diketahui", "mulai": "YYYY-MM|YYYY|null",
    "selesai": "YYYY-MM|YYYY|present|null", "deskripsi": "str|null", "kutipan": "str"}],
  "tools": ["str"], "skills_lain": ["str"], "bahasa": ["str"], "sertifikasi": ["str"],
  "klaim_lama_pengalaman": {"tahun": "number", "kutipan": "str"} atau null
}
"""


class PiiLeakError(RuntimeError):
    """Teks masih mengandung data pribadi; tidak boleh dikirim ke LLM."""


class ExtractionError(RuntimeError):
    """LLM tidak menghasilkan JSON valid setelah semua percobaan."""


class QuotaExceededError(RuntimeError):
    """Batas kuota Groq tercapai dan jedanya terlalu lama untuk ditunggu."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class RequestTooLargeError(QuotaExceededError):
    """Satu permintaan melebihi batas token per menit (413): mengulang tidak membantu."""


class DeadlineExceededError(RuntimeError):
    """Batas waktu proses habis (mis. satu permintaan /ingest)."""


@dataclass(frozen=True)
class LlmResponse:
    """Jawaban mentah LLM beserta pemakaian token."""

    content: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    truncated: bool = False  # finish_reason == "length"
    waited_seconds: float = 0.0  # jeda 429 atau pengatur laju; tidak dihitung waktu panggilan


class LlmClient(Protocol):
    """Antarmuka minimal klien LLM (Groq sungguhan atau palsu untuk test)."""

    def complete(self, messages: list[dict[str, str]]) -> LlmResponse: ...


@dataclass
class CallLog:
    """Catatan satu panggilan LLM."""

    attempt: int
    model: str
    prompt_tokens: int
    completion_tokens: int
    seconds: float
    rate_limit_wait: float = 0.0
    error: str | None = None


@dataclass
class ExtractionResult:
    """Hasil ekstraksi satu CV beserta jejaknya."""

    data: CvExtraction
    model: str
    prompt_version: str
    text_sha256: str
    processed_on: str
    calls: list[CallLog] = field(default_factory=list)
    quote_failures: list[str] = field(default_factory=list)
    from_cache: bool = False

    @property
    def total_tokens(self) -> int:
        """Total token semua panggilan."""
        return sum(c.prompt_tokens + c.completion_tokens for c in self.calls)

    @property
    def total_seconds(self) -> float:
        """Total waktu semua panggilan."""
        return sum(c.seconds for c in self.calls)


# ---------------------------------------------------------------- penjaga PII


def ensure_masked(masked: MaskResult) -> None:
    """Tolak teks yang masih mengandung data pribadi. Pesan tidak memuat nilainya."""
    problems = [leak.split(":")[0] for leak in find_leaks(masked.masked_text, masked.found)]
    if EMAIL_RE.search(masked.masked_text):
        problems.append("email")
    if PHONE_RE.search(masked.masked_text):
        problems.append("telepon")
    if problems:
        kinds = ", ".join(sorted(set(problems)))
        raise PiiLeakError(f"Teks masih mengandung data pribadi ({kinds}); LLM tidak dipanggil.")


# ---------------------------------------------------------------- ekstraksi


def extract_cv(
    masked: MaskResult, client: LlmClient, processed_on: date | None = None
) -> ExtractionResult:
    """Ekstrak data terstruktur dari hasil `pii.mask_pii`. Wajib sudah disamarkan."""
    ensure_masked(masked)
    today = (processed_on or date.today()).isoformat()
    base = build_messages(masked.masked_text, today)
    data, model, calls = call_validated(client, base, parse_response)
    return ExtractionResult(
        data, model, PROMPT_VERSION, text_hash(masked.masked_text), today,
        calls, check_quotes(data, masked.masked_text),
    )  # fmt: skip


def call_validated[T](
    client: LlmClient, base: list[dict[str, str]], parse: Callable[[str], T]
) -> tuple[T, str, list[CallLog]]:
    """Panggil LLM dan validasi jawabannya; ulangi maks. 2 kali dengan pesan error.

    `parse` harus melempar ValueError berisi pesan yang bisa dibaca LLM.
    Mengembalikan (hasil, model, catatan panggilan).
    """
    messages = base
    calls: list[CallLog] = []
    last_error = ""
    for attempt in range(1, MAX_VALIDATION_RETRIES + 2):
        started = time.perf_counter()
        response = client.complete(messages)
        elapsed = time.perf_counter() - started - response.waited_seconds
        call = CallLog(
            attempt, response.model, response.prompt_tokens, response.completion_tokens,
            round(elapsed, 2), round(response.waited_seconds, 2),
        )  # fmt: skip
        calls.append(call)
        try:
            if response.truncated:
                raise ValueError("- (root): jawaban terpotong (batas token); kirim JSON ringkas")
            result = parse(response.content)
        except ValueError as exc:
            last_error = call.error = str(exc)
            log.warning("percobaan %d tidak valid: %s", attempt, last_error[:200])
            messages = [*base, _retry_message(last_error)]
            continue
        log.info("LLM OK: %s, %d token, %.1f s", call.model, _tokens(call), call.seconds)
        return result, response.model, calls
    raise ExtractionError(f"JSON tidak valid setelah {len(calls)} percobaan: {last_error[:500]}")


def build_messages(masked_text: str, today: str) -> list[dict[str, str]]:
    """Susun pesan sistem dan pengguna untuk LLM."""
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"Tanggal pemrosesan: {today}\n\nTeks CV:\n{masked_text}"},
    ]


def parse_response(content: str) -> CvExtraction:
    """Validasi jawaban LLM dengan Pydantic. ValueError berisi pesan untuk diulang."""
    try:
        return CvExtraction.model_validate_json(_strip_fence(content))
    except ValidationError as exc:
        raise ValueError(_short_errors(exc)) from exc


def _strip_fence(content: str) -> str:
    """Buang pagar ```json bila LLM menambahkannya."""
    match = re.fullmatch(r"\s*```(?:json)?\s*(.*?)\s*```\s*", content, re.DOTALL)
    return match.group(1) if match else content


def _short_errors(exc: ValidationError) -> str:
    lines = []
    for err in exc.errors()[:15]:
        loc = ".".join(str(p) for p in err["loc"]) or "(root)"
        lines.append(f"- {loc}: {err['msg']}")
    return "\n".join(lines)


def _retry_message(error: str) -> dict[str, str]:
    """Pesan ulang tanpa menyertakan jawaban lama, agar ukuran permintaan tetap kecil
    (batas TPM Groq free tier juga berlaku per permintaan)."""
    return {
        "role": "user",
        "content": "Jawaban JSON sebelumnya tidak lolos validasi:\n"
        f"{error}\nKirim ulang seluruh objek JSON yang sudah diperbaiki.",
    }


def _tokens(call: CallLog) -> int:
    return call.prompt_tokens + call.completion_tokens


# ---------------------------------------------------------------- kutipan


def normalize(text: str) -> str:
    """Normalisasi untuk pencocokan kutipan: huruf kecil, spasi dirapatkan, bullet dibuang."""
    text = re.sub(r"[•●▪•�]", " ", text.lower())
    text = text.replace("’", "'").replace("‘", "'")
    return re.sub(r"\s+", " ", text).strip()


_EDGE_ELLIPSIS_START = re.compile(r"^(?:\.{3}|…)\s*")
_EDGE_ELLIPSIS_END = re.compile(r"\s*(?:\.{3}|…)$")
_TRAILING_PUNCT = re.compile(r"[.,;:!?]+$")


def normalize_quote(quote: str) -> str:
    """Normalisasi kutipan: seperti `normalize`, ditambah membuang elipsis (... / …) di
    awal atau akhir dan tanda baca di akhir. Bagian tengah kutipan tidak dilonggarkan."""
    text = _EDGE_ELLIPSIS_START.sub("", quote.strip())
    text = _EDGE_ELLIPSIS_END.sub("", text)
    text = _TRAILING_PUNCT.sub("", text.rstrip())
    return normalize(text)


def quote_in_text(quote: str | None, normalized_text: str) -> bool:
    """Apakah kutipan ada di teks CV yang sudah dinormalisasi dengan `normalize`?"""
    needle = normalize_quote(quote or "")
    return bool(needle) and needle in normalized_text


def check_quotes(data: CvExtraction, masked_text: str) -> list[str]:
    """Kutipan yang tidak ditemukan di teks CV (setelah normalisasi)."""
    haystack = normalize(masked_text)
    quotes = [e.kutipan for e in data.education] + [e.kutipan for e in data.experiences]
    if data.klaim_lama_pengalaman:
        quotes.append(data.klaim_lama_pengalaman.kutipan)
    return [q for q in quotes if not quote_in_text(q, haystack)]


def text_hash(text: str) -> str:
    """Sidik teks tersamar untuk kunci cache."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- cache


def extract_with_cache(
    masked: MaskResult,
    cache_path: Path,
    client_factory: Callable[[], LlmClient],
    force: bool = False,
) -> ExtractionResult:
    """Pakai cache bila teks, model, dan versi prompt sama; selain itu panggil LLM."""
    ensure_masked(masked)
    if not force:
        cached = load_cached(cache_path, masked.masked_text)
        if cached is not None:
            return cached
    result = extract_cv(masked, client_factory())
    save_result(result, cache_path)
    return result


def load_cached(path: Path, masked_text: str) -> ExtractionResult | None:
    """Muat hasil cache bila masih cocok dengan teks dan versi prompt."""
    if not path.exists():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    if raw.get("text_sha256") != text_hash(masked_text):
        return None
    if raw.get("prompt_version") != PROMPT_VERSION:
        return None
    data = CvExtraction.model_validate(_drop_computed(raw["data"]))
    # kutipan dicek ulang setiap kali dimuat, supaya perubahan aturan cek ikut berlaku
    return ExtractionResult(
        data=data, model=raw["model"], prompt_version=raw["prompt_version"],
        text_sha256=raw["text_sha256"], processed_on=raw["processed_on"],
        calls=[CallLog(**c) for c in raw["calls"]],
        quote_failures=check_quotes(data, masked_text), from_cache=True,
    )  # fmt: skip


def _drop_computed(data: dict) -> dict:
    """Buang kolom turunan (presisi_*) sebelum validasi ulang."""
    for exp in data.get("experiences", []):
        exp.pop("presisi_mulai", None)
        exp.pop("presisi_selesai", None)
    return data


def save_result(result: ExtractionResult, path: Path) -> None:
    """Simpan hasil sebagai JSON (data CV + jejak panggilan)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "model": result.model,
        "prompt_version": result.prompt_version,
        "text_sha256": result.text_sha256,
        "processed_on": result.processed_on,
        "calls": [asdict(c) for c in result.calls],
        "total_tokens": result.total_tokens,
        "total_seconds": round(result.total_seconds, 2),
        "quote_failures": result.quote_failures,
        "data": result.data.model_dump(mode="json"),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- Groq


class GroqClient:
    """Klien Groq lewat API kompatibel OpenAI, dengan penanganan batas kuota (429)."""

    def __init__(
        self, api_key: str, model: str, sleep: Callable[[float], None] = time.sleep,
        deadline: float | None = None, rate_limit_retries: int = MAX_RATE_LIMIT_RETRIES,
    ):  # fmt: skip
        """`deadline`: batas waktu (time.monotonic()); jeda 429 tidak boleh melewatinya.
        `rate_limit_retries`: berapa kali 429 ditunggu di sini. Worker antrean memakai 0:
        429 langsung dilempar dan CV dikembalikan ke antrean sesuai Retry-After."""
        from openai import OpenAI

        from screening.config import GROQ_BASE_URL

        timeout = REQUEST_TIMEOUT if deadline is None else max(5.0, deadline - time.monotonic())
        self._client = OpenAI(
            api_key=api_key, base_url=GROQ_BASE_URL, max_retries=0,
            timeout=min(REQUEST_TIMEOUT, timeout),
        )  # fmt: skip
        self._model = model
        self._sleep = sleep
        self._deadline = deadline
        self._retries = rate_limit_retries

    def complete(self, messages: list[dict[str, str]]) -> LlmResponse:
        """Kirim pesan; tunggu dan ulangi bila kena 429, maksimal beberapa kali."""
        from openai import APIStatusError, BadRequestError, RateLimitError

        waited = 0.0
        for attempt in range(self._retries + 1):
            self._check_deadline(0.0)
            try:
                return self._create(messages, waited)
            except BadRequestError as exc:
                failed = failed_generation(exc)
                if failed is None:
                    raise
                # JSON mode Groq menolak JSON rusak di server; teruskan sebagai jawaban
                # tidak valid supaya ditangani oleh perulangan validasi.
                return LlmResponse(failed, self._model, 0, 0, waited_seconds=waited)
            except RateLimitError as exc:
                waited += self._wait_or_raise(exc, attempt)
            except APIStatusError as exc:
                if exc.status_code != 413:
                    raise
                raise RequestTooLargeError(
                    "Permintaan melebihi batas token per menit Groq (413): teks CV plus jawaban "
                    "terlalu besar untuk satu permintaan di free tier."
                ) from exc
        raise AssertionError("tidak terjangkau")

    def _wait_or_raise(self, exc: Exception, attempt: int) -> float:
        """Tunggu sesuai retry-after; bila terlalu lama atau sudah berulang, hentikan."""
        wait = retry_after_seconds(exc)
        if wait > MAX_RATE_LIMIT_WAIT or attempt >= self._retries:
            raise QuotaExceededError(
                f"Kuota Groq tercapai (429). Coba lagi setelah ~{wait:.0f} detik; "
                "bila berulang, kemungkinan batas token harian free tier habis.",
                retry_after=wait,
            ) from exc
        self._check_deadline(wait)
        log.warning("Groq 429: menunggu %.0f detik (percobaan %d)", wait, attempt + 1)
        self._sleep(wait)
        return wait

    def _check_deadline(self, upcoming_wait: float) -> None:
        if self._deadline is None:
            return
        if time.monotonic() + upcoming_wait >= self._deadline:
            raise DeadlineExceededError(
                f"Batas waktu proses habis (jeda 429 berikutnya {upcoming_wait:.0f} detik)."
            )

    def _create(self, messages: list[dict[str, str]], waited: float) -> LlmResponse:
        response = self._client.chat.completions.create(
            model=self._model,
            messages=messages,  # type: ignore[arg-type]
            temperature=TEMPERATURE,
            max_completion_tokens=MAX_COMPLETION_TOKENS,
            response_format={"type": "json_object"},
        )
        usage = response.usage
        choice = response.choices[0]
        return LlmResponse(
            content=choice.message.content or "",
            model=response.model,
            prompt_tokens=usage.prompt_tokens if usage else 0,
            completion_tokens=usage.completion_tokens if usage else 0,
            truncated=choice.finish_reason == "length",
            waited_seconds=waited,
        )


def failed_generation(exc: Exception) -> str | None:
    """Teks yang ditolak JSON mode Groq (kode json_validate_failed), bila ada."""
    body = getattr(exc, "body", None)
    if not isinstance(body, dict):
        return None
    error = body.get("error", body)
    if not isinstance(error, dict) or error.get("code") != "json_validate_failed":
        return None
    return str(error.get("failed_generation") or "")


def retry_after_seconds(exc: Exception, default: float = 20.0) -> float:
    """Baca jeda dari header retry-after Groq; pakai default bila tidak ada."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None) or {}
    value = headers.get("retry-after")
    try:
        return max(float(value), 1.0) if value is not None else default
    except ValueError:
        return default


def _main() -> None:
    """CLI: python -m screening.extract CV.pdf ... [--force]"""
    from screening.config import load_settings
    from screening.pdf_reader import read_pdf
    from screening.pii import mask_pii

    parser = argparse.ArgumentParser(description="Ekstraksi CV dengan LLM (dengan cache).")
    parser.add_argument("pdfs", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--force", action="store_true", help="abaikan cache, panggil ulang LLM")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = load_settings()

    def factory() -> LlmClient:
        return GroqClient(settings.groq_api_key, settings.llm_model)

    for pdf in args.pdfs:
        masked = mask_pii(read_pdf(pdf).text)
        result = extract_with_cache(masked, args.out / f"{pdf.stem}.json", factory, args.force)
        source = "cache" if result.from_cache else "LLM"
        waited = sum(c.rate_limit_wait for c in result.calls)
        print(
            f"{pdf.name}: {source}, model={result.model}, panggilan={len(result.calls)}, "
            f"token={result.total_tokens}, waktu={result.total_seconds:.1f}s "
            f"(+{waited:.0f}s jeda 429), "
            f"kutipan_gagal={len(result.quote_failures)}"
        )


if __name__ == "__main__":
    _main()
