"""Find and configure a drag-corrected HoloOcean backend built by HoloOcean-Research-Patches.

The installer of https://github.com/AndreaBedei1/HoloOcean-Research-Patches writes an isolated
installation with a ``provenance.json`` receipt, a ``runtime/`` package and a ``.venv``. This
module finds such installations, accepts those whose receipt records a drag-corrected profile
(drag patch hash and patched source tree), and writes their interpreter and executable to
``holoenergy.local.json``. A receipt is not a measurement: nothing here starts HoloOcean, and
``holoenergy check-backend`` must still report PASS on the new executable.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from .backend import BINARY_ENV, BackendError, check_allowed, resolve_binary
from .launcher import PYTHON_ENV
from .local_config import REPO_ROOT, local_config_path

RECEIPT = "provenance.json"
UPSTREAM_VERSION = "2.3.0"
UPSTREAM_COMMIT = "49e70552dfd97273b7dfbe755fbe65d7738b24b7"
# SHA-256 of patches/holoocean-2.3-drag-units.patch (and of drag-units.patch upstream).
DRAG_PATCH_SHA256 = "00f1b30383f4f40544a44c8660b84c4ade31c25bf6409b0d662a21728ab488fa"
# Git tree of upstream v2.3.0 after each drag-corrected profile (HoloOcean-Research-Patches,
# docs/historical-provenance.json and docs/VALIDATION.md).
PATCHED_TREES = {
    "drag": "2c86274c85a4bbd956313d8ac3f9328e334d7707",
    "sonar-drag": "19bfdeeccba97e63d4b0359d81973993547db27b",
}
# holo_desert 1.2.0: commit of release tag v1.2.0 of HoloWithDesertCommunications
# (archived at Zenodo, doi:10.5281/zenodo.25526110), pinned.
DESERT_PACKAGE = (
    "holoocean-desert @ git+https://github.com/AndreaBedei1/HoloWithDesertCommunications.git"
    "@10268fc2da5f63015b81915fd2afb813bf686bb7"
)


class SetupError(ValueError):
    """An installation that HoloEnergy cannot use, with the reason."""


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _inside(path, root):
    return path.resolve().is_relative_to(root.resolve())


def _receipt(folder):
    receipt = folder / RECEIPT
    try:
        data = json.loads(receipt.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SetupError(f"{receipt}: not an installation receipt ({exc})") from exc
    if not isinstance(data, dict) or data.get("status") != "installed":
        raise SetupError(f"{folder}: installation is not complete")
    return data


def read_installation(folder, *, verify_hash=True):
    """Interpreter, executable and identity of one installation, or ``SetupError``."""
    folder = Path(folder)
    data = _receipt(folder)
    if (data.get("upstream_version"), data.get("upstream_commit")) != (
        UPSTREAM_VERSION,
        UPSTREAM_COMMIT,
    ):
        raise SetupError(f"{folder}: not HoloOcean {UPSTREAM_VERSION} at the pinned commit")
    profile = data.get("profile")
    listed = data.get("patches")
    patches = (
        {p.get("id"): p.get("sha256") for p in listed if isinstance(p, dict)}
        if isinstance(listed, list)
        else {}
    )
    if profile not in PATCHED_TREES or patches.get("drag-units") != DRAG_PATCH_SHA256:
        raise SetupError(
            f"{folder}: profile {profile!r} has no drag correction; "
            "install the 'drag' or 'sonar-drag' profile"
        )
    if data.get("patched_git_tree") != PATCHED_TREES[profile]:
        raise SetupError(f"{folder}: patched source tree is not the one of profile {profile!r}")
    paths = {}
    for key in ("executable", "python_executable"):
        value = data.get(key)
        path = folder / value if isinstance(value, str) and value else None
        if path is None or not _inside(path, folder):
            raise SetupError(f"{folder}: {key} is outside the installation")
        if not path.is_file():
            raise SetupError(f"{folder}: {key} is missing")
        paths[key] = path.resolve()
    if verify_hash and _sha256(paths["executable"]) != data.get("executable_sha256"):
        raise SetupError(f"{folder}: executable hash differs from the receipt")
    return {
        "folder": str(folder.resolve()),
        "profile": profile,
        "patch_repository_version": data.get("patch_repository_version"),
        "python": str(paths["python_executable"]),
        "binary": str(paths["executable"]),
        "executable_sha256": data.get("executable_sha256"),
    }


def default_search_roots():
    """Folders searched when no installation is named: next to the checkout, and home."""
    return [REPO_ROOT.parent, Path.home()]


def find_installations(roots=None):
    """``(usable, rejected)``: installations in ``roots`` and their direct subfolders."""
    usable, rejected, seen = [], [], set()
    for root in roots or default_search_roots():
        root = Path(root)
        try:
            children = sorted(root.iterdir())
        except OSError:
            continue
        for folder in [root, *children]:
            try:
                if not (folder / RECEIPT).is_file():
                    continue
                key = folder.resolve()
            except OSError:
                continue
            if key in seen:
                continue
            seen.add(key)
            try:
                usable.append(read_installation(folder, verify_hash=False))
            except SetupError as exc:
                rejected.append({"folder": str(key), "reason": str(exc)})
    return usable, rejected


def _read_local_config(path):
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:  # includes UnicodeDecodeError (e.g. a UTF-16 file)
        raise SetupError(f"{path} is not readable UTF-8 JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise SetupError(f"{path} must hold a JSON object")
    return data


def write_local_config(python, binary, path=None):
    """Set the two backend paths in ``holoenergy.local.json``, keeping any other key.

    A previous file whose paths differ is kept as ``holoenergy.local.json.bak``; the new file
    replaces the old one in a single rename.
    """
    path = Path(path) if path is not None else local_config_path()
    data = _read_local_config(path)
    updated = {**data, "holoocean_python": str(python), "holoocean_binary": str(binary)}
    if data and data != updated:
        path.with_name(path.name + ".bak").write_text(
            json.dumps(data, indent=2) + "\n", encoding="utf-8"
        )
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return path


def _python_version(python):
    out = subprocess.run(
        [python, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return tuple(int(x) for x in out.split("."))


def prepare_python(python, *, desert=False, run=subprocess.run):
    """Install this checkout (editable, with its dependencies) and optionally holo_desert into
    the installation's own Python. Returns the commands run."""
    if not (REPO_ROOT / "pyproject.toml").is_file():
        raise SetupError("HoloEnergy is not a source checkout: install it into the backend Python")
    if desert and _python_version(python) >= (3, 13):
        raise SetupError(
            "holo_desert supports Python 3.10-3.12: build the backend with Python 3.12"
        )
    commands = [[python, "-m", "pip", "install", "-e", str(REPO_ROOT)]]
    if desert:
        commands.append([python, "-m", "pip", "install", DESERT_PACKAGE])
    # Only the backend's own environment: no inherited PYTHONPATH/PYTHONHOME.
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    for command in commands:
        run(command, check=True, env=env)
    return commands


