"""Native HoloOcean runner process: ``python -m holoenergy.native.runner <job.json>``.

Started by :class:`holoenergy.native.launcher.NativeLauncher` with the HoloOcean interpreter.
The per-job token arrives in the environment variable ``HOLOENERGY_NATIVE_TOKEN`` (never in
the job file) and is removed from the environment before HoloOcean starts. One HoloOcean
instance per runner: fresh uuid4, the HoloEnergy package (never the installed one), closed in
``finally``. ``native.json`` is written for every outcome (also on stop during startup and on
failures, including failures while writing the report); stopped and failed runs are
``partial: true``.

Communication hook: ``run_job(job, token, hooks=[...])`` accepts objects with optional
``on_start(env, job)`` (e.g. ``env.attach(DesertEnergyAdapter(...))`` from
:mod:`holoenergy.integrations.desert`), ``on_tick(state, sim_time_s)`` and ``on_close()``.
No hook is started from a job file, except the built-in live view: ``live_view: true`` adds
HoloOcean's viewport capture to the scenario and a :class:`~.live_view.LiveViewWriter` hook that
keeps the latest frame in the run folder for the dashboard.
"""

from __future__ import annotations

import json
import os
import platform
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

from .comms import DesertHook, scheduled_plan
from .control import ControlServer, Sender, fit_status
from .coupling import component_states, control_contract, native_energy_config
from .live_view import RENDER_QUALITY, LiveViewWriter, with_live_view
from .outputs import RunWriter, mission_mapping, plain, write_json
from .plan import validate_plan
from .scenario import prepare_for_energy
from .session import NativeSession, NativeTelemetry

TOKEN_ENV = "HOLOENERGY_NATIVE_TOKEN"
# Per phase in the report's ``route``: where the plan sent the vehicle and where it was.
ROUTE_LOG_KEYS = (
    "name",
    "objective",
    "outcome",
    "start_s",
    "end_s",
    "target_m",
    "entry_position_m",
    "end_position_m",
    "end_error_m",
)


class StoppedDuringStartup(Exception):
    """A stop command arrived before the simulation started."""


def prepare(job):
    """Scenario, energy configuration, contract and plan exactly as the run uses them."""
    scenario, notes, keys = prepare_for_energy(
        job["scenario"], job.get("agent_name"), allow_cameras=job.get("allow_cameras", False)
    )
    if job.get("live_view"):
        scenario = with_live_view(scenario)
        notes = notes + [
            "added ViewportCapture 'LiveView' (live view on the Simulation page; host-side "
            "capture, not vehicle hardware)"
        ]
    agent = scenario["agents"][0]
    robot, plan_doc = job["robot"], job["plan"]
    comms = job.get("communications")
    if comms:
        # One charge at a time: OFF (0 W) in the active phases, where DESERT's events are
        # charged; the plan's own modem states everywhere else.
        initial = (job.get("initial_component_states") or {}).get(comms["modem"])
        plan_doc = scheduled_plan(plan_doc, comms, initial or comms["profile"].get("initial_state"))
        notes = notes + [
            f"modem {comms['modem']} charged from DESERT PHY events ({comms['medium']}, port "
            f"{comms['port']}) in phases {comms['active_phases']}; its own scheduled state "
            "elsewhere"
        ]
    config, compat = native_energy_config(robot, agent, scenario["ticks_per_sec"])
    allowed = component_states(config)
    plan = validate_plan(plan_doc, allowed)
    return {
        "scenario": scenario,
        "scenario_notes": notes,
        "sensor_keys": keys,
        "agent": agent,
        "config": config,
        "compatibility": compat,
        "contract": control_contract(config),
        "allowed_states": allowed,
        "plan": plan,
    }


class HoloOceanBackend:
    """The real backend: package checks and a HoloOcean process (replaceable in tests)."""

    @staticmethod
    def preflight(binary):
        from .backend import holodeck_processes, instances_of, package_identity, resolve_binary

        executable, package_root, _ = resolve_binary(binary)
        processes = holodeck_processes()
        busy = instances_of(package_root, processes)
        if busy:
            raise RuntimeError(
                f"Another HoloOcean instance runs from {package_root} (PIDs "
                f"{[p['pid'] for p in busy]}); HoloEnergy runs one instance at a time"
            )
        return {
            "identity": package_identity(executable),
            "other_holodeck_processes": [p["pid"] for p in processes],
        }

    @staticmethod
    def make_env(scenario, binary, show_viewport):
        from .backend import make_env

        return make_env(scenario, scenario["ticks_per_sec"], binary, show_viewport)


def _versions():
    try:
        from importlib.metadata import version

        holoocean = version("holoocean")
    except Exception:  # noqa: BLE001 - optional metadata
        holoocean = None
    from .. import __version__

    return {
        "holoenergy_version": __version__,
        "holoocean_version": holoocean,
        "python": sys.version.split()[0],
        "python_executable": sys.executable,
        "platform": platform.platform(),
    }


