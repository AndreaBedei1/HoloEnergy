"""Start native HoloOcean runs from the web application (or any Python caller).

Usage::

    launcher = NativeLauncher(LauncherSettings(runs_dir="runs"))
    handle = launcher.start({"mode": "automatic",
                             "scenario_build": {"world": "SimpleUnderwater"},
                             "robot": {"profile": "package:vehicles/bluerov2_heavy_holoocean.yaml"},
                             "telemetry_port": 8766})
    handle.status()        # {"state": "running", "sim_time_s": 12.3, "phase": "transit", ...}
    handle.send({"type": "state", "component": "light_1", "state": "ACTIVE"})
    handle.stop()          # saved as a partial run

The job is validated (:mod:`.jobs`) before any process starts; every failure of ``start``
is a :class:`JobError`. The runner lives in its own Job Object (Windows) / session (POSIX)
held by the launcher, gets heartbeats every second and stops itself if they stop. A lock file
enforces one HoloEnergy HoloOcean run per machine across processes.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .control import StatusReceiver, new_token
from .handle import NativeHandle
from .jobs import JOB_KEYS, MODES, JobError, label, prepare_job
from .local_config import local_setting
from .procs import InstanceLock, ProcessGroup, popen_options

__all__ = ["JOB_KEYS", "MODES", "JobError", "LauncherSettings", "NativeHandle", "NativeLauncher"]

PYTHON_ENV = "HOLOENERGY_HOLOOCEAN_PYTHON"
TOKEN_ENV = "HOLOENERGY_NATIVE_TOKEN"
PYTHON_KEY = "holoocean_python"  # key of holoenergy.local.json
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LOCK = Path(tempfile.gettempdir()) / "holoenergy-native.lock"


@dataclass(frozen=True)
class LauncherSettings:
    holoocean_python: str | None = None
    binary: str | None = None
    runs_dir: str = str(REPO_ROOT / "runs")
    startup_timeout_s: float = 180.0
    runner_module: str = "holoenergy.native.runner"
    check_instances: bool = True
    heartbeat_timeout_s: float = 15.0
    lock_path: str | None = None

    def python(self):
        try:
            configured = self.holoocean_python or local_setting(PYTHON_ENV, PYTHON_KEY)
        except ValueError as exc:
            raise JobError(str(exc)) from exc
        if not configured:
            raise JobError(
                f"HoloOcean Python interpreter not configured: set {PYTHON_ENV}, "
                f"{PYTHON_KEY} in holoenergy.local.json or LauncherSettings.holoocean_python."
            )
        path = Path(configured)
        if not path.is_file():
            raise JobError(
                f"HoloOcean Python interpreter not found: {path}. Set {PYTHON_ENV} or "
                "LauncherSettings.holoocean_python."
            )
        return path


def _refuse_busy_package(binary):
    """One HoloEnergy HoloOcean instance per package; other projects' processes untouched."""
    from .backend import BackendError, holodeck_processes, instances_of, resolve_binary

    try:
        _, root, _ = resolve_binary(binary)
        busy = instances_of(root, holodeck_processes())
    except BackendError as exc:
        raise JobError(str(exc)) from exc
    if busy:
        raise JobError(
            f"A HoloOcean instance already runs from {root} (PIDs {[p['pid'] for p in busy]})"
        )


class NativeLauncher:
    """Spawns ``<holoocean python> -m holoenergy.native.runner <job.json>``; one run at a time."""

    _active = None
    _lock = threading.Lock()

    def __init__(self, settings=None):
        self.settings = settings or LauncherSettings()

    @staticmethod
    def new_run_id(text):
        stamp = time.strftime("%Y%m%d-%H%M%S")
        return f"{stamp}-{secrets.token_hex(3)}-native-{label(text)}"

    def validate(self, job):
        """Offline validation; returns the prepared scenario, compatibility, plan and states."""
        document, prepared = prepare_job(job, self.settings, "validation")
        return {
            "scenario": document["scenario"],
            "scenario_notes": prepared["scenario_notes"],
            "compatibility": prepared["compatibility"],
            "plan": prepared["plan"],
            "component_states": prepared["allowed_states"],
            "max_duration_s": document["max_duration_s"],
        }

    def start(self, job):
        with NativeLauncher._lock:
            active = NativeLauncher._active
            if active is not None and active.running:
                raise JobError(f"run {active.run_id} is still running; one HoloOcean run at a time")
            if active is not None:
                active._release()
            python = self.settings.python()
            raw = job.get("label") if isinstance(job, dict) else None
            document, _ = prepare_job(
                job, self.settings, self.new_run_id(raw if isinstance(raw, str) else None)
            )
            if self.settings.check_instances:
                _refuse_busy_package(document["binary"])
            lock = InstanceLock(self.settings.lock_path or DEFAULT_LOCK)
            if not lock.acquire({"run_id": document["run_id"]}):
                raise JobError(f"another HoloEnergy native run holds {lock.path}: {lock.owner()}")
            try:
                handle = self._spawn(python, document, lock)
            except Exception:
                lock.release()
                raise
            NativeLauncher._active = handle
            return handle

    def _environment(self, token):
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(p for p in (str(REPO_ROOT), env.get("PYTHONPATH")) if p)
        env[TOKEN_ENV] = token  # removed from the runner's environment before Holodeck starts
        env["PYTHONUNBUFFERED"] = "1"
        return env

    def _spawn(self, python, document, lock):
        token = new_token()
        receiver = StatusReceiver(token)
        document = {
            **document,
            "status_port": receiver.port,
            "heartbeat_timeout_s": self.settings.heartbeat_timeout_s,
        }
        run_dir = Path(document["runs_dir"]) / document["run_id"]
        log_path = run_dir / "runner.log"
        try:
            run_dir.mkdir(parents=True, exist_ok=True)
            job_path = run_dir / "job.json"
            job_path.write_text(json.dumps(document, indent=2), encoding="utf-8")
            with log_path.open("w", encoding="utf-8") as log:
                process = subprocess.Popen(
                    [str(python), "-m", self.settings.runner_module, str(job_path)],
                    cwd=str(run_dir),
                    env=self._environment(token),
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    **popen_options(),
                )
        except OSError as exc:
            receiver.close()
            raise JobError(f"cannot start the runner: {exc}") from exc
        try:
            group = ProcessGroup(process)
        except OSError as exc:
            process.kill()
            receiver.close()
            raise JobError(f"cannot contain the runner process: {exc}") from exc
        return NativeHandle(process, group, document, token, receiver, log_path, lock=lock,
                            startup_timeout_s=self.settings.startup_timeout_s)  # fmt: skip
