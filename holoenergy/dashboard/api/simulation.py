"""HoloOcean session: the seam to ``holoenergy.native``.

:class:`SimulationManager` builds the job :func:`holoenergy.native.launcher.prepare_job` reads
(mode ``automatic``/``manual``, scenario, agent, robot, mission plan, environment, telemetry
port, label, project id) and calls ``factory(settings).start(job)``; the handle has ``run_id``,
``status()``, ``send(command)`` and ``stop()``. Commands: ``{"type": "manual", "axes":
{surge, sway, heave, yaw}}``, ``{"type": "state", "component", "state"}``, ``{"type": "stop"}``.
The factory is injectable (tests use a fake); without ``holoenergy.native`` the HoloOcean
actions report that the runner is missing.

HoloOcean never opens its own window from the application (``show_viewport`` false). Runs
started from the application (``viewport=True``, the default) are paced to the wall clock
(``realtime``) and carry the live view (``live_view``): HoloOcean's viewport is captured with
the window hidden and :meth:`SimulationManager.frame` serves the latest image to the
Simulation page, next to the battery and the route. The physics stays at the scenario's 100
ticks per second (pacing only waits, it never changes the step); the capture is host-side and
adds no vehicle load. ``viewport=False`` gives the library default of an automatic run (no
live view, as fast as possible; the benchmark runner uses it). Manual piloting always has the
live view.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
from pathlib import Path

from ...native.live_view import FRAME_FILE
from . import missions, scenarios
from .errors import SAFE_NAME, error, plain, require_text
from .projects import equipment_states

AXES = ("surge", "sway", "heave", "yaw")
MAX_COMMANDS_PER_S = 60
FINAL = ("completed", "stopped", "failed")
NATIVE_MODE = {"auto": "automatic", "manual": "manual"}
STOP_GRACE_S = 90.0  # longer than the launcher's own 60 s stop timeout
REPORT_WAIT_S = 30.0
RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")  # launcher run ids: no dots, no separators
MAX_FRAME_BYTES = 4_000_000


def default_launcher_factory():
    """``settings -> launcher`` for the installed native package, or ``None``."""
    try:
        from ...native.launcher import LauncherSettings, NativeLauncher
    except ImportError:
        return None

    def make(settings):
        return NativeLauncher(LauncherSettings(runs_dir=str(settings["runs_dir"])))

    return make


class SimulationManager:
    """At most one HoloOcean session at a time (isolation rule)."""

    def __init__(self, runs_dir, telemetry_port, launcher_factory=None, settings=None):
        self.runs_dir = Path(runs_dir)
        self.telemetry_port = telemetry_port
        self.factory = (
            launcher_factory if launcher_factory is not None else default_launcher_factory()
        )
        self.settings = {"runs_dir": self.runs_dir, **(settings or {})}
        self.lock = threading.Lock()
        self.session = None
        self.sent = []  # recent manual command times (rate limit)

    @property
    def available(self):
        return self.factory is not None

    def _require(self):
        if self.factory is None:
            raise error(
                503,
                "The HoloOcean runner is not installed in this build.",
                "Install holoenergy.native (and HoloOcean) to run missions.",
                "holoenergy.native.launcher not importable",
            )

    def build_job(self, project, mode, label=None, viewport=True):
        """Native job of the project (``communications`` only when activity is on and the
        robot still has the chosen modem: settings of a removed modem never reach a run)."""
        mission = project["mission"]
        scenario = mission.get("scenario")
        if not scenario:
            raise error(
                409, "The mission has no HoloOcean scenario.", "Create or import one in Mission."
            )
        suffix = "manual" if mode == "manual" else "auto"
        text = label or f"{mission['name']}-{suffix}"
        # The launcher accepts letters, digits, '-' and '_' in labels (no dots).
        run_label = SAFE_NAME.sub("-", require_text(text, "Run label", max_length=60)).replace(
            ".", "-"
        )
        plan = missions.native_plan(mission)
        job = {
            "mode": NATIVE_MODE[mode],
            "scenario": without_sonar(scenarios.export_scenario(scenario)),
            "agent_name": scenario.get("agent_name"),
            "robot": project["robot"]["document"],
            "telemetry_port": self.telemetry_port,
            "label": run_label,
            "project_id": project["id"],
            "show_viewport": False,
            "realtime": True if mode == "manual" else viewport,
            "live_view": True if mode == "manual" else viewport,
        }
        comms = communications_job(project, mode)
        if comms is not None:
            job["communications"] = comms
        if mode == "auto":
            job["mission"] = plan
        else:
            if plan["environment"]:
                job["environment"] = plan["environment"]
            manual = (project.get("simulation") or {}).get("manual") or {}
            if manual.get("dead_zone") is not None:
                job["manual_options"] = {"dead_zone": manual["dead_zone"]}
        return job

    def validate(self, project):
        """Check of the automatic job by the native launcher (no process started):
        ``None`` when it passes or cannot be checked here, else the refusal text."""
        if self.factory is None or not project["mission"].get("scenario"):
            return None
        launcher = self.factory(self.settings)
        if not hasattr(launcher, "validate"):
            return None
        try:
            launcher.validate(self.build_job(project, "auto"))
        except Exception as exc:  # noqa: BLE001 - JobError and its causes, reported verbatim
            return str(exc) or type(exc).__name__
        return None

    def _refresh(self, session):
        """Session state from the handle (never trusted from the cache alone)."""
        try:
            detail = session["handle"].status() or {}
        except Exception as exc:  # noqa: BLE001
            detail = {"state": "failed", "last_error": type(exc).__name__}
        state = detail.get("state") or session["state"]
        if session["state"] == "stopping" and state not in FINAL:
            if time.monotonic() - session.get("stop_requested", time.monotonic()) > STOP_GRACE_S:
                kill = getattr(session["handle"], "kill", None)  # the runner ignored the stop
                if callable(kill):
                    try:
                        kill()
                    except Exception:  # noqa: BLE001 - reported below as a failed stop
                        pass
                detail = {**detail, "last_error": "the runner did not stop in time"}
                state = "failed"
            else:
                state = "stopping"
        session["state"] = state
        session["detail"] = detail
        if state in FINAL and session["saved"] is None:
            session["saved"] = index_native_run(self.runs_dir, session, detail)
            if session["saved"] is not None:
                remove_frame_files(self.runs_dir, session.get("run_id"))
        return state, detail

    def start(self, project, mode, label=None, viewport=True):
        self._require()
        if not isinstance(mode, str) or mode not in NATIVE_MODE:
            raise error(
                400, "Choose the automatic mission or manual piloting.", None, repr(mode)[:40]
            )
        if not isinstance(viewport, bool):
            raise error(422, "Watching HoloOcean live is on or off.", None, repr(viewport)[:40])
        job = self.build_job(project, mode, label, viewport)
        with self.lock:
            if self.session is not None:
                if self.session.get("handle") is None:
                    raise error(409, "A HoloOcean session is starting.", "Wait a moment.")
                state, _ = self._refresh(self.session)
                if state not in FINAL:
                    raise error(409, "A HoloOcean session is already running.", "Stop it first.")
            self.runs_dir.mkdir(parents=True, exist_ok=True)
            placeholder = {"state": "starting", "handle": None}
            self.session = placeholder  # reserves the slot; the start runs outside the lock
        try:
            handle = self.factory(self.settings).start(job)
        except Exception as exc:  # noqa: BLE001 - JobError etc., shown to the user
            with self.lock:
                if self.session is placeholder:
                    self.session = None
            raise error(
                422 if type(exc).__name__ == "JobError" else 502,
                "HoloOcean could not be started.",
                str(exc)[:300] or "Check the HoloOcean installation.",
                type(exc).__name__,
            ) from exc
        with self.lock:
            self.session = {
                "state": "starting",
                "mode": mode,
                "job": job,
                "handle": handle,
                "run_id": getattr(handle, "run_id", None),
                "started": time.monotonic(),
                "saved": None,
                "states": equipment_states(project),
                # The configuration this run used: Results and the stage rail tell a run of the
                # current configuration from one made before the last change.
                "project_revision": int(project.get("revision") or 0),
            }
        return self.status()

    def status(self):
        with self.lock:
            session = self.session
            if session is None:
                return {"state": "idle", "available": self.available}
            if session.get("handle") is None:
                return {"state": "starting", "available": self.available, "saved": None}
            state, detail = self._refresh(session)
            keys = (
                "phase",
                "sim_time_s",
                "manual_status",
                "last_error",
                "partial",
                "outcome",
                "killed",
            )
            return plain(
                {
                    "state": state,
                    "available": self.available,
                    "mode": session["mode"],
                    "live_view": bool(session["job"].get("live_view")),
                    "project_revision": session.get("project_revision"),
                    "run_id": session["run_id"],
                    "project_id": session["job"]["project_id"],
                    "elapsed_s": round(time.monotonic() - session["started"], 1),
                    "detail": {k: detail.get(k) for k in keys},
                    "saved": session["saved"],
                }
            )

    def frame(self):
        """``(jpeg bytes, frame id)`` of the latest live-view image of the current session, or
        ``None`` (no session, no live view, or no image yet). The path comes from the session's
        own run id, never from the request."""
        with self.lock:
            session = self.session
            run_id = session.get("run_id") if session else None
            live = bool(session and (session.get("job") or {}).get("live_view"))
            live = live and session.get("state") not in FINAL  # the page keeps the last image
        if not live or not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            return None
        path = self.runs_dir / run_id / FRAME_FILE
        try:
            stamp = path.stat().st_mtime_ns
            data = path.read_bytes()
        except OSError:  # not written yet, or being replaced by the runner right now
            return None
        if not data.startswith(b"\xff\xd8") or len(data) > MAX_FRAME_BYTES:
            return None
        return data, str(stamp)

    def command(self, body):
        with self.lock:
            session = self.session
            if session is None or session.get("handle") is None:
                raise error(409, "No HoloOcean session is running.", "Start a run first.")
            state, _ = self._refresh(session)
            if state not in ("running", "starting"):
                raise error(409, "No HoloOcean session is running.", "Start a run first.")
            now = time.monotonic()
            self.sent = [t for t in self.sent if now - t < 1.0]
            if len(self.sent) >= MAX_COMMANDS_PER_S and body.get("type") != "stop":
                raise error(
                    429,
                    "Too many commands.",
                    f"Send at most {MAX_COMMANDS_PER_S} commands per second.",
                )
            self.sent.append(now)
            command = validate_command(body, session)
            try:
                session["handle"].send(command)
            except RuntimeError as exc:
                raise error(409, "The command was not delivered.", str(exc)[:200]) from exc
        return {"sent": command}

    def stop(self):
        """Stop and save: the runner writes a partial run; waiting happens in the background
        and a runner that ignores the stop is killed after a grace period."""
        with self.lock:
            session = self.session
            if session is None or session.get("handle") is None:
                raise error(409, "No HoloOcean session is running.", None)
            state, _ = self._refresh(session)
            if state not in ("running", "starting"):
                raise error(409, "No HoloOcean session is running.", None)
            handle = session["handle"]
            session["state"] = "stopping"
            session["stop_requested"] = time.monotonic()
        try:
            handle.send({"type": "stop"})
        except Exception:  # noqa: BLE001 - handle.stop below still ends the run
            pass

        def stop_quietly():
            try:
                handle.stop()
            except Exception:  # noqa: BLE001 - status() reports the outcome
                pass

        threading.Thread(target=stop_quietly, daemon=True).start()
        return self.status()


def _axis(value, axis):
    """A finite number in [-1, 1] (clipped); huge integers, strings and NaN are refused."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise error(422, f"Axis {axis} must be a number between -1 and 1.")
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError) as exc:
        raise error(422, f"Axis {axis} must be a number between -1 and 1.") from exc
    if not math.isfinite(number):
        raise error(422, f"Axis {axis} must be a number between -1 and 1.")
    return max(-1.0, min(1.0, number))


