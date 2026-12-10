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
def test_ingest_calls_use_internal_service_and_long_timeout(path: Path) -> None:
    for node in nodes(json.loads(path.read_text(encoding="utf-8")), "httpRequest"):
        params = node["parameters"]
        assert params["url"].startswith("http://app:8000/")
        assert "localhost" not in params["url"] and "127.0.0.1" not in params["url"]
        if params["url"].endswith("/ingest"):
            assert params["options"]["timeout"] > 240_000  # > PIPELINE_TIMEOUT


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


@pytest.mark.parametrize(("name", "prep"), [("intake_form.json", "Siapkan kiriman"),
                                            ("intake_folder.json", "Siapkan berkas")])  # fmt: skip
def test_workflows_send_attempt_number_for_429_notification(name: str, prep: str) -> None:
    """App hanya menotifikasi 429 di percobaan terakhir; n8n wajib mengirim nomornya."""
    workflow = load(name)
    by_name = {n["name"]: n for n in workflow["nodes"]}
    fields = {
        p["name"]: p.get("value")
        for p in by_name["Kirim ke /ingest"]["parameters"]["bodyParameters"]["parameters"]
    }
    assert fields["percobaan"] == "={{ $json.percobaan }}"
    assert fields["maks_percobaan"] == "={{ $json.maks_percobaan }}"
    code = by_name[prep]["parameters"]["jsCode"]
    assert "const MAKS_PERCOBAAN = 3;" in code and "maks_percobaan: MAKS_PERCOBAAN" in code
    retry = by_name["Hasil"]["parameters"]["output"]
    assert f"$('{prep}').item.json.percobaan < $('{prep}').item.json.maks_percobaan" in retry


def test_form_accepts_docx_and_explains_unreadable_files() -> None:
    by_name = {n["name"]: n for n in load("intake_form.json")["nodes"]}
    code = by_name["Siapkan kiriman"]["parameters"]["jsCode"]
    assert "name.endsWith('.docx')" in code and "wordprocessingml.document" in code
    assert "name.endsWith('.doc')" not in code
    assert "statusCode === 422 ? 4" in by_name["Hasil"]["parameters"]["output"]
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
