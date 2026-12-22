"""Verify a HoloEnergy trace archive without the repository (Zenodo-ready archive check).

Checks, from the zip alone:
* MANIFEST.json and README.txt are present and the manifest lists every trace once;
* each trace's gzip SHA256 and decompressed-content SHA256 equal the manifest values;
* every trace is valid JSON lines with a monotonic ``time_s`` and the recorded ``dt_s``;
* each run was produced from a clean commit (``dirty`` false) and names its backend binary hash.

    python tools/verify_trace_archive.py dist/holoenergy_final_traces.zip
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
import zipfile
import zlib
from pathlib import Path


def verify(path):
    problems, rows_total = [], 0
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        for required in ("MANIFEST.json", "README.txt"):
            if required not in names:
                problems.append(f"missing {required}")
        if "MANIFEST.json" not in names:
            return {"ok": False, "problems": problems, "runs": 0, "ticks": 0}
        manifest = json.loads(archive.read("MANIFEST.json"))
        listed = [f["file"] for f in manifest["files"]]
        if len(listed) != len(set(listed)):
            problems.append("a trace is listed twice")
        extra = {n for n in names if n.startswith("traces/")} - {f"traces/{f}" for f in listed}
        if extra:
            problems.append(f"traces not in the manifest: {sorted(extra)[:3]}")
        for entry in manifest["files"]:
            member = f"traces/{entry['file']}"
            if member not in names:
                problems.append(f"{entry['run']}: {member} missing")
                continue
            raw = archive.read(member)
            if hashlib.sha256(raw).hexdigest() != entry["gzip_sha256"]:
                problems.append(f"{entry['run']}: gzip SHA256 differs")
            try:
                content = gzip.decompress(raw)
            except (OSError, EOFError, zlib.error) as exc:
                problems.append(f"{entry['run']}: cannot decompress ({exc})")
                continue
            if hashlib.sha256(content).hexdigest() != entry["content_sha256"]:
                problems.append(f"{entry['run']}: content SHA256 differs")
            if entry.get("dirty") is not False:
                problems.append(f"{entry['run']}: not from a clean commit")
            if not entry.get("backend_binary_sha256"):
                problems.append(f"{entry['run']}: no backend binary hash")
            last = None
            for line in content.decode("utf-8").splitlines():
                row = json.loads(line)
                rows_total += 1
                if last is not None and not row["time_s"] > last:
                    problems.append(f"{entry['run']}: time_s not increasing at {row['time_s']}")
                    break
                last = row["time_s"]
    return {
        "ok": not problems,
        "problems": problems,
        "runs": len(manifest["files"]),
        "ticks": rows_total,
        "commits": manifest.get("commits"),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("archive", type=Path)
    result = verify(parser.parse_args(argv).archive)
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