def validate_command(body, session):
    """Only the command keys the runner accepts, each checked here first."""
    kind = body.get("type")
    if kind == "manual":
        if session["mode"] != "manual":
            raise error(409, "Manual commands are only accepted in manual piloting.")
        axes = body.get("axes")
        if not isinstance(axes, dict):
            raise error(422, "A manual command needs an 'axes' object.")
        return {"type": "manual", "axes": {a: _axis(axes.get(a, 0.0), a) for a in AXES}}
    if kind == "state":
        component, state = body.get("component"), body.get("state")
        if not isinstance(component, str) or not isinstance(state, str):
            raise error(422, "A state command names a device and a state.")
        if len(component) > 64 or len(state) > 40:
            raise error(422, "Device or state name too long.")
        allowed = session.get("states") or {}
        if component not in allowed:
            raise error(422, f"Unknown device {component!r}.", None)
        if state not in allowed[component]:
            raise error(422, f"{component} has no state {state!r}.", "Choose a listed state.")
        return {"type": "state", "component": component, "state": state}
    if kind == "stop":
        return {"type": "stop"}
    raise error(400, "Unknown command.", None, repr(kind)[:40])


def communications_job(project, mode):
    """The job's ``communications`` block, or ``None`` (activity off, or no modem installed).

    Validated again here against the robot as it is now (a removed modem, a medium that
    changed): an invalid block is refused with the reason, never silently dropped."""
    from ...native.comms import CommsError, validate_comms
    from .projects import modem_names as installed

    comms = project["mission"].get("communications") or {}
    robot = project["robot"]["document"]
    if not comms.get("enabled") or comms.get("modem") not in installed(project):
        return None
    if mode == "manual":
        phases = ["manual"]
        active = ["manual"] if comms.get("during_piloting", True) else []
    else:
        phases = [p["name"] for p in project["mission"]["phases"]]
        active = [p for p in comms.get("active_phases") or [] if p in phases]
    block = {
        "enabled": True,
        "modem": comms["modem"],
        "port": comms.get("port"),
        "destination_m": comms.get("destination_m"),
        "message_bytes": comms.get("message_bytes"),
        "interval_s": comms.get("interval_s"),
        "active_phases": active,
        "mac": comms.get("mac"),
        "ack": bool(comms.get("ack")),
    }
    block = {k: v for k, v in block.items() if v is not None}
    start = ((project["mission"].get("scenario") or {}).get("location")) or None
    try:
        validate_comms(block, robot, phases, start)
    except CommsError as exc:
        raise error(
            422, f"Communications: {exc}", "Change it in Mission → Communications."
        ) from exc
    return block


