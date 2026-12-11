"""Test file workflow n8n: tanpa rahasia, tanpa ID credential, dan aturan penting."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from n8n.import_workflows import link_credentials, strip_credential_ids

FILES = sorted(Path("n8n/workflows").glob("*.json"))


def load(name: str) -> dict:
    return json.loads(Path("n8n/workflows", name).read_text(encoding="utf-8"))


def nodes(workflow: dict, type_suffix: str) -> list[dict]:
    return [n for n in workflow["nodes"] if n["type"].endswith(type_suffix)]


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_no_secret_and_no_credential_id(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    workflow = json.loads(text)
    assert "X-API-Key" not in text and not re.search(r"\.env|INGEST_API_KEY", text)
    for node in workflow["nodes"]:
        for ref in (node.get("credentials") or {}).values():
            assert ref == {"name": "cv-screening-api"}, node["name"]
    assert strip_credential_ids(workflow) == workflow


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_ingest_calls_use_internal_service(path: Path) -> None:
    for node in nodes(json.loads(path.read_text(encoding="utf-8")), "httpRequest"):
        params = node["parameters"]
        assert params["url"].startswith("http://app:8000/")
        assert "localhost" not in params["url"] and "127.0.0.1" not in params["url"]
        if params["url"].endswith("/ingest"):  # hanya cek + antre (202), tidak menunggu LLM
            assert params["options"]["timeout"] == 60_000


def test_form_path_messages_and_no_score() -> None:
    workflow = load("intake_form.json")
    [trigger] = nodes(workflow, "formTrigger")
    assert trigger["parameters"]["options"]["path"] == "lamaran-cv"
    assert "path" not in trigger["parameters"]  # v2.2+: path di options
    fields = {f["fieldName"]: f for f in trigger["parameters"]["formFields"]["values"]}
    assert (
        fields["cv"]["acceptFileTypes"] == ".pdf,.docx" and fields["cv"]["multipleFiles"] is False
    )
    assert (
        fields["persetujuan"]["fieldType"] == "checkbox" and fields["persetujuan"]["requiredField"]
    )
    assert fields["lowongan"]["fieldType"] == "radio"  # tanpa placeholder bahasa Inggris
    messages = {n["name"]: n["parameters"]["completionMessage"] for n in nodes(workflow, ".form")}
    assert messages["Diterima"] == "CV sudah diterima."
    assert messages["Duplikat"] == "CV ini sudah pernah dikirim."
    text = json.dumps(workflow).lower()
    for word in ("skor", "kategori", "shortlist"):
        assert word not in " ".join(messages.values()).lower()
    assert "sumber" in text


def test_folder_runs_one_by_one_and_moves_files() -> None:
    workflow = load("intake_folder.json")
    [loop] = nodes(workflow, "splitInBatches")
    assert loop["parameters"]["batchSize"] == 1
    [read] = nodes(workflow, "readWriteFile")
    assert read["typeVersion"] == 1  # v1.1 gagal bila inbox kosong
    assert read["parameters"]["fileSelector"] == "={{ $json.pola }}"
    by_name = {n["name"]: n for n in workflow["nodes"]}
    patterns = by_name["Pola baca"]["parameters"]["jsCode"]
    assert "${ROOT}/*.{pdf,PDF,docx,DOCX}" in patterns
    assert "${ROOT}/*/*.{pdf,PDF,docx,DOCX}" in patterns
    moves = [n for n in nodes(workflow, "httpRequest")
             if n["parameters"]["url"].endswith("/inbox/pindah")]  # fmt: skip
    targets = []
    for node in moves:
        params = {p["name"]: p["value"] for p in node["parameters"]["bodyParameters"]["parameters"]}
        assert set(params) == {"lowongan_id", "nama_file", "tujuan"}
        targets.append(params["tujuan"])
    assert sorted(targets) == ["diproses", "gagal"]
    used = {n["type"] for n in workflow["nodes"]}
    assert not used & {"n8n-nodes-base.executeCommand", "n8n-nodes-base.localFileTrigger"}


def test_link_credentials_by_type_and_name() -> None:
    workflow = load("intake_folder.json")
    creds = [{"id": "abc", "name": "cv-screening-api", "type": "httpHeaderAuth"},
             {"id": "zzz", "name": "lain", "type": "httpHeaderAuth"}]  # fmt: skip
    linked, missing = link_credentials(workflow, creds)
    refs = [r for n in linked["nodes"] for r in (n.get("credentials") or {}).values()]
    assert refs and all(r == {"name": "cv-screening-api", "id": "abc"} for r in refs)
    assert missing == []
    assert all(
        "id" not in r for n in workflow["nodes"] for r in (n.get("credentials") or {}).values()
    )
    _, missing = link_credentials(workflow, [])
    assert len(missing) == len(refs)


def test_folder_sorts_files_by_vacancy_subfolder() -> None:
    """Root inbox dan subfolder yang bukan lowongan dilewati; lowongan = nama subfolder."""
    workflow = load("intake_folder.json")
    by_name = {n["name"]: n for n in workflow["nodes"]}
    assert by_name["Daftar lowongan"]["parameters"]["url"] == "http://app:8000/inbox/lowongan"
    code = by_name["Pilah berkas"]["parameters"]["jsCode"]
    assert "berkas di root inbox" in code and "bukan id lowongan di database" in code
    assert "lowongan_id: alasan ? null : rel" in code
    flow = workflow["connections"]["Diproses?"]["main"]
    assert flow[0][0]["node"] == "Satu per satu"
    assert flow[1][0]["node"] == "Dilewati (lihat alasan)"
    prep = by_name["Siapkan berkas"]["parameters"]["jsCode"]
    assert "junior_architect" not in prep and "src.json.lowongan_id" in prep


@pytest.mark.parametrize("name", ["intake_form.json", "intake_folder.json"])
def test_workflows_send_once_without_429_retry(name: str) -> None:
    """Sejak batch E, 429 dan pengulangan diputuskan app (antrean), bukan n8n."""
    workflow = load(name)
    assert not nodes(workflow, ".wait")
    by_name = {n["name"]: n for n in workflow["nodes"]}
    body = by_name["Kirim ke /ingest"]["parameters"]["bodyParameters"]["parameters"]
    fields = {p["name"] for p in body}
    assert fields == {"lowongan_id", "sumber", "file"}
    text = json.dumps(workflow).lower()
    assert "percobaan" not in text and "retry-after" not in text
    assert "statusCode === 202" in by_name["Hasil"]["parameters"]["output"]


def _ternary(expr: str) -> str:
    """Ubah rantai `a ? b : c` (JS) menjadi ekspresi Python, dengan memperhatikan kurung."""
    depth, question = 0, None
    for i, ch in enumerate(expr):
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if depth == 0 and ch == "?":
            question = i
            break
    if question is None:
        return expr
    depth, nested = 0, 0
    for j in range(question + 1, len(expr)):
        ch = expr[j]
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if depth == 0 and ch == "?":
            nested += 1
        elif depth == 0 and ch == ":":
            if nested == 0:
                cond, then, rest = expr[:question], expr[question + 1 : j], expr[j + 1 :]
                return f"(({_ternary(then)}) if ({cond}) else ({_ternary(rest)}))"
            nested -= 1
    raise ValueError(expr)


def route(workflow: dict, status: int, detail_status: str | None = None) -> str:
    """Tiru ekspresi switch "Hasil" untuk satu jawaban /ingest; kembalikan node tujuan."""
    expr = {n["name"]: n for n in workflow["nodes"]}["Hasil"]["parameters"]["output"]
    expr = expr.removeprefix("={{").removesuffix("}}").strip()
    expr = expr.replace("(($json.body || {}).detail || {}).status", "detail")
    expr = expr.replace("===", "==").replace("&&", " and ").replace("$json.statusCode", "code")
    output = eval(_ternary(expr), {}, {"code": status, "detail": detail_status})  # noqa: S307
    return workflow["connections"]["Hasil"]["main"][output][0]["node"]


@pytest.mark.parametrize(
    ("status", "detail", "target"),
    [
        (202, None, "Diterima (dipindah worker)"),
        (409, "selesai", "Pindah ke diproses"),
        (409, "antre", "Lewati (coba menit berikutnya)"),
        (409, "sedang diproses", "Lewati (coba menit berikutnya)"),
        (422, None, "Pindah ke gagal"),
        (500, None, "Lewati (coba menit berikutnya)"),
    ],
)
def test_folder_routes_by_ingest_answer(status: int, detail, target: str) -> None:
    assert route(load("intake_folder.json"), status, detail) == target


@pytest.mark.parametrize(
    ("status", "target"),
    [(202, "Diterima"), (409, "Duplikat"), (422, "Berkas tidak terbaca"), (500, "Gagal"),
     (429, "Gagal")],
)  # fmt: skip
def test_form_routes_by_ingest_answer(status: int, target: str) -> None:
    assert route(load("intake_form.json"), status) == target


def test_folder_skips_files_already_in_app_queue() -> None:
    by_name = {n["name"]: n for n in load("intake_folder.json")["nodes"]}
    code = by_name["Pilah berkas"]["parameters"]["jsCode"]
    assert "json.dalam_antrean" in code and "(queued[rel] || []).includes(file.fileName)" in code


def test_form_accepts_docx_and_explains_unreadable_files() -> None:
    by_name = {n["name"]: n for n in load("intake_form.json")["nodes"]}
    code = by_name["Siapkan kiriman"]["parameters"]["jsCode"]
    assert "name.endsWith('.docx')" in code and "wordprocessingml.document" in code
    assert "name.endsWith('.doc')" not in code
    assert "statusCode === 422 ? 3" in by_name["Hasil"]["parameters"]["output"]
    message = by_name["Berkas tidak terbaca"]["parameters"]["completionMessage"]
    assert "PDF atau DOCX" in message and "skor" not in message.lower()


def test_retention_runs_daily_with_api_key_credential() -> None:
    workflow = load("retensi_harian.json")
    [trigger] = nodes(workflow, "scheduleTrigger")
    [rule] = trigger["parameters"]["rule"]["interval"]
    assert rule["field"] == "days" and rule["daysInterval"] == 1
    [call] = nodes(workflow, "httpRequest")
    params = call["parameters"]
    assert (params["method"], params["url"]) == ("POST", "http://app:8000/retensi/jalankan")
    assert call["credentials"] == {"httpHeaderAuth": {"name": "cv-screening-api"}}
    assert workflow["connections"][trigger["name"]]["main"][0][0]["node"] == call["name"]