def build_report(env, job, prepared, session, outcome, native):
    from ..report import EnergyReport

    report = EnergyReport.from_runtime(env.energy).to_dict()
    report.update(
        run_id=job["run_id"],
        label=job.get("label") or job["run_id"],
        mode="holoocean",
        native_mode=job["mode"],
        project_id=job.get("project_id"),
        robot=job["robot"],
        mission=mission_mapping(prepared["plan"], session.executor.log),
        native_plan=prepared["plan"],
        route={
            # The measured pose at the first step: the point "return" goes back to.
            "start_m": (
                [float(v) for v in session.executor.start[0]]
                if session.executor.start is not None
                else list(prepared["agent"].get("location") or [])
            ),
            "scenario_start_m": list(prepared["agent"].get("location") or []),
            "phases": [{k: item.get(k) for k in ROUTE_LOG_KEYS} for item in session.executor.log],
        },
        outcome=outcome,
        partial=outcome != "completed",
        native={k: native.get(k) for k in ("world", "agent_type", "mapping", "binary_sha256")},
    )
    return plain(report)


def _base_native(job, prepared):
    scenario, agent = prepared["scenario"], prepared["agent"]
    return {
        "world": scenario["world"],
        "agent_name": agent["agent_name"],
        "agent_type": agent["agent_type"],
        "ticks_per_sec": scenario["ticks_per_sec"],
        "mapping": prepared["compatibility"]["mapping"],
        "compatibility": prepared["compatibility"],
        "scenario": scenario,
        "scenario_notes": prepared["scenario_notes"],
        "control_contract": prepared["contract"],
        "plan": prepared["plan"],
        "show_viewport": bool(job.get("show_viewport")),
        "live_view": bool(job.get("live_view")),
        "communications_enabled": bool(job.get("communications")),
        "realtime": bool(job.get("realtime")),
        "max_duration_s": job.get("max_duration_s"),
        "max_wall_time_s": job.get("max_wall_time_s"),
    }


class _Run:
    """State shared by the stages of one runner invocation (for cleanup and outputs)."""

    def __init__(self, job, token):
        self.job, self.token = job, token
        self.native = {"run_id": job.get("run_id"), "mode": job.get("mode"), **_versions()}
        self.native["started_utc"] = datetime.now(timezone.utc).isoformat()
        self.status = self.writer = self.control = self.base = self.env = None
        self.session = self.prepared = self.telemetry = self.report = None
        self.outcome, self.error = "failed", None
        self.live_view = None
        self.comms = None
        self.status = Sender(token, job["status_port"]) if job.get("status_port") else None
        self.writer = RunWriter(job["runs_dir"], job["run_id"], job.get("row_every_ticks", 10))

    def send(self, state, **extra):
        if self.status is None:
            return
        if self.session is not None:
            message = self.session.status_message(state)
        else:
            message = {"type": "status", "state": state, "run_id": self.job.get("run_id")}
        if self.control is not None:
            message.setdefault("control", self.control.counters())
        self.status.send(fit_status(plain({**message, **extra})))

    def check_stop(self):
        if self.control is not None and self.control.stop_requested.is_set():
            raise StoppedDuringStartup()


def _start(run, backend):
    job = run.job
    run.control = ControlServer(run.token)
    run.send("starting")
    run.prepared = prepare(job)
    run.native.update(_base_native(job, run.prepared))
    run.check_stop()
    checked = backend.preflight(job.get("binary"))
    run.native.update(checked["identity"])
    run.native["other_holodeck_processes"] = checked["other_holodeck_processes"]
    run.check_stop()
    if job.get("telemetry_port"):
        run.telemetry = NativeTelemetry(int(job["telemetry_port"]), job.get("publish_hz", 10))
    run.base, instance = backend.make_env(
        run.prepared["scenario"], job.get("binary"), bool(job.get("show_viewport"))
    )
    process = getattr(run.base, "_world_process", None)
    run.native["instance_uuid"] = instance
    run.native["holodeck_pid"] = getattr(process, "pid", None)
    if job.get("live_view") and callable(getattr(run.base, "set_render_quality", None)):
        run.base.set_render_quality(RENDER_QUALITY)  # image only; applied from the next tick
        run.native["render_quality"] = RENDER_QUALITY
    run.check_stop()


def _simulate(run, hooks):
    from .. import EnergyAwareEnv

    prepared = run.prepared
    wall0 = time.perf_counter()
    run.env = EnergyAwareEnv(
        run.base,
        config=prepared["config"],
        control_contract=prepared["contract"],
        telemetry=run.telemetry,
    )
    with run.env as env:
        state = run.base.reset()
        if run.telemetry is not None:
            run.telemetry.event("reset", episode=0)
        run.session = NativeSession(
            env, prepared["plan"], job=run.job, sensor_keys=prepared["sensor_keys"],
            allowed_states=prepared["allowed_states"], control=run.control, status=run.status,
            writer=run.writer, telemetry=run.telemetry, hooks=hooks,
        )  # fmt: skip
        run.send("running")
        run.outcome = run.session.run(state)
        run.native["simulation_wall_s"] = time.perf_counter() - wall0


