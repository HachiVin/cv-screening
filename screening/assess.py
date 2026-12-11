"""Penilaian CV terhadap lowongan dengan LLM: label relevansi tiap pekerjaan dan
nilai rubrik 5 kompetensi (PRD 5.2 dan 6.2).

Masukan adalah hasil ekstraksi tahap 3 (tanpa data pribadi). Pendidikan tidak
dikirim karena tidak dibutuhkan untuk penilaian ini (nama kampus tidak dinilai,
PRD 7). LLM hanya memberi label dan nilai; gerbang, skor, dan kategori dihitung
oleh kode di scoring.py.

Setiap kutipan dicek ada di teks CV tersamar. Kutipan kompetensi yang tidak
ditemukan membuat nilai kompetensi itu menjadi 0 dan dicatat (PRD 5.2).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from pydantic import ValidationError

from screening.extract import (
    CallLog,
    LlmClient,
    PiiLeakError,
    call_validated,
    ensure_masked,
    normalize,
    quote_in_text,
)
from screening.pii import EMAIL_RE, PHONE_RE, MaskResult, find_leaks
from screening.quote_retry import (
    COMPETENCY,
    QuoteRetry,
    apply_retries,
    from_cache,
    retry_status,
    run_retries,
    to_cache,
)
from screening.schema import (
    DISPLAY_ONLY_FIELDS,
    SCORING_ONLY_FIELDS,
    Assessment,
    CompetencyRating,
    Criteria,
    CvExtraction,
    JobRelevance,
)

# v4: kutipan wajib disalin persis dalam bahasa asli CV (versi prompt sebelumnya: assess-v1).
PROMPT_VERSION = "assess-v4"
DEFAULT_CACHE_DIR = Path("data/samples/_assessed_json")
TITLE_ONLY_FLAG = "relevansi dari jabatan saja"

SYSTEM_PROMPT = """Kamu menilai riwayat kerja kandidat untuk lowongan {lowongan}. Kamu hanya
memberi label dan nilai berdasarkan data yang diberikan; skor akhir dihitung terpisah.

Tanggung jawab lowongan:
{tanggung_jawab}

A. Label relevansi untuk SETIAP pekerjaan (pakai "index" yang sama):
- "relevan": {relevan}
- "sebagian": {sebagian}
- "tidak": {tidak}
Nilai dari jabatan, perusahaan, dan deskripsi. Bila deskripsi kosong, nilai dari jabatan dan
perusahaan saja dan sebutkan itu di alasan. Jangan menilai dari lama bekerja.

B. Nilai rubrik untuk SETIAP kompetensi berikut (pakai "id" persis):
{kompetensi}
Rubrik: 0 = {r0}; 1 = {r1}; 2 = {r2}.
Nilai 2 hanya bila ada contoh konkret di deskripsi pekerjaan. Nilai 1 bila hanya disebut
(misalnya di skills atau tools) tanpa contoh kerja.

Aturan:
1. Hanya berdasarkan data. Jangan menebak. Jangan menilai nama, kampus, usia, atau hal pribadi.
2. kutipan: salin PERSIS, karakter demi karakter, potongan pendek (maks. 15 kata) dari kolom
   jabatan, deskripsi, tools, skills_lain, atau sertifikasi yang menjadi bukti, dalam BAHASA
   ASLINYA seperti tertulis di CV. Jangan menerjemahkan (teks berbahasa Inggris tetap bahasa
   Inggris), jangan meringkas, jangan menghilangkan atau menambah kata, jangan mengubah ejaan.
   Kutipan diperiksa ulang oleh kode; kutipan yang tidak persis ada di CV ditolak.
   Untuk nilai 0 boleh null. Hanya alasan yang ditulis dalam bahasa Indonesia.
