"""HoloOcean package resolution, identity and launch (moved from ``tools/holoocean_backend``).

Pure Python except :func:`make_env`, which imports HoloOcean. The launch reproduces
``holoocean.make(scenario_cfg=...)`` (world ``pre_start_steps`` and bounds from the package
``config.json``) for a separately built executable, with a fresh ``uuid4`` per instance so
that shared-memory blocks and semaphores are never shared with another process.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import os
import subprocess
import uuid
from pathlib import Path

from .local_config import local_setting

PACKAGE_EXE = Path("Windows/Holodeck/Binaries/Win64/Holodeck.exe")
BUILD_MANIFEST = "holoenergy_build_manifest.json"
BINARY_ENV = "HOLOENERGY_HOLOOCEAN_BINARY"
BINARY_KEY = "holoocean_binary"  # key of holoenergy.local.json
# HoloOcean waits 100 s for a world to load; the large worlds (OpenWater, Dam) with the window
# shown take longer on this machine, so the runner allows this many seconds instead.
LOAD_TIMEOUT_S = 600


class BackendError(RuntimeError):
    """The simulator package cannot be used (missing, forbidden or busy)."""


FOREIGN_ROOT_PREFIX = "holoocean_patched_root"  # package roots of other projects


def _installed_package():
    local = os.environ.get("LOCALAPPDATA")
    return Path(local, "holoocean").resolve() if local else None


def check_allowed(executable):
    """Refuse the installed package and other projects' patched roots (isolation rules)."""
    path = Path(executable).resolve()
    installed = _installed_package()
    if installed is not None and (path == installed or installed in path.parents):
        raise BackendError(
            f"Refusing the installed HoloOcean package {path}; use a HoloEnergy package"
        )
    if any(part.name.lower().startswith(FOREIGN_ROOT_PREFIX) for part in path.parents):
        raise BackendError(f"Refusing {path}: it belongs to another project's package root")
    return path


def default_binary():
    """The configured package executable (environment variable, else holoenergy.local.json)."""
    try:
        configured = local_setting(BINARY_ENV, BINARY_KEY)
    except ValueError as exc:
        raise BackendError(str(exc)) from exc
    if not configured:
        raise BackendError(
            f"HoloOcean package executable not configured: set {BINARY_ENV} or "
            f"{BINARY_KEY} in holoenergy.local.json"
        )
    return Path(configured)


def resolve_binary(binary=None):
    """Return (executable, package_root, package_config_path) for a package executable."""
    configured = Path(binary) if binary is not None else default_binary()
    executable = configured if configured.suffix.lower() == ".exe" else Path(f"{configured}.exe")
    if not executable.is_file():
        raise BackendError(f"Native executable not found: {executable}")
    executable = check_allowed(executable)
    tail = tuple(p.lower() for p in executable.parts[-5:])
    if tail != tuple(p.lower() for p in PACKAGE_EXE.parts):
        raise BackendError(f"Expected <package>/{PACKAGE_EXE.as_posix()}, got {executable}")
    package_root = executable.parents[4]
    config = package_root / "config.json"
    if not config.is_file():
        raise BackendError(f"Package config not found next to the executable: {config}")
    return executable, package_root, config


def package_worlds(binary=None):
    """Worlds declared in the package ``config.json`` (name, bounds, pre_start_steps)."""
    _, _, config = resolve_binary(binary)
    data = json.loads(config.read_text(encoding="utf-8"))
    return [dict(w) for w in data.get("worlds", [])]


def file_hash(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def package_identity(binary=None):
    """Executable/package identity; reads the build manifest of separately built packages."""
    executable, package_root, config = resolve_binary(binary)
    manifest_path = package_root / BUILD_MANIFEST
    manifest = (
        json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else None
    )
    return {
        "binary_path": str(executable),
        "binary_sha256": file_hash(executable),
        "binary_size_bytes": executable.stat().st_size,
        "package_root": str(package_root),
        "package_config_sha256": file_hash(config),
        "build_manifest_sha256": file_hash(manifest_path) if manifest else None,
        "build_variant": manifest.get("variant") if manifest else "unknown (no build manifest)",
        "build_source_commit": (manifest or {}).get("holoocean_source", {}).get("commit"),
        "build_patch_sha256": (manifest or {}).get("patch", {}).get("sha256"),
    }


def holodeck_processes():
    """Running ``Holodeck.exe`` processes as [{pid, path}] (Windows; empty elsewhere)."""
    if os.name != "nt":
        return []
    command = (
        "Get-CimInstance Win32_Process -Filter \"Name='Holodeck.exe'\" | "
        "Select-Object ProcessId,ExecutablePath | ConvertTo-Json -Compress"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise BackendError(f"Cannot list Holodeck processes: {exc}") from exc
    if not out:
        return []
    items = json.loads(out)
    items = items if isinstance(items, list) else [items]
    return [{"pid": int(i["ProcessId"]), "path": i.get("ExecutablePath")} for i in items]


def instances_of(package_root, processes):
    """Processes started from ``package_root`` (another HoloEnergy instance on the package)."""
    root = str(Path(package_root).resolve()).lower().rstrip("\\/") + os.sep
    return [p for p in processes if p.get("path") and str(p["path"]).lower().startswith(root)]


@contextlib.contextmanager
def load_timeout(seconds):
    """Let HoloOcean's Windows launcher wait up to ``seconds`` for the world to load.

    The launcher imports ``win32event`` inside the function and waits on the loading semaphore
    with a fixed 100 s timeout; the module attribute is replaced only while the world starts
    (the runner is a process of its own, so nothing else is affected)."""
    try:
        import win32event
    except ImportError:  # not Windows: the posix launcher has no such timeout
        yield
        return
    original = win32event.WaitForSingleObject

    def wait(handle, milliseconds):
        if milliseconds != win32event.INFINITE:
            milliseconds = max(milliseconds, int(seconds * 1000))
        return original(handle, milliseconds)

    win32event.WaitForSingleObject = wait
    try:
        yield
    finally:
        win32event.WaitForSingleObject = original


def make_env(scenario, ticks_per_sec, binary=None, show_viewport=False, verbose=False):
    """Start ``binary`` exactly as ``holoocean.make`` would start it; fresh uuid4 per call."""
    from holoocean.environments import HoloOceanEnvironment

    executable, _, config_path = resolve_binary(binary)
    package_config = json.loads(config_path.read_text(encoding="utf-8"))
    worlds = [w for w in package_config["worlds"] if w["name"] == scenario["world"]]
    if len(worlds) != 1:
        raise BackendError(f"World {scenario['world']!r} not declared in {config_path}")
    world = worlds[0]
    scenario = copy.deepcopy(scenario)
    if "env_min" not in scenario and "env_min" in world:
        scenario["env_min"] = world["env_min"]
        scenario["env_max"] = world["env_max"]
    instance = str(uuid.uuid4())
    with load_timeout(LOAD_TIMEOUT_S):
        env = HoloOceanEnvironment(
            scenario=scenario,
            binary_path=str(executable)[: -len(".exe")],
            start_world=True,
            uuid=instance,
            gl_version=4,
            verbose=verbose,
            pre_start_steps=world["pre_start_steps"],
            show_viewport=show_viewport,
            ticks_per_sec=ticks_per_sec,
            frames_per_sec=False,
            copy_state=True,
        )
    return env, instance