def desert_engine(port, host="127.0.0.1", timeout_s=1.5):
    """``{"ok": bool, "detail": str}``: whether a DESERT engine answers HEALTH on ``port``.

    Read-only probe (holo_desert's own health command); nothing is started or stopped."""
    import socket

    try:
        with socket.create_connection((host, int(port)), timeout=timeout_s) as conn:
            conn.settimeout(timeout_s)
            conn.sendall(b"HEALTH\n")
            reply = conn.recv(4096).decode("utf-8", "replace").strip()
    except OSError as exc:
        return {"ok": False, "detail": f"no DESERT engine answers on {host}:{port} ({exc})"}
    try:
        data = json.loads(reply.splitlines()[0])
    except (ValueError, IndexError):
        return {"ok": False, "detail": f"{host}:{port} answers but is not a DESERT engine"}
    if data.get("event") != "health":
        return {"ok": False, "detail": f"{host}:{port} answers but is not a DESERT engine"}
    return {"ok": True, "detail": f"DESERT {data.get('release', '')} on {host}:{port}".strip()}


def remove_frame_files(runs_dir, run_id):
    """Live-view files a runner could not remove (killed, or the file was being read when it
    closed): a saved run keeps no preview image."""
    if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
        return
    for name in (FRAME_FILE, FRAME_FILE + ".tmp"):
        try:
            (Path(runs_dir) / run_id / name).unlink(missing_ok=True)
        except OSError:
            pass


