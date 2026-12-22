"""Validation of native jobs before any process is started (see :mod:`.launcher`).

Every job key is checked here (types, ranges, profile states, depth targets, global caps), so
the runner only receives documents it can execute. Errors are :class:`JobError` with a plain
message.
"""

from __future__ import annotations

import copy
import math
import re
from pathlib import Path

from .plan_schema import (
    MAX_PHASE_S,
    PlanError,
    check_depths,
    max_plan_duration_s,
    text,
    validate_plan,
    validate_states,
)

MODES = ("automatic", "manual")
JOB_KEYS = {
    "mode", "scenario", "scenario_build", "agent_name", "overrides", "robot", "mission",
    "environment", "initial_component_states", "telemetry_port", "publish_hz",
    "show_viewport", "realtime", "max_duration_s", "max_wall_time_s", "label",
    "allow_cameras", "manual_options", "row_every_ticks", "project_id", "binary",
    "live_view", "communications",
}  # fmt: skip
MANUAL_OPTION_RANGES = {
    "dead_zone": (0.0, 0.5),
    "max_fraction": (0.01, 1.0),
    "rate_per_s": (0.01, 100.0),
    "watchdog_s": (0.05, 2.0),
}
MAX_SESSION_S = MAX_PHASE_S  # global simulated-time cap of one job (4 h)
DEFAULT_MANUAL_S = 1800.0
SAFE = re.compile(r"[^A-Za-z0-9_-]+")  # no dots: Windows strips trailing dots of folders


class JobError(ValueError):
    """The job cannot be started (invalid input, busy launcher, missing interpreter)."""


def _bool(job, key, default):
    value = job.get(key, default)
    if not isinstance(value, bool):
        raise JobError(f"{key} must be true or false")
    return value