def _close_backend(run):
    if run.env is not None or run.base is None:
        return
    closer = getattr(run.base, "__exit__", None)
    try:
        if closer is not None:
            closer(None, None, None)
        elif callable(getattr(run.base, "close", None)):
            run.base.close()
    except Exception as exc:  # noqa: BLE001 - recorded
        run.native["close_error"] = repr(exc)


def _session_provenance(run):
    session = run.session
    if session is None:
        return {}
    sim = session.env.time_s
    return {
        "sim_time_s": sim,
        "ticks": session.ticks,
        "env_step_wall_s": session.step_wall_s,
        "real_time_factor": sim / session.step_wall_s if session.step_wall_s else None,
        "phase_log": session.executor.log,
        "events": session.events,
        "last_command_error": session.last_error,
    }


def _finish(run, hooks, wall0):
    for hook in hooks:
        if callable(getattr(hook, "on_close", None)):
            try:
                hook.on_close()
            except Exception as exc:  # noqa: BLE001 - recorded, never hidden
                run.native.setdefault("hook_errors", []).append(repr(exc))
    _close_backend(run)
    if run.session is not None and run.outcome == "failed":
        run.session.executor.stop("failed", run.session.obs)
    run.native.update(
        outcome=run.outcome,
        partial=run.outcome != "completed",
        error=run.error,
        wall_time_s=time.perf_counter() - wall0,
        finished_utc=datetime.now(timezone.utc).isoformat(),
        **_session_provenance(run),
    )
    if run.writer is not None:
        run.native["rows_written"] = run.writer.rows_written
        run.writer.close()
        write_json(run.writer.run_dir / "native.json", run.native)  # first: never lost
    if run.session is not None and run.session.ticks:
        try:
            run.report = build_report(
                run.env, run.job, run.prepared, run.session, run.outcome, run.native
            )
        except Exception as exc:  # noqa: BLE001 - recorded in native.json
            run.native["report_error"] = f"{type(exc).__name__}: {exc}"
            traceback.print_exc()
    for channel, key in (
        (run.control, "control_channel"),
        (run.telemetry, "telemetry"),
        (run.status, "status_channel"),
        (run.live_view, "live_view_frames"),
        (run.comms, "communications"),
    ):
        if channel is not None:
            run.native[key] = channel.counters()
    if run.comms is not None and run.error and not run.native["communications"].get("error"):
        run.native["communications"]["error"] = run.error  # why the coupled run ended
    if run.comms is not None and run.report is not None:
        run.report["communications"] = plain(run.native["communications"])
    if run.writer is not None:
        run.writer.finish(run.report, run.native)


def _final_state(outcome):
    if outcome == "completed":
        return "completed"
    return "stopped" if outcome.startswith("stopped") else "failed"


def run_job(job, token, hooks=(), backend=None, comms_factory=None):
    """Run one native job; returns the provenance mapping written to ``native.json``.

    ``comms_factory(scenario_mapping)``: replaces ``holo_desert.NetworkSession`` (tests)."""
    wall0, run = time.perf_counter(), None
    hooks = list(hooks)
    try:
        run = _Run(job, token)
        if job.get("live_view"):
            run.live_view = LiveViewWriter(run.writer.run_dir)
            hooks.append(run.live_view)
        _start(run, backend or HoloOceanBackend())
        if job.get("communications"):
            run.comms = DesertHook(
                job["communications"],
                run_dir=run.writer.run_dir,
                start_m=run.prepared["agent"].get("location") or [0.0, 0.0, 0.0],
                ticks_per_sec=run.prepared["scenario"]["ticks_per_sec"],
                pose_key=run.prepared["sensor_keys"]["PoseSensor"],
                session_factory=comms_factory,
            )
            hooks.append(run.comms)
        _simulate(run, hooks)
    except StoppedDuringStartup:
        run.outcome = "stopped_by_user"
    except Exception as exc:  # noqa: BLE001 - failures are written to native.json
        if run is None:
            raise
        run.outcome, run.error = "failed", f"{type(exc).__name__}: {exc}"
        traceback.print_exc()
    finally:
        if run is not None:
            _finish(run, hooks, wall0)
            run.send(_final_state(run.outcome), last_error=run.error)
            for channel in (run.control, run.status):
                if channel is not None:
                    channel.close()
    return run.native


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: python -m holoenergy.native.runner <job.json>", file=sys.stderr)
        return 2
    token = os.environ.pop(TOKEN_ENV, None)  # Holodeck.exe must not inherit the token
    if not token:
        print(f"{TOKEN_ENV} is not set", file=sys.stderr)
        return 2
    job = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    native = run_job(job, token)
    print(json.dumps({k: native.get(k) for k in ("run_id", "outcome", "sim_time_s", "error")}))
    return 0 if native["outcome"] != "failed" else 1


if __name__ == "__main__":
    sys.exit(main())
