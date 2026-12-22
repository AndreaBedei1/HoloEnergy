"""Build the release archives of the experimental data that are too large for the repository.

Each archive is a zip with the selected files, a MANIFEST.json and a README.txt. Machine-specific
paths inside text files (the repository, its parent folder, the home folder in its long, short
and POSIX-shell forms, LOCALAPPDATA, the user name and any ``--placeholder`` root) are replaced by
placeholders such as ``<repo>`` or ``<home>``; the manifest records, for every file, the SHA-256 of
the original bytes (the value that run summaries and ``experiments/article/run_numbers.json``
refer to) and of the archived bytes. Helper scripts and images are not archived. The build stops
if any drive-letter path or the user name is still present after the replacement. The archives
written by the call are added to (or replaced in) SHA256SUMS in the output folder. Nothing is
uploaded.

    python tools/make_release_archives.py --output dist/release \
        --runs runs/example_mission runs/app_verification runs/benchmark \
               runs/scenario_verification \
        --battery-data data/external/battery_validation \
        --app-figures <application workspace> \
        [--placeholder "<simulator build folder>=<build-root>"]

Recorded git status lines and Windows toolchain folders are made portable as in
``tools/sanitize_provenance.py``.

The 100 Hz traces of the final native runs are packed by ``tools/make_trace_archive.py``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sanitize_provenance import rewrite_member  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
TEXT = {".json", ".jsonl", ".txt", ".log", ".csv", ".yaml", ".yml", ".md", ".out", ".err"}
SKIP = {".jpg", ".jpeg", ".png", ".pyc", ".py", ".sh", ".bat", ".ps1", ".cmd"}
# A placeholder replaces a root only when the next character ends a path component.
BOUNDARY = r"(?=$|[\\/\"'\s:;,)\]}>|])"
RESIDUAL = re.compile(rb"(?<![A-Za-z0-9])[A-Za-z]:(?:\\\\|\\|/)[A-Za-z0-9_.~$-]")


class ArchiveError(RuntimeError):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def short_path(path):
    """Windows 8.3 form of ``path`` (``None`` elsewhere or when it equals the long form)."""
    if os.name != "nt":
        return None
    import ctypes

    buffer = ctypes.create_unicode_buffer(1024)
    if ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, 1024):
        short = buffer.value
        return short if short.lower() != str(path).lower() else None
    return None


def path_forms(root):
    text = str(root).rstrip("\\/")
    forms = {text, text.replace("\\", "/"), text.replace("\\", "\\\\")}
    drive = re.match(r"^([A-Za-z]):[\\/](.*)$", text)
    if drive:  # POSIX-shell form used by Git Bash and MSYS: /f/folder/...
        forms.add(f"/{drive.group(1).lower()}/" + drive.group(2).replace("\\", "/"))
    return {f for f in forms if f}


def path_patterns(roots):
    """(regex, placeholder) pairs, longest roots first, each matched up to a path boundary."""
    pairs = []
    for root, name in roots:
        for form in path_forms(root):
            pairs.append((form, name))
    pairs.sort(key=lambda p: -len(p[0]))
    return [(re.compile(re.escape(form) + BOUNDARY, re.IGNORECASE), name) for form, name in pairs]


def sanitise(data: bytes, patterns, user=None) -> bytes:
    text = data.decode("utf-8", errors="surrogateescape")
    for pattern, name in patterns:
        text = pattern.sub(lambda _m, n=name: n, text)
    if user:
        text = re.sub(re.escape(user), "<user>", text, flags=re.IGNORECASE)
    return text.encode("utf-8", errors="surrogateescape")


def residuals(data: bytes, user=None):
    found = [m.group(0).decode("ascii", "replace") for m in RESIDUAL.finditer(data)]
    if user and user.lower().encode() in data.lower():
        found.append(user)
    return found


def parse_placeholder(item):
    root, sep, name = item.partition("=")
    if not sep or not root.strip() or not name.strip():
        raise ArchiveError(f"--placeholder needs ROOT=<name>, got {item!r}")
    return Path(root.strip()), name.strip()


def git(*cmd):
    try:
        return subprocess.run(
            ["git", *cmd], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def collect(sources):
    prefixes = [prefix for _base, prefix in sources]
    if len(set(prefixes)) != len(prefixes):
        raise ArchiveError(f"two inputs map to the same archive folder: {prefixes}")
    files = []
    for base, prefix in sources:
        if not base.is_dir():
            raise ArchiveError(f"input folder not found: {base}")
        chosen = [
            p
            for p in sorted(base.rglob("*"))
            if p.is_file() and p.suffix.lower() not in SKIP and "__pycache__" not in p.parts
        ]
        if not chosen:
            raise ArchiveError(f"input folder has no files to archive: {base}")
        files += [(p, f"{prefix}/{p.relative_to(base).as_posix()}") for p in chosen]
    return files


def build(archive, sources, readme, patterns, user=None):
    entries, problems = [], []
    payload = []
    for path, name in collect(sources):
        raw = path.read_bytes()
        data = sanitise(raw, patterns, user) if path.suffix.lower() in TEXT else raw
        data = rewrite_member(data, name)
        if path.suffix.lower() in TEXT:
            left = residuals(data, user)
            if left:
                problems.append(f"{name}: {sorted(set(left))[:3]}")
        payload.append((name, data))
        entries.append(
            {
                "file": name,
                "bytes": len(data),
                "sha256": sha256(data),
                "original_sha256": sha256(raw),
                "paths_replaced": data != raw,
            }
        )
    if problems:
        raise ArchiveError("machine-specific paths remain:\n" + "\n".join(problems[:20]))
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in payload:
            zf.writestr(name, data)
        manifest = {
            "archive": archive.name,
            "repository_commit": git("rev-parse", "HEAD"),
            "placeholders": sorted(
                {name for _p, name in patterns} | ({"<user>"} if user else set())
            ),
            "files": entries,
        }
        zf.writestr("MANIFEST.json", json.dumps(manifest, indent=1) + "\n")
        zf.writestr("README.txt", readme)
    return len(entries)


RUNS_README = """HoloEnergy native mission runs: reports, provenance and per-tick records
==========================================================================

