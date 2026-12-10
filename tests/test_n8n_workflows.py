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
    assert fields["cv"]["acceptFileTypes"] == ".pdf" and fields["cv"]["multipleFiles"] is False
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
    assert read["parameters"]["fileSelector"].startswith("/home/node/.n8n-files/inbox/")
    targets = sorted(
        p["value"]
        for n in nodes(workflow, "httpRequest") if n["parameters"]["url"].endswith("/inbox/pindah")
        for p in n["parameters"]["bodyParameters"]["parameters"] if p["name"] == "tujuan"
    )  # fmt: skip
    assert targets == ["diproses", "gagal"]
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