def without_sonar(document):
    """The scenario sent to HoloOcean: sonar sensors removed (isolation rule)."""
    document = json.loads(json.dumps(document))
    for agent in document.get("agents") or []:
        if isinstance(agent, dict) and isinstance(agent.get("sensors"), list):
            agent["sensors"] = [
                s for s in agent["sensors"] if "Sonar" not in str((s or {}).get("sensor_type", ""))
            ]
    return document


def index_native_run(runs_dir, session, detail):
    """Add project id and source to the report the runner saved (partial when stopped).
    Returns ``None`` (retry at the next status) while the report is not on disk yet."""
    import os

    run_id = session["run_id"]
    target = Path(runs_dir) / f"{run_id}.json" if run_id else None
    if target is None or not target.is_file():
        first = session.setdefault("final_seen", time.monotonic())
        if time.monotonic() - first < REPORT_WAIT_S:
            return None
        message = detail.get("last_error") or "The runner saved no report."
        return {"run_id": run_id, "file": None, "message": message}
    try:
        report = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return (
            None
            if time.monotonic() - session.setdefault("final_seen", time.monotonic()) < REPORT_WAIT_S
            else {"run_id": run_id, "file": None, "message": "The runner's report is not readable."}
        )
    if not isinstance(report, dict):
        return {"run_id": run_id, "file": None, "message": "The runner's report is not a report."}
    report.setdefault("project_id", session["job"]["project_id"])
    report.setdefault("project_revision", session.get("project_revision"))
    report.setdefault("label", session["job"]["label"])
    report["source"] = "native"
    report["completed"] = not report.get("partial", detail.get("state") != "completed")
    temporary = target.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(plain(report), default=str, allow_nan=False), encoding="utf-8")
    os.replace(temporary, target)
    return {"run_id": run_id, "file": target.name, "partial": not report["completed"]}
