"""Reset untuk demo (screening/demo_reset.py) dengan Docker palsu."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from screening import demo_reset


@pytest.fixture
def folders(tmp_path: Path, monkeypatch) -> Path:
    samples = tmp_path / "samples"
    for name in demo_reset.SAMPLE_NAMES:
        for sub, ext in (("", "pdf"), ("_extracted_json", "json"), ("_assessed_json", "json")):
            (samples / sub).mkdir(parents=True, exist_ok=True)
            (samples / sub / f"{name}.{ext}").write_text("rekaan")
    inbox = tmp_path / "inbox" / "junior_architect"
    (inbox / "diproses").mkdir(parents=True)
    (inbox / "diproses" / "lama.pdf").write_text("rekaan")
    (inbox / "baru.pdf").write_text("rekaan")
    monkeypatch.setattr(demo_reset, "SAMPLES", samples)
    monkeypatch.setattr(demo_reset, "BACKUP_DIR", samples / "_backup")
    monkeypatch.setattr(demo_reset, "INBOX_DIR", tmp_path / "inbox")
    return tmp_path


class FakeDocker:
    """Catat perintah docker compose; isi override dibaca saat `up`."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.overrides: list[str] = []

    def __call__(self, cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
        self.calls.append(cmd)
        if "-f" in cmd and "up" in cmd:
            self.overrides.append(Path(cmd[cmd.index("-f") + 3]).read_text(encoding="utf-8"))
        elif "up" in cmd:
            self.overrides.append("")
        if "pg_dump" in cmd:
            kwargs["stdout"].write(b"-- dump rekaan\n")
        return subprocess.CompletedProcess(cmd, 0)

    def verbs(self) -> list[str]:
        return [
            next(w for w in c[2:] if w in ("stop", "exec", "up"))
            + (":pg_dump" if "pg_dump" in c else ":psql" if "psql" in c else "")
            for c in self.calls
        ]


def test_reset_order_backup_cache_mode_without_dingtalk_or_groq(folders: Path) -> None:
    docker, sent = FakeDocker(), []
    lines = demo_reset.reset(docker, lambda: True, lambda pdfs: sent.extend(pdfs) or ["ok"],
                             "20261211_090000")  # fmt: skip
    assert docker.verbs() == ["stop", "exec:pg_dump", "exec:psql", "up", "up"]
    assert "TRUNCATE kandidat RESTART IDENTITY CASCADE" in docker.calls[2]
    during, after = docker.overrides
    for line in ('LLM_CACHE_DIR: "data/samples"', 'DINGTALK_WEBHOOK_URL: ""',
                 'DINGTALK_SECRET: ""', f'GROQ_API_KEY: "{demo_reset.FAKE_GROQ_KEY}"'):  # fmt: skip
        assert line in during
    assert after == ""  # kembali ke .env
    assert [p.stem for p in sent] == demo_reset.SAMPLE_NAMES
    backup = folders / "samples" / "_backup"
    assert (backup / "demo_reset_20261211_090000.sql").read_bytes() == b"-- dump rekaan\n"
    moved = backup / "demo_reset_20261211_090000_inbox" / "junior_architect"
    assert (moved / "baru.pdf").exists() and (moved / "diproses" / "lama.pdf").exists()
    assert not [p for p in (folders / "inbox").rglob("*") if p.is_file()]
    assert lines[1] == "inbox: 2 berkas dipindah"


def test_mode_demo_leaves_app_in_demo_mode(folders: Path) -> None:
    docker = FakeDocker()
    demo_reset.reset(docker, lambda: True, lambda pdfs: [], "x", demo_mode=True)
    assert 'DEMO_ANONIM: "1"' in docker.overrides[-1]
    assert 'DEMO_ANONIM: "0"' in docker.overrides[0]


def test_missing_cache_stops_before_touching_anything(folders: Path) -> None:
    (folders / "samples" / "_assessed_json" / "CV Sample 3.json").unlink()
    docker = FakeDocker()
    with pytest.raises(SystemExit, match="CV Sample 3"):
        demo_reset.reset(docker, lambda: True, lambda pdfs: [], "x")
    assert docker.calls == []
    assert (folders / "inbox" / "junior_architect" / "baru.pdf").exists()
