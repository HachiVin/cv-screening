"""Import workflow n8n/workflows/*.json ke container n8n, lalu publish.

python n8n/import_workflows.py [--no-publish]

File workflow di repo hanya menyimpan NAMA credential (mis. "cv-screening-api"),
bukan ID-nya, karena ID berbeda di setiap instalasi n8n. Script ini mencari ID
credential dengan nama dan tipe yang sama di n8n lokal, menyisipkannya ke salinan
sementara, lalu meng-import salinan itu. File di repo tidak diubah.

Isi credential tidak pernah dibaca dalam bentuk terbuka: ekspor tanpa --decrypted,
dan yang dipakai hanya id, nama, dan tipe.
"""

from __future__ import annotations

import argparse
import copy
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_DIR = ROOT / "n8n" / "workflows"
COMPOSE = ["docker", "compose", "exec", "-T", "n8n"]


def link_credentials(workflow: dict, credentials: list[dict]) -> tuple[dict, list[str]]:
    """Salinan workflow dengan ID credential diisi berdasarkan (tipe, nama).

    Kembalikan juga daftar credential yang tidak ditemukan.
    """
    index = {(c["type"], c["name"]): c["id"] for c in credentials}
    linked = copy.deepcopy(workflow)
    missing: list[str] = []
    for node in linked.get("nodes", []):
        for cred_type, ref in (node.get("credentials") or {}).items():
            found = index.get((cred_type, ref.get("name")))
            if found is None:
                ref.pop("id", None)
                missing.append(f"{node['name']}: {cred_type} '{ref.get('name')}'")
            else:
                ref["id"] = found
    return linked, missing


def strip_credential_ids(workflow: dict) -> dict:
    """Salinan workflow tanpa ID credential (untuk disimpan di repo)."""
    clean = copy.deepcopy(workflow)
    for node in clean.get("nodes", []):
        for ref in (node.get("credentials") or {}).values():
            ref.pop("id", None)
    return clean


def _run(args: list[str], stdin: str | None = None) -> str:
    result = subprocess.run(
        [*COMPOSE, *args], input=stdin, capture_output=True, text=True, cwd=ROOT,
        encoding="utf-8",
    )  # fmt: skip
    if result.returncode != 0:
        raise SystemExit(f"gagal: {' '.join(args[:2])}\n{result.stderr[-800:]}")
    return result.stdout


def local_credentials() -> list[dict]:
    """id, nama, dan tipe credential di n8n lokal (isi terenkripsi diabaikan)."""
    _run(["sh", "-c", "n8n export:credentials --all --output=/tmp/kredensial.json >/dev/null 2>&1 "
                      "|| echo '[]' > /tmp/kredensial.json"])  # fmt: skip
    raw = _run(["sh", "-c", "cat /tmp/kredensial.json; rm -f /tmp/kredensial.json"])
    return [{"id": c["id"], "name": c["name"], "type": c["type"]} for c in json.loads(raw or "[]")]


def import_workflow(path: Path, credentials: list[dict], publish: bool) -> list[str]:
    """Import satu workflow; publish bila semua credential ditemukan."""
    workflow = json.loads(path.read_text(encoding="utf-8"))
    linked, missing = link_credentials(workflow, credentials)
    target = f"/tmp/{path.name}"
    _run(["sh", "-c", f"cat > {target}"], stdin=json.dumps(linked, ensure_ascii=False))
    _run(["n8n", "import:workflow", f"--input={target}"])
    _run(["rm", "-f", target])
    if publish and not missing:
        _run(["n8n", "publish:workflow", f"--id={workflow['id']}"])
    return missing


def _main() -> None:
    parser = argparse.ArgumentParser(description="Import dan publish workflow n8n.")
    parser.add_argument("--no-publish", action="store_true")
    args = parser.parse_args()
    credentials = local_credentials()
    problems = False
    for path in sorted(WORKFLOW_DIR.glob("*.json")):
        missing = import_workflow(path, credentials, publish=not args.no_publish)
        status = "di-import" + ("" if args.no_publish or missing else " dan di-publish")
        print(f"{path.name}: {status}")
        for item in missing:
            problems = True
            print(f"  credential belum ada di n8n: {item} -> buat dulu di UI, lalu jalankan ulang")
    # Perubahan lewat CLI baru berlaku di n8n yang sedang berjalan setelah restart.
    subprocess.run(["docker", "compose", "restart", "n8n"], cwd=ROOT, check=True,
                   capture_output=True)  # fmt: skip
    print("n8n di-restart")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    _main()