def _number(job, key, low, high, default=None):
    value = job.get(key, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise JobError(f"{key} must be a number in [{low:g}, {high:g}]")
    try:
        value = float(value)
    except OverflowError as exc:
        raise JobError(f"{key} is out of range") from exc
    if not math.isfinite(value) or not low <= value <= high:
        raise JobError(f"{key} must be a number in [{low:g}, {high:g}]")
    return value


def _integer(job, key, low, high, default=None):
    value = job.get(key, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise JobError(f"{key} must be an integer in [{low}, {high}]")
    return value


def manual_options(value):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise JobError("manual_options must be a mapping")
    unknown = set(value) - set(MANUAL_OPTION_RANGES)
    if unknown:
        raise JobError(f"manual_options has unknown keys {sorted(unknown)}")
    return {k: _number(value, k, *MANUAL_OPTION_RANGES[k]) for k in value}


def label(value):
    if value is None:
        return "run"
    if not isinstance(value, str):
        raise JobError("label must be a string")
    return SAFE.sub("-", value).strip("-")[:40] or "run"


def options(job):
    """Validated scalar options of a job (everything except scenario/robot/mission)."""
    manual = job["mode"] == "manual"
    if manual and job.get("realtime") is False:
        raise JobError("manual piloting always runs paced to the wall clock (realtime)")
    out = {
        "telemetry_port": _integer(job, "telemetry_port", 1, 65535),
        "publish_hz": _number(job, "publish_hz", 0.1, 100.0, 10.0),
        "show_viewport": _bool(job, "show_viewport", manual),
        "realtime": _bool(job, "realtime", manual),
        "allow_cameras": _bool(job, "allow_cameras", False),
        "live_view": _bool(job, "live_view", False),
        "row_every_ticks": _integer(job, "row_every_ticks", 1, 1000, 10),
        "manual_options": manual_options(job.get("manual_options")),
        "max_duration_s": _number(job, "max_duration_s", 1.0, MAX_SESSION_S),
        "max_wall_time_s": _number(job, "max_wall_time_s", 1.0, 10 * MAX_SESSION_S),
        "label": label(job.get("label")),
    }
    if job.get("project_id") is not None:
        out["project_id"] = text(job["project_id"], "project_id", 128)
    if job.get("binary") is not None:
        out["binary"] = _binary(job["binary"])
    return out


def _binary(value):
    from .backend import BackendError, check_allowed

    if not isinstance(value, str) or not value:
        raise JobError("binary must be a path string")
    try:
        return str(check_allowed(Path(value)))
    except BackendError as exc:
        raise JobError(str(exc)) from exc


def _scenario(job):
    from .scenario import apply_overrides, build_scenario, load_scenario

    if ("scenario" in job) == ("scenario_build" in job):
        raise JobError("Give exactly one of scenario (imported) or scenario_build")
    if "scenario" in job:
        scenario = load_scenario(job["scenario"])
    else:
        spec = job["scenario_build"]
        if not isinstance(spec, dict):
            raise JobError("scenario_build must be a mapping")
        spec = dict(spec)
        scenario = build_scenario(spec.pop("world", None), **spec)
    agent_name = (
        job.get("agent_name") or scenario.get("main_agent") or scenario["agents"][0]["agent_name"]
    )
    if job.get("overrides"):
        scenario = apply_overrides(scenario, agent_name, job["overrides"])
    return scenario, agent_name


def _plan(job, allowed, opts):
    environment = job.get("environment")
    if environment is not None and not isinstance(environment, dict):
        raise JobError("environment must be a mapping")
    if job["mode"] == "manual":
        if "mission" in job:
            raise JobError("a manual job has no mission; use mode 'automatic' with a manual phase")
        from .plan import manual_plan

        return manual_plan(opts["max_duration_s"] or DEFAULT_MANUAL_S, environment=environment)
    if "mission" in job:
        plan = copy.deepcopy(job["mission"])
        if not isinstance(plan, dict) or not plan:
            raise JobError("mission must be a nonempty plan mapping (omit it for the default)")
    else:
        from .plan import default_inspection_mission

        plan = default_inspection_mission(allowed)
    if environment:
        plan["environment"] = {**(plan.get("environment") or {}), **environment}
    return validate_plan(plan, allowed)


def _communications(job, plan, agent, scenario):
    """Validated DESERT communication block (``None`` when activity is off or no phase sends:
    DESERT is then not contacted and the modem keeps its scheduled states)."""
    from .comms import MAX_PHYSICS_HZ, CommsError, check_route_depths, validate_comms

    start = list(agent.get("location") or [0.0, 0.0, 0.0])
    names = [p["name"] for p in plan["phases"]]
    try:
        comms = validate_comms(job.get("communications"), job["robot"], names, start)
        if comms is None or not comms["active_phases"]:
            return None
        if int(scenario["ticks_per_sec"]) > MAX_PHYSICS_HZ:
            raise CommsError(
                f"DESERT steps at most {MAX_PHYSICS_HZ} times per second; the scenario runs "
                f"{scenario['ticks_per_sec']} ticks per second"
            )
        check_route_depths(comms, plan, start)
    except CommsError as exc:
        raise JobError(str(exc)) from exc
    return comms


def _caps(plan, opts):
    bound = max_plan_duration_s(plan)
    limit = opts["max_duration_s"] or min(bound, MAX_SESSION_S)
    if bound > MAX_SESSION_S and opts["max_duration_s"] is None:
        limit = MAX_SESSION_S
    wall = opts["max_wall_time_s"] or 3 * limit + 600.0
    return limit, wall


def prepare_job(job, settings, run_id):
    """Validated, self-contained job document for the runner (no token inside)."""
    try:
        return _prepare(job, settings, run_id)
    except JobError:
        raise
    except (ValueError, KeyError, TypeError, StopIteration) as exc:  # Scenario/Plan/Config errors
        raise JobError(str(exc) or type(exc).__name__) from exc
    except Exception as exc:  # noqa: BLE001 - every start() failure is a JobError
        raise JobError(f"invalid job ({type(exc).__name__}: {exc})") from exc


def _prepare(job, settings, run_id):
    from .coupling import component_states, native_energy_config
    from .runner import prepare

    if not isinstance(job, dict):
        raise JobError("job must be a mapping")
    unknown = set(job) - JOB_KEYS
    if unknown:
        raise JobError(f"unknown job fields {sorted(unknown)}")
    if job.get("mode") not in MODES:
        raise JobError(f"mode must be one of {list(MODES)}")
    if not isinstance(job.get("robot"), dict):
        raise JobError("robot (robot energy configuration mapping) is required")
    opts = options(job)
    scenario, agent_name = _scenario(job)
    agent = next(a for a in scenario["agents"] if a["agent_name"] == agent_name)
    allowed = component_states(native_energy_config(job["robot"], agent, 100)[0])
    plan = _plan(job, allowed, opts)
    try:
        check_depths(plan, -float((agent.get("location") or [0, 0, 0])[2]))
    except PlanError as exc:
        raise JobError(str(exc)) from exc
    initial = validate_states(
        job.get("initial_component_states"), "initial_component_states", allowed
    )
    comms = _communications(job, plan, agent, scenario)
    limit, wall = _caps(plan, opts)
    draft = {**job, **opts, "scenario": scenario, "agent_name": agent_name, "plan": plan}
    draft["communications"] = comms
    prepared = prepare(draft)
    out = {k: v for k, v in job.items() if k not in ("scenario_build", "overrides", "mission")}
    out.update(opts)
    out.update(
        communications=comms,
        run_id=run_id,
        runs_dir=str(Path(settings.runs_dir).resolve()),
        scenario=scenario,
        agent_name=agent_name,
        plan=prepared["plan"],
        initial_component_states=initial,
        binary=opts.get("binary") or (_binary(str(settings.binary)) if settings.binary else None),
        max_duration_s=limit,
        max_wall_time_s=wall,
    )
    return out, prepared