Runs started from the HoloEnergy application, by tools/verify_scenarios.py and by
experiments/article/run_example_mission.py on HoloOcean 2.3.0 with the drag-units patch at
100 Hz: the illustrative mission with an acoustic modem and the reference missions with their
repetitions. Each run folder holds the run report, the run provenance (native.json: commit,
configuration and executable SHA-256), the state rows (one every ten ticks) and the logs of the
simulator process. Camera images and helper scripts are not included.

MANIFEST.json gives, per file, the SHA-256 of the archived bytes and of the original bytes;
experiments/article/run_numbers.json and the run summaries refer to the original hashes.
Machine-specific paths were replaced by placeholders (<repo>, <home>, <user>, ...), which
changes the bytes of the affected text files only (paths_replaced = true).
"""

BATTERY_README = """HoloEnergy battery validation: measured cell data and model outputs
==================================================================

panasonic_18650pf/: Panasonic NCR18650PF cell tests at 25 degC from P. Kollmeyer, Panasonic
18650PF Li-ion Battery Data, Mendeley Data V1 (2018), doi:10.17632/wykht8y7tg.1, licence CC BY
4.0 (https://creativecommons.org/licenses/by/4.0/); unchanged copies of the archived record
(their SHA-256 equal the hashes published by Mendeley). derived/: CSV conversions of the MATLAB
`meas` structure written by experiments/battery_validation/convert_mat.py. timeseries/: measured
current, measured voltage and HoloEnergy L1 model voltage per sample, written by
experiments/battery_validation/validate.py of the HoloEnergy repository.
"""


APP_FIGURES_README = """HoloEnergy application workspace behind Figures 2 and 6 of the article
=====================================================================

projects/ holds the project (robot, equipment and mission plan, in the editable-plan mode used
for Figure 2); runs/ holds its native run of the Dam inspection scenario on HoloOcean 2.3.0 with
the drag-units patch at 100 Hz (run report, provenance, job, per-tick energy records). Serve the
unpacked folder with `holoenergy-dashboard --workspace <folder>` and run
experiments/article/figures/make_fig_app.py on the project and run shown in the application.

MANIFEST.json gives, per file, the SHA-256 of the archived bytes and of the original bytes.
Machine-specific paths were replaced by placeholders (<repo>, <home>, <build-root>, ...).
"""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--output", type=Path, default=ROOT / "dist/release")
    ap.add_argument("--runs", type=Path, nargs="*", default=[])
    ap.add_argument("--battery-data", type=Path)
    ap.add_argument("--app-figures", type=Path, help="application workspace of Figures 2 and 6")
    ap.add_argument(
        "--placeholder",
        action="append",
        default=[],
        help="extra ROOT=<name> replacement, e.g. a simulator build folder",
    )
    args = ap.parse_args(argv)
    home = Path.home()
    roots = [(ROOT, "<repo>"), (ROOT.parent, "<workspace>"), (home, "<home>")]
    if short_path(home):
        roots.append((Path(short_path(home)), "<home>"))
    if os.environ.get("LOCALAPPDATA"):
        roots.append((Path(os.environ["LOCALAPPDATA"]), "<LOCALAPPDATA>"))
    try:
        roots += [parse_placeholder(item) for item in args.placeholder]
        patterns = path_patterns(roots)
        user = os.environ.get("USERNAME") or os.environ.get("USER")
        args.output.mkdir(parents=True, exist_ok=True)
        made = []
        if args.runs:
            archive = args.output / "holoenergy_native_app_runs.zip"
            sources = [(p, p.name) for p in args.runs]
            made.append((archive, build(archive, sources, RUNS_README, patterns, user)))
        if args.battery_data:
            archive = args.output / "holoenergy_battery_validation_data.zip"
            sources = [(args.battery_data / "panasonic_18650pf", "panasonic_18650pf")]
            if (args.battery_data / "derived").is_dir():
                sources.append((args.battery_data / "derived", "derived"))
            series = ROOT / "experiments/battery_validation/results/timeseries"
            if series.is_dir():
                sources.append((series, "timeseries"))
            made.append((archive, build(archive, sources, BATTERY_README, patterns, user)))
        if args.app_figures:
            archive = args.output / "holoenergy_app_figures.zip"
            sources = [
                (args.app_figures / "projects", "projects"),
                (args.app_figures / "runs", "runs"),
            ]
            made.append((archive, build(archive, sources, APP_FIGURES_README, patterns, user)))
    except ArchiveError as exc:
        sys.exit(f"error: {exc}")
    sums = args.output / "SHA256SUMS"
    lines = sums.read_text(encoding="utf-8").splitlines() if sums.is_file() else []
    names = {archive.name for archive, _n in made}
    lines = [line for line in lines if line.split("  ", 1)[-1] not in names]
    lines += [f"{sha256(a.read_bytes())}  {a.name}" for a, _n in made]
    sums.write_text("\n".join(sorted(lines, key=lambda s: s.split("  ", 1)[-1])) + "\n")
    for archive, n in made:
        print(f"{archive.name}: {n} files, {archive.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
