"""Build a Zenodo-ready archive of the final 100 Hz traces. Nothing is uploaded.

The archive contains every ``logs/final/full/*.trace.jsonl.gz`` named by a committed final summary,
a MANIFEST.json and a README. For each trace the manifest records:
- the SHA256 of the gzip file and of its decompressed content (the latter is the value recorded
  in the summary);
- the run label, commit and dirty flag;
- the configuration SHA256 and the backend binary SHA256.
A trace whose content hash does not match its summary is refused.

    uv run python tools/make_trace_archive.py [--output dist/holoenergy_final_traces.zip]
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FINAL = ROOT / "experiments/results/final/native"
FULL = ROOT / "logs/final/full"

README = """HoloEnergy final native runs: 100 Hz traces
=============================================

Per-tick traces (JSON lines, gzip) of the 36 final native runs. They were produced from a clean
commit on HoloOcean 2.3.0 rebuilt with the drag-units patch, at 100 Hz. Each run's summary and
0.1 s trace are in the HoloEnergy repository under experiments/results/final/native/.

Verification: for each entry in MANIFEST.json, the SHA256 of the decompressed trace must equal
`content_sha256`, which is also the value stored in the run's summary (traces.full_per_tick).
experiments/verify_final_energy.py recomputes every reported energy from these traces.

The patched HoloOcean binary itself is not redistributed. Its SHA256 is recorded per run.
docs/holoocean_patched_build.md gives the source patch, the HoloOcean and Unreal commits, the
compiler and the build recipe.

Contents
--------
traces/<run>.trace.jsonl.gz   one JSON object per 10 ms tick (time_s, dt_s, power, voltage, thrust,
                              wrench, position, component power, ...)
MANIFEST.json                 per trace: SHA256 of the gzip and of its content, commit, dirty flag,
                              configuration SHA256, backend binary SHA256, summary path
verify_trace_archive.py       stand-alone check of every hash in the manifest
zenodo_metadata.json          title, creators and description for a Zenodo deposit; the licence of
                              the data is for the author to choose

Reproduce
---------
1. Check the archive without the repository (the verifier is included and needs only the Python
   standard library):
       python verify_trace_archive.py holoenergy_final_traces.zip
2. Check the energy of every run against the traces (needs the repository at the manifest commit):
       git checkout <commit in MANIFEST.json>
       unzip -j holoenergy_final_traces.zip 'traces/*' -d logs/final/full
       python experiments/verify_final_energy.py       # 36/36 runs, worst relative error 2.5e-13
       python experiments/analyze_final_experiments.py # tables and figures, byte-identical
3. Regenerate the traces (optional, needs the patched HoloOcean build): see
   docs/native_runs.md and docs/holoocean_patched_build.md. The backend check
   (tools/check_holoocean_backend.py) must pass and the patch SHA256 must match
   docs/holoocean_patched_build.md. A rebuild is not expected to reproduce the binary SHA256
   bit-for-bit; the binary SHA256 in the manifest identifies the build used for these traces.

Limits: the traces are simulator output. They contain no physical measurement and do not validate
any vehicle; the propulsion values follow HoloOcean's drag model.
"""


def zenodo_metadata(manifest):
    """Deposit metadata from CITATION.cff (authors as recorded there); no licence is chosen."""
    import re

    cff = (ROOT / "CITATION.cff").read_text(encoding="utf-8")
    family = re.search(r"family-names:\s*(.+)", cff).group(1).strip()
    given = re.search(r"given-names:\s*(.+)", cff).group(1).strip()
    return {
        "title": "HoloEnergy final native runs: 100 Hz traces (HoloOcean 2.3.0, drag-patched)",
        "upload_type": "dataset",
        "creators": [{"name": f"{family}, {given}"}],
        "description": (
            f"Per-tick (100 Hz) traces of {manifest['runs']} native HoloOcean runs with the "
            "HoloEnergy energy layer, with SHA256 manifest. Simulator output; no physical "
            "measurement; not a validation of any vehicle."
        ),
        "related_identifiers": [
            {
                "identifier": "https://github.com/AndreaBedei1/HoloEnergy",
                "relation": "isSupplementTo",
                "scheme": "url",
            }
        ],
        "keywords": ["marine robotics", "energy simulation", "HoloOcean", "reproducibility"],
        "notes": "HoloOcean binary not included; commit(s): " + ", ".join(manifest["commits"]),
    }


def entries():
    for summary_path in sorted(FINAL.glob("*/*.summary.json")):
        s = json.loads(summary_path.read_text(encoding="utf-8"))
        label = s["spec"]["label"]
        trace = FULL / f"{label}.trace.jsonl.gz"
        raw = trace.read_bytes()
        content = hashlib.sha256(gzip.decompress(raw)).hexdigest()
        expected = s["traces"]["full_per_tick"]["content_sha256"]
        if content != expected:
            raise SystemExit(f"{trace}: content SHA256 {content} != summary {expected}")
        yield (
            trace,
            {
                "run": label,
                "group": s["spec"]["group"],
                "file": trace.name,
                "gzip_sha256": hashlib.sha256(raw).hexdigest(),
                "content_sha256": content,
                "bytes": len(raw),
                "commit": s["provenance"]["git"].get("commit"),
                "dirty": s["provenance"]["git"].get("dirty"),
                "config_sha256": s.get("config_sha256"),
                "backend_binary_sha256": s["provenance"]["backend"].get("binary_sha256"),
                "summary": f"experiments/results/final/native/{s['spec']['group']}/{summary_path.name}",
            },
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, default=ROOT / "dist/holoenergy_final_traces.zip")
    args = parser.parse_args(argv)
    items = list(entries())
    manifest = {
        "description": "HoloEnergy final native runs, 100 Hz traces",
        "runs": len(items),
        "commits": sorted({m["commit"] for _, m in items}),
        "files": [m for _, m in items],
        "license_note": "generated simulation data; HoloOcean binary not included",
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(args.output, "w", compression=zipfile.ZIP_STORED) as archive:
        for path, meta in items:
            archive.write(path, f"traces/{meta['file']}")
        archive.writestr("MANIFEST.json", json.dumps(manifest, indent=2) + "\n")
        archive.writestr("README.txt", README)
        archive.write(ROOT / "tools/verify_trace_archive.py", "verify_trace_archive.py")
        archive.writestr(
            "zenodo_metadata.json", json.dumps(zenodo_metadata(manifest), indent=2) + "\n"
        )
    digest = hashlib.sha256(args.output.read_bytes()).hexdigest()
    print(
        f"{len(items)} traces -> {args.output} ({args.output.stat().st_size / 1e6:.1f} MB) sha256 {digest}"
    )


if __name__ == "__main__":
    main()
