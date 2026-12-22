"""The committed provenance records are portable and match their sanitisation record."""

import gzip
import hashlib
import importlib.util
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RECORD = ROOT / "experiments" / "results" / "provenance_sanitisation.json"


def load_tool():
    spec = importlib.util.spec_from_file_location(
        "sanitize_provenance", ROOT / "tools" / "sanitize_provenance.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def content(path):
    raw = path.read_bytes()
    return gzip.decompress(raw) if path.suffix == ".gz" else raw


def test_every_rewritten_file_matches_its_recorded_portable_hash():
    record = json.loads(RECORD.read_text("utf-8"))["files"]
    assert record
    for rel, entry in record.items():
        if "moved_to" in entry:  # kept in a release asset, outside the repository
            assert not (ROOT / rel).exists(), rel
            continue
        data = content(ROOT / rel)
        assert hashlib.sha256(data).hexdigest() == entry["sanitised_sha256"], rel
        assert entry["original_sha256"] != entry["sanitised_sha256"], rel


def test_no_committed_provenance_file_still_needs_rewriting():
    assert load_tool().main(["--check"]) == 0


def test_rewrite_keeps_status_codes_and_hides_paths():
    tool = load_tool()
    doc = {
        "git": {
            "working_tree_status": ["?? docs/notes.md", " M holoenergy/cli.py"],
            "untracked": ["runs/"],
            "commit": "abc",
        },
        "files": {"licence": "CC BY 4.0"},
        "compiler": "C:\\Program Files (x86)\\Microsoft Visual Studio",
    }
    out = json.loads(tool.rewrite(json.dumps(doc).encode(), "x.json"))
    assert out["git"]["working_tree_status"] == ["?? <path>", " M <path>"]
    assert out["git"]["untracked"] == ["<path>"]
    assert out["git"]["commit"] == "abc"
    assert out["files"]["licence"] == "CC BY 4.0"
    assert out["compiler"] == "<ProgramFiles(x86)>\\Microsoft Visual Studio"


def test_committed_results_have_no_drive_letter_paths():
    pattern = re.compile(rb"(?<![A-Za-z0-9])[A-Za-z]:(?:\\\\|\\|/)[A-Za-z0-9_.~$-]")
    text = (".json", ".jsonl", ".csv", ".md", ".txt", ".gz")
    for path in (ROOT / "experiments").rglob("*"):
        if path.is_file() and path.name.endswith(text) and "__pycache__" not in path.parts:
            data = content(path)
            assert not pattern.search(data), path.relative_to(ROOT).as_posix()