3. alasan: satu kalimat singkat.
4. Keluarkan hanya satu objek JSON dengan bentuk berikut, tanpa teks lain dan tanpa kunci lain:
{{
  "pekerjaan": [{{"index": 0, "label": "relevan|sebagian|tidak", "alasan": "str",
    "kutipan": "str"}}],
  "kompetensi": [{{"id": "str", "nilai": 0, "alasan": "str", "kutipan": "str|null"}}]
}}
"""


@dataclass
class CompetencyResult:
    """Nilai kompetensi setelah kutipan dicek oleh kode."""

    id: str
    nilai: int  # nilai akhir (0 bila kutipan tidak ditemukan)
    nilai_llm: int
    alasan: str
    kutipan: str | None
    dibatalkan: bool = False
    kutipan_ulang: str | None = None  # "berhasil" / "gagal" bila kutipan diulang (v2.2)


@dataclass
class AssessmentResult:
    """Hasil penilaian satu CV beserta jejaknya."""

    labels: list[JobRelevance]
    competencies: list[CompetencyResult]
    flags: list[str]
    model: str
    prompt_version: str
    input_sha256: str
    calls: list[CallLog] = field(default_factory=list)
    from_cache: bool = False
    answer: Assessment | None = None  # jawaban mentah LLM (sebelum cek kutipan)
    retries: list[QuoteRetry] = field(default_factory=list)  # percobaan ulang kutipan

    @property
    def total_tokens(self) -> int:
        """Total token panggilan penilaian (tanpa percobaan ulang kutipan)."""
        return sum(c.prompt_tokens + c.completion_tokens for c in self.calls)

    @property
    def retry_tokens(self) -> int:
        """Token percobaan ulang kutipan yang benar-benar memanggil LLM (bukan cache)."""
        return sum(r.tokens for r in self.retries if not r.from_cache)


# ---------------------------------------------------------------- pesan


def build_payload(extraction: CvExtraction) -> dict:
    """Data yang dikirim ke LLM: pekerjaan dan keahlian saja, tanpa pendidikan."""
    jobs = [
        {
            "index": i,
            "jabatan": e.jabatan,
            "perusahaan": e.perusahaan,
            "jenis": e.jenis,
            "mulai": e.mulai,
            "selesai": e.selesai,
            "deskripsi": e.deskripsi,
        }
        for i, e in enumerate(extraction.experiences)
    ]
    return {
        "pekerjaan": jobs,
        "tools": extraction.tools,
        "skills_lain": extraction.skills_lain,
        "sertifikasi": extraction.sertifikasi,
    }


def build_messages(payload: dict, criteria: Criteria) -> list[dict[str, str]]:
    """Susun pesan sistem (kriteria) dan pengguna (data kandidat)."""
    system = SYSTEM_PROMPT.format(
        lowongan=criteria.lowongan,
        tanggung_jawab="\n".join(f"- {t}" for t in criteria.tanggung_jawab),
        relevan=criteria.relevansi["relevan"],
        sebagian=criteria.relevansi["sebagian"],
        tidak=criteria.relevansi["tidak"],
        kompetensi="\n".join(f'- "{k.id}": {k.nama}' for k in criteria.kompetensi),
        r0=criteria.rubrik["0"],
        r1=criteria.rubrik["1"],
        r2=criteria.rubrik["2"],
    )
    user = "Data kandidat:\n" + json.dumps(payload, ensure_ascii=False, indent=1)
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def ensure_payload_clean(payload: dict, masked: MaskResult) -> None:
    """Pastikan data yang dikirim tidak mengandung data pribadi yang ditemukan tahap 2."""
    text = json.dumps(payload, ensure_ascii=False)
    problems = [leak.split(":")[0] for leak in find_leaks(text, masked.found)]
    if EMAIL_RE.search(text) or PHONE_RE.search(text):
        problems.append("email/telepon")
    if problems:
        kinds = ", ".join(sorted(set(problems)))
        raise PiiLeakError(
            f"Data penilaian mengandung data pribadi ({kinds}); LLM tidak dipanggil."
        )


# ---------------------------------------------------------------- validasi


def make_parser(job_count: int, criteria: Criteria) -> Callable[[str], Assessment]:
    """Parser jawaban LLM: Pydantic + kelengkapan index pekerjaan dan id kompetensi."""
    expected_ids = {k.id for k in criteria.kompetensi}

    def parse(content: str) -> Assessment:
        try:
            result = Assessment.model_validate_json(content)
        except ValidationError as exc:
            errors = [f"- {'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:15]]
            raise ValueError("\n".join(errors)) from exc
        problems = _completeness_errors(result, job_count, expected_ids)
        if problems:
            raise ValueError("\n".join(problems))
        return result

    return parse


def _completeness_errors(result: Assessment, job_count: int, expected_ids: set[str]) -> list[str]:
    problems: list[str] = []
    indexes = [p.index for p in result.pekerjaan]
    if sorted(indexes) != list(range(job_count)):
        problems.append(f"- pekerjaan: harus tepat satu entri untuk index 0..{job_count - 1}")
    ids = [k.id for k in result.kompetensi]
    if sorted(ids) != sorted(expected_ids):
        problems.append(f"- kompetensi: harus tepat satu entri untuk id {sorted(expected_ids)}")
    return problems


# ---------------------------------------------------------------- penilaian


def assess_cv(
    masked: MaskResult, extraction: CvExtraction, criteria: Criteria, client: LlmClient
) -> AssessmentResult:
    """Nilai satu CV. `masked` dipakai untuk penjaga PII dan cek kutipan."""
    ensure_masked(masked)
    payload = build_payload(extraction)
    ensure_payload_clean(payload, masked)
    messages = build_messages(payload, criteria)
    parse = make_parser(len(extraction.experiences), criteria)
    answer, model, calls = call_validated(client, messages, parse)
    digest = input_hash(payload, criteria, masked.masked_text)
    retries = run_retries(answer, masked.masked_text, criteria, lambda: client)
    return finalize(answer, extraction, masked.masked_text, model, digest, calls,
                    retries=retries)  # fmt: skip


def finalize(
    answer: Assessment, extraction: CvExtraction, masked_text: str, model: str, digest: str,
    calls: list[CallLog], from_cache: bool = False, retries: list[QuoteRetry] | None = None,
) -> AssessmentResult:  # fmt: skip
    """Langkah kode setelah jawaban LLM: kutipan pengganti dari percobaan ulang, cek
    kutipan, dan tanda. Selalu dijalankan ulang, juga untuk jawaban dari cache."""
    retries = retries or []
    patched = apply_retries(answer, retries)
    competencies, flags = verify_quotes(patched, masked_text)
    for comp in competencies:
        comp.kutipan_ulang = retry_status(retries, COMPETENCY, comp.id)
    flags = title_only_flags(extraction) + flags
    labels = sorted(patched.pekerjaan, key=lambda p: p.index)
    return AssessmentResult(
        labels, competencies, flags, model, PROMPT_VERSION, digest, calls, from_cache, answer,
        retries,
    )  # fmt: skip


def verify_quotes(answer: Assessment, masked_text: str) -> tuple[list[CompetencyResult], list[str]]:
    """Cek kutipan di teks CV. Kompetensi dengan kutipan tak ditemukan -> nilai 0."""
    haystack = normalize(masked_text)
    flags: list[str] = []
    results: list[CompetencyResult] = []
    for rating in answer.kompetensi:
        found = rating.nilai == 0 or quote_in_text(rating.kutipan, haystack)
        if not found:
            flags.append(f"kutipan kompetensi '{rating.id}' tidak ditemukan di CV, nilai menjadi 0")
        results.append(
            CompetencyResult(
                rating.id,
                rating.nilai if found else 0,
                rating.nilai,
                rating.alasan,
                rating.kutipan,
                dibatalkan=not found,
            )  # fmt: skip
        )
    for job in answer.pekerjaan:
        if not quote_in_text(job.kutipan, haystack):
            flags.append(f"kutipan label pekerjaan #{job.index} tidak ditemukan di CV")
    return results, flags


def title_only_flags(extraction: CvExtraction) -> list[str]:
    """Tanda untuk pekerjaan tanpa deskripsi: relevansinya hanya dari jabatan."""
    return [
        f"pekerjaan #{i} ({e.jabatan or '-'}): {TITLE_ONLY_FLAG}"
        for i, e in enumerate(extraction.experiences)
        if not (e.deskripsi and e.deskripsi.strip())
    ]


def input_hash(payload: dict, criteria: Criteria, masked_text: str) -> str:
    """Sidik masukan penilaian untuk kunci cache."""
    blob = json.dumps(
        [
            payload,
            criteria.model_dump(mode="json", exclude=DISPLAY_ONLY_FIELDS | SCORING_ONLY_FIELDS),
            masked_text,
        ],
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- cache


def assess_with_cache(
    masked: MaskResult,
    extraction: CvExtraction,
    criteria: Criteria,
    cache_path: Path,
    client_factory: Callable[[], LlmClient],
    force: bool = False,
) -> AssessmentResult:
    """Pakai cache bila masukan, kriteria, dan versi prompt sama."""
    ensure_masked(masked)
    digest = input_hash(build_payload(extraction), criteria, masked.masked_text)
    if not force:
        cached = load_cached(cache_path, digest)
        if cached is not None:
            answer, model, calls, old = cached
            retries = run_retries(answer, masked.masked_text, criteria, client_factory, old)
            result = finalize(answer, extraction, masked.masked_text, model, digest, calls,
                              True, retries)  # fmt: skip
            if any(not r.from_cache and r.error is None for r in retries):
                save_result(result, cache_path)  # simpan hasil percobaan ulang yang baru
            return result
    result = assess_cv(masked, extraction, criteria, client_factory())
    save_result(result, cache_path)
    return result


def load_cached(
    path: Path, digest: str
) -> tuple[Assessment, str, list[CallLog], list[QuoteRetry]] | None:
    """Muat jawaban mentah LLM dari cache bila masih cocok:
    (jawaban, model, panggilan, percobaan ulang kutipan yang tersimpan)."""
    if not path.exists():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    if raw.get("input_sha256") != digest or raw.get("prompt_version") != PROMPT_VERSION:
        return None
    retries = from_cache(raw.get("kutipan_ulang"))
    if "answer" in raw:
        answer = Assessment.model_validate(raw["answer"])
    else:  # format cache lama: susun ulang dari nilai asli LLM
        answer = Assessment(
            pekerjaan=[JobRelevance.model_validate(x) for x in raw["labels"]],
            kompetensi=[
                CompetencyRating(
                    id=c["id"], nilai=c["nilai_llm"], alasan=c["alasan"], kutipan=c["kutipan"]
                )
                for c in raw["competencies"]
            ],
        )
    return answer, raw["model"], [CallLog(**c) for c in raw["calls"]], retries


def save_result(result: AssessmentResult, path: Path) -> None:
    """Simpan hasil penilaian sebagai JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "model": result.model,
        "prompt_version": result.prompt_version,
        "input_sha256": result.input_sha256,
        "calls": [asdict(c) for c in result.calls],
        "total_tokens": result.total_tokens,
        "labels": [x.model_dump(mode="json") for x in result.labels],
        "competencies": [asdict(c) for c in result.competencies],
        "flags": result.flags,
        "answer": result.answer.model_dump(mode="json") if result.answer else None,
        "kutipan_ulang": to_cache(result.retries),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
