"""The archive verifier accepts a consistent archive and rejects tampering."""

import gzip
import hashlib
import importlib.util
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "verify_trace_archive", ROOT / "tools/verify_trace_archive.py"
)
verify_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify_module)


def build(path, tamper=False, dirty=False):
    content = "\n".join(
        json.dumps({"time_s": 0.01 * (i + 1), "dt_s": 0.01}) for i in range(5)
    ).encode()
    raw = gzip.compress(content)
    entry = {
        "run": "R1",
        "file": "R1.trace.jsonl.gz",
        "gzip_sha256": hashlib.sha256(raw).hexdigest(),
        "content_sha256": hashlib.sha256(content).hexdigest(),
        "dirty": dirty,
        "backend_binary_sha256": "ab" * 32,
    }
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(
            "traces/R1.trace.jsonl.gz",
            raw[:12] + bytes([raw[12] ^ 0xFF]) + raw[13:] if tamper else raw,
        )
        z.writestr("MANIFEST.json", json.dumps({"files": [entry], "commits": ["c"]}))
        z.writestr("README.txt", "x")


def test_consistent_archive_passes(tmp_path):
    build(tmp_path / "a.zip")
    result = verify_module.verify(tmp_path / "a.zip")
    assert result["ok"] and result["runs"] == 1 and result["ticks"] == 5


def test_tampered_or_dirty_archive_fails(tmp_path):
    build(tmp_path / "t.zip", tamper=True)
    assert not verify_module.verify(tmp_path / "t.zip")["ok"]
    build(tmp_path / "d.zip", dirty=True)
    problems = verify_module.verify(tmp_path / "d.zip")["problems"]
    assert any("clean commit" in p for p in problems)


def test_the_prepared_archive_verifies_when_present():
    archive = ROOT / "dist/holoenergy_final_traces.zip"
    if not archive.exists():
        return
    result = verify_module.verify(archive)
    assert result["ok"], result["problems"]
    assert result["runs"] == 36
