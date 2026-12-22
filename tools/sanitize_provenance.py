"""Make the committed provenance records portable without touching any result.

Two kinds of machine-specific text are rewritten in the tracked files under ``experiments/``:

1. the paths of recorded git working-tree status lines (for example ``?? docs/notes.md``) and of
   recorded untracked files, which name files of the development checkout: each path becomes
   ``<path>`` and the two-letter status code is kept, so the dirty flag and the number of changes
   stay readable;
2. Windows toolchain installation folders (``C:\\Program Files`` and ``C:\\Program Files (x86)``)
   in build manifests and build logs, which become ``<ProgramFiles>`` and ``<ProgramFiles(x86)>``.

Every other byte is unchanged. ``experiments/results/provenance_sanitisation.json`` records, for
each rewritten file, the SHA-256 of the original content (the value that other records, such as
``final_runs.json`` or ``archive_index.json``, refer to; the original files are in the repository
history up to tag v0.3.0) and of the rewritten content. For ``.gz`` files both hashes are of the
decompressed content, and the rewritten member is stored with modification time 0.
Entries with ``moved_to`` name files that were later moved out of the repository into a release
asset; their hashes stay valid for the copies in that asset.

    python tools/sanitize_provenance.py            # rewrite and update the record
    python tools/sanitize_provenance.py --check    # exit 1 if a file still needs rewriting
    python tools/sanitize_provenance.py --archive IN.zip OUT.zip

``--archive`` applies the same rewriting to the members of a release archive built by
``tools/make_release_archives.py``: rewritten members get a new ``sha256`` (and ``bytes``) and
``provenance_rewritten: true`` in the archive's MANIFEST.json, whose ``original_sha256`` values are
kept.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RECORD = ROOT / "experiments" / "results" / "provenance_sanitisation.json"
STATUS_KEYS = {"working_tree_status", "tracked_changes", "status", "untracked"}
STATUS_PARENTS = {"git", "holoenergy_repository"}
STATUS_LINE = re.compile(r"^(\?\?|[ MADRCU!]{2}) (?!<path>$)\S.*$")
PROGRAM_FILES = [
    (rb"C:\\Program Files (x86)", rb"<ProgramFiles(x86)>"),  # inside JSON strings
    (rb"C:\\Program Files", rb"<ProgramFiles>"),
    (rb"C:\Program Files (x86)", rb"<ProgramFiles(x86)>"),
    (rb"C:\Program Files", rb"<ProgramFiles>"),
    (rb"C:/Program Files (x86)", rb"<ProgramFiles(x86)>"),
    (rb"C:/Program Files", rb"<ProgramFiles>"),
]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def portable_status(text: str, key: str = "status") -> str:
    if key == "untracked":
        return "<path>"
    lines = text.split("\n")
    return "\n".join(f"{m.group(1)} <path>" if (m := STATUS_LINE.match(x)) else x for x in lines)


def status_strings(node, parent=None, found=None):
    """Every git status string (or list item) in a parsed JSON document."""
    found = [] if found is None else found
    if isinstance(node, dict):
        for key, value in node.items():
            if key in STATUS_KEYS and parent in STATUS_PARENTS:
                items = value if isinstance(value, list) else [value]
                found.extend((key, item) for item in items if isinstance(item, str))
            else:
                status_strings(value, key, found)
    elif isinstance(node, list):
        for value in node:
            status_strings(value, parent, found)
    return found


def json_documents(data: bytes, name: str):
    text = data.decode("utf-8")
    if name.endswith(".jsonl") or name.endswith(".jsonl.gz"):
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    return [json.loads(text)]


def rewrite(data: bytes, name: str) -> bytes:
    out = data
    for old, new in PROGRAM_FILES:
        out = out.replace(old, new)
    if ".json" in name:
        for doc in json_documents(out, name):
            for key, original in status_strings(doc):
                portable = portable_status(original, key)
                if portable != original:
                    old = json.dumps(original).encode()
                    out = out.replace(old, json.dumps(portable).encode())
        left = [ks for d in json_documents(out, name) for ks in status_strings(d)]
        if any(portable_status(s, k) != s for k, s in left):
            raise RuntimeError(f"{name}: a status string could not be rewritten in place")
    return out


def rewrite_member(data: bytes, name: str) -> bytes:
    """Rewritten bytes of an archive member or file (``data`` unchanged when nothing applies)."""
    packed = name.endswith(".gz")
    try:
        content = gzip.decompress(data) if packed else data
        new = rewrite(content, name[:-3] if packed else name)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return data
    if new == content:
        return data
    return gzip.compress(new, mtime=0) if packed else new


def repack(source: Path, target: Path) -> int:
    changed = 0
    with zipfile.ZipFile(source) as zin:
        manifest = json.loads(zin.read("MANIFEST.json"))
        entries = {entry["file"]: entry for entry in manifest["files"]}
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for name in zin.namelist():
                if name == "MANIFEST.json":
                    continue
                data = zin.read(name)
                if name in entries:
                    new = rewrite_member(data, name)
                    if new != data:
                        changed += 1
                        entries[name].update(
                            bytes=len(new), sha256=sha256(new), provenance_rewritten=True
                        )
                        data = new
                zout.writestr(name, data)
            manifest["provenance_rewritten_by"] = "tools/sanitize_provenance.py"
            zout.writestr("MANIFEST.json", json.dumps(manifest, indent=1) + "\n")
    return changed


def tracked():
    out = subprocess.run(
        ["git", "ls-files", "experiments"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    suffixes = (".json", ".jsonl", ".log", ".out", ".txt", ".gz")
    return [ROOT / p for p in out.splitlines() if p.endswith(suffixes)]


def main(argv=None) -> int:
    args = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    args.add_argument("--check", action="store_true", help="only report files still to rewrite")
    args.add_argument("--archive", nargs=2, type=Path, metavar=("IN", "OUT"))
    parsed = args.parse_args(argv)
    if parsed.archive:
        print(f"{repack(*parsed.archive)} members rewritten")
        return 0
    check = parsed.check
    record = json.loads(RECORD.read_text("utf-8")) if RECORD.exists() else {"files": {}}
    pending = []
    for path in tracked():
        if path == RECORD:
            continue
        rel = path.relative_to(ROOT).as_posix()
        raw = path.read_bytes()
        packed = rel.endswith(".gz")
        content = gzip.decompress(raw) if packed else raw
        new = rewrite(content, rel[:-3] if packed else rel)
        if new == content:
            continue
        pending.append(rel)
        if check:
            continue
        entry = record["files"].get(rel, {"original_sha256": sha256(content)})
        entry["sanitised_sha256"] = sha256(new)
        record["files"][rel] = entry
        path.write_bytes(gzip.compress(new, mtime=0) if packed else new)
    if check:
        for rel in pending:
            print(f"needs rewriting: {rel}")
        return 1 if pending else 0
    record["note"] = (
        "Original and portable SHA-256 of provenance files rewritten by tools/sanitize_provenance.py"
        " (decompressed content for .gz files)."
    )
    record["files"] = dict(sorted(record["files"].items()))
    RECORD.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(f"rewrote {len(pending)} files; record: {RECORD.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