def overriding_environment(found):
    """Environment variables that would take precedence over the written file."""
    wanted = {PYTHON_ENV: found["python"], BINARY_ENV: found["binary"]}
    return {
        name: os.environ[name]
        for name, value in wanted.items()
        if os.environ.get(name) and Path(os.environ[name]).resolve() != Path(value).resolve()
    }


def setup(folder=None, *, roots=None, install=True, desert=False, config_path=None):
    """Choose an installation, check it, prepare its Python and write the local config."""
    if folder is None:
        usable, rejected = find_installations(roots)
        if len(usable) != 1:
            found = "\n".join(f"  {u['folder']} ({u['profile']})" for u in usable) or "  none"
            skipped = "".join(f"\n  skipped {r['folder']}: {r['reason']}" for r in rejected)
            raise SetupError(
                f"expected one drag-corrected installation, found {len(usable)}:\n{found}"
                f"{skipped}\nname it: holoenergy setup-backend <installation folder>"
            )
        folder = usable[0]["folder"]
    found = read_installation(folder)
    check_allowed(found["binary"])
    resolve_binary(found["binary"])  # the layout the native runner expects
    config = Path(config_path) if config_path is not None else local_config_path()
    _read_local_config(config)  # refuse an unreadable file before changing anything
    commands = prepare_python(found["python"], desert=desert) if install else []
    written = write_local_config(found["python"], found["binary"], config)
    return {
        **found,
        "config": str(written),
        "commands": [" ".join(c) for c in commands],
        "overridden_by": overriding_environment(found),
    }


def _quoted(path):
    return "'" + str(path).replace("'", "''") + "'"  # PowerShell literal string


def main(args):
    try:
        result = setup(
            args.installation,
            roots=args.search or None,
            install=not args.no_install,
            desert=args.with_desert,
        )
    except (SetupError, BackendError, OSError, subprocess.CalledProcessError) as exc:
        print(f"setup-backend: {exc}", file=sys.stderr)
        return 1
    print(f"Backend: {result['folder']} (profile {result['profile']})")
    print(f"Wrote {result['config']}")
    for name, value in result["overridden_by"].items():
        print(
            f"warning: {name}={value} is set and takes precedence over the file; "
            f"remove it (Remove-Item Env:{name}) to use this backend",
            file=sys.stderr,
        )
    print(
        "Check it once (starts HoloOcean off-screen; must report PASS):\n"
        f"  & {_quoted(result['python'])} -m holoenergy.cli check-backend"
    )
    return 0
