"""Saved runs and the offline (energy-only) analysis jobs.

A run is ``<runs>/<run_id>.json`` (the report plus label, robot, mission, mode and
``project_id``) and ``<runs>/<run_id>/`` (the per-tick log). Offline runs execute
:func:`holoenergy.mission.run_scenario` in a background thread, one at a time.
"""

from __future__ import annotations

import copy
import csv
import json
import math
import secrets
import shutil
import threading
import time
from pathlib import Path

from ..._validation import ConfigurationError
from .errors import (
    CONFIG_ERRORS,
    SAFE_NAME,
    config_failure,
    error,
    is_number,
    plain,
    require_mapping,
    require_robot,
    with_fix,
)

# At roughly 1.6 ms per step this cap is about 5 minutes of computation.
MAX_STEPS = 200_000
MAX_JOBS_KEPT = 20
MAX_RUNS_LISTED = 500
_JOBS = {}
_JOBS_LOCK = threading.Lock()


def read_rows(run_dir):
    """Per-tick rows of a run: ``energy.jsonl`` (offline) or ``rows.csv`` (native runner)."""
    run_dir = Path(run_dir)
    rows = []
    jsonl = run_dir / "energy.jsonl"
    if jsonl.is_file():
        for line in jsonl.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line) if line.strip() else None
            except ValueError:
                continue
            if isinstance(row, dict) and "time_s" in row:
                rows.append(row)
        return rows
    table = run_dir / "rows.csv"
    if table.is_file():
        with table.open(encoding="utf-8", newline="") as handle:
            for raw in csv.DictReader(handle):
                row = {}
                for key, value in raw.items():
                    try:
                        number = float(value)
                        row[key] = number if math.isfinite(number) else None
                    except (TypeError, ValueError):
                        row[key] = None if value in ("", None) else value
                if is_number(row.get("time_s")):
                    rows.append(row)
    return rows


def display_values(report):
    """Derived headline numbers (kept for the existing API)."""
    from .results import clean

    soc_initial, soc_final = report.get("soc_initial"), report.get("soc_final")
    shares = (report.get("evidence") or {}).get("share_percent") or {}
    graded = [shares.get(g) for g in ("A", "B") if is_number(shares.get(g))]
    return {
        "soc_used_percent": clean(100 * (soc_initial - soc_final), 100)
        if is_number(soc_initial) and is_number(soc_final)
        else None,
        "soc_final_percent": clean(100 * soc_final, 100) if is_number(soc_final) else None,
        "grade_ab_share_percent": clean(sum(graded), 100) if graded else None,
    }


def _series(rows, limit=600):
    step = max(1, len(rows) // limit)
    keys = (
        "time_s",
        "soc",
        "voltage_V",
        "current_A",
        "power_total_W",
        "power_propulsion_W",
        "power_payload_W",
        "power_hotel_W",
        "power_conversion_loss_W",
        "derating_factor",
    )
    picked = rows[::step]
    if rows and picked[-1] is not rows[-1]:
        picked.append(rows[-1])
    return {k: [r.get(k) for r in picked] for k in keys}


def prepare_run(body):
    """Validate a run request (robot + energy-only mission documents)."""
    from ...config import load_config
    from ...mission import Mission
    from ...preflight import preflight

    robot = require_robot(body)
    mission_doc = require_mapping(body, "mission")
    label = SAFE_NAME.sub("-", str(body.get("label") or mission_doc.get("name") or "run"))[:60]
    try:
        mission = Mission.from_mapping(mission_doc)
        config = load_config(data=copy.deepcopy(robot))
        steps = mission.duration_s / config["simulation"]["dt_s"]
        if steps > MAX_STEPS:
            raise ConfigurationError(
                f"the mission has {steps:.0f} steps; the web runner accepts at most {MAX_STEPS} "
                "(use run_scenario from Python for longer missions)"
            )
        check = preflight(robot, mission=mission_doc, mode="energy-only")
    except CONFIG_ERRORS as exc:
        raise config_failure(exc) from exc
    if not check["ok"]:
        raise error(422, **with_fix(check["errors"][0]))
    check = {**check, "errors": [with_fix(e) for e in check["errors"]]}
    run_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}-{label}"
    return {
        "robot": robot,
        "mission": mission,
        "config": config,
        "label": label,
        "check": check,
        "run_id": run_id,
        "steps": int(math.ceil(steps)),
        "project_id": body.get("project_id"),
        "project_revision": body.get("project_revision"),
        "plan": body.get("plan"),
    }


class Cancelled(Exception):
    """The user cancelled an offline job (raised between two ticks)."""


def _scenario(config, mission, out, cancel):
    """:func:`holoenergy.mission.run_scenario`, with a cancel check before every tick."""
    from ...analysis.replay import run_mission
    from ...config import load_config
    from ...mission import run_scenario
    from ...report import EnergyReport

    if cancel is None:
        return run_scenario(config, mission, out)

    def checked(action):
        if cancel.is_set():
            raise Cancelled
        return action

    resolved = load_config(data=copy.deepcopy(config))
    resolved.setdefault("provenance", {})["scenario"] = f"energy-only mission {mission.name}"
    result = run_mission(resolved, mission.commands(resolved), out, action_adapter=checked)
    return EnergyReport.load(result["report"])


def execute_run(prepared, runs_dir, cancel=None):
    mission, run_id = prepared["mission"], prepared["run_id"]
    out = Path(runs_dir) / run_id
    try:
        report = _scenario(prepared["config"], mission, out, cancel)
    except CONFIG_ERRORS as exc:
        raise config_failure(exc) from exc
    rows = read_rows(out)
    data = report.to_dict()
    data["label"] = prepared["label"]
    data["mission"] = mission.to_mapping()
    data["robot"] = prepared["robot"]
    data["mode"] = "energy-only"
    data["source"] = "offline"
    data["completed"] = True
    if prepared.get("project_id"):
        data["project_id"] = prepared["project_id"]
        data["project_revision"] = prepared.get("project_revision")
    if prepared.get("plan"):
        data["plan"] = prepared["plan"]
    data = plain(data)
    (Path(runs_dir) / f"{run_id}.json").write_text(
        json.dumps(data, default=str, allow_nan=False), encoding="utf-8"
    )
    return {
        "run_id": run_id,
        "report": data,
        "display": display_values(data),
        "series": plain(_series(rows)),
        "preflight": prepared["check"],
        "environment": mission.environment_effects("energy-only"),
    }


def run_energy_only(body, runs_dir):
    """Energy-only run (blocking); the report is saved next to the other runs. Refused while
    a background job runs (one energy-only computation at a time)."""
    with _JOBS_LOCK:
        if any(j["status"] == "running" for j in _JOBS.values()):
            raise error(409, "Another run is still in progress.", "Wait for it to finish.")
    return execute_run(prepare_run(body), runs_dir)


def _progress(job):
    path = Path(job["runs_dir"]) / job["run_id"] / "energy.jsonl"
    try:
        with path.open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - 8192))
            lines = handle.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines[1:] if len(lines) > 1 else lines):
        try:
            t = json.loads(line).get("time_s")
        except (ValueError, AttributeError):
            continue
        if is_number(t) and job["duration_s"]:
            return max(0.0, min(1.0, t / job["duration_s"]))
    return None


def _run_job(job_id, prepared, runs_dir, cancel):
    from .errors import ApiError

    try:
        outcome = {"status": "done", "result": execute_run(prepared, runs_dir, cancel)}
    except Cancelled:
        shutil.rmtree(Path(runs_dir) / prepared["run_id"], ignore_errors=True)
        outcome = {"status": "cancelled"}
    except ApiError as exc:
        outcome = {"status": "error", "error": exc.payload}
    except Exception as exc:  # noqa: BLE001 - reported to the browser without a stack trace
        outcome = {
            "status": "error",
            "error": {
                "summary": "The run stopped because of an internal error in HoloEnergy.",
                "fix": "Run the same robot and mission from Python to see the full error.",
                "technical": type(exc).__name__,
            },
        }
    with _JOBS_LOCK:
        _JOBS[job_id] = {**_JOBS[job_id], **outcome, "finished": time.monotonic()}


def start_prepared(prepared, runs_dir):
    job_id = secrets.token_hex(8)
    with _JOBS_LOCK:
        if any(j["status"] == "running" for j in _JOBS.values()):
            raise error(
                409,
                "Another run is still in progress.",
                "Wait for it to finish, then start this one.",
                "one energy-only job at a time",
            )
        for old in sorted(_JOBS, key=lambda k: _JOBS[k]["started"])[: -MAX_JOBS_KEPT + 1]:
            del _JOBS[old]
        _JOBS[job_id] = {
            "status": "running",
            "started": time.monotonic(),
            "run_id": prepared["run_id"],
            "runs_dir": str(runs_dir),
            "steps": prepared["steps"],
            "duration_s": prepared["mission"].duration_s,
            "cancel": threading.Event(),
        }
        cancel = _JOBS[job_id]["cancel"]
    Path(runs_dir).mkdir(parents=True, exist_ok=True)
    threading.Thread(
        target=_run_job, args=(job_id, prepared, runs_dir, cancel), daemon=True
    ).start()
    return job_status(job_id)


def cancel_job(job_id):
    """Ask a running offline job to stop before its next tick (nothing is saved)."""
    with _JOBS_LOCK:
        job = _JOBS.get(str(job_id))
        if job is not None and job["status"] == "running":
            job["cancel"].set()
    return job_status(job_id)


def start_run(body, runs_dir):
    """Validate, then run an energy-only mission in a background thread; returns a job id."""
    return start_prepared(prepare_run(body), runs_dir)


def job_status(job_id):
    with _JOBS_LOCK:
        job = _JOBS.get(str(job_id))
        job = None if job is None else dict(job)
    if job is None:
        raise error(
            404, "This run is not known to the server.", "Start the run again.", str(job_id)
        )
    end = job.get("finished", time.monotonic())
    out = {
        "job_id": str(job_id),
        "status": job["status"],
        "run_id": job["run_id"],
        "steps": job["steps"],
        "elapsed_s": round(end - job["started"], 1),
        "progress_percent": None,
    }
    if job["status"] == "running":
        fraction = _progress(job)
        out["progress_percent"] = None if fraction is None else round(100 * fraction, 1)
        out["cancelling"] = job["cancel"].is_set()
    elif job["status"] == "cancelled":
        out["message"] = "Cancelled: nothing was saved."
    elif job["status"] == "done":
        out["progress_percent"] = 100.0
        out["result"] = job["result"]
    else:
        out["error"] = job["error"]
    return out


def list_runs(runs_dir, project_ids=None):
    """Saved runs, newest last (optionally only those of the given projects)."""
    folder = Path(runs_dir) if runs_dir is not None else None
    if folder is None or not folder.is_dir():
        return {"directory": None if folder is None else folder.name, "runs": []}
    runs = []
    for path in sorted(folder.glob("*.json"))[-MAX_RUNS_LISTED:]:
        row = _summary(path)
        if row is None:
            continue
        if project_ids is not None and row["project_id"] not in project_ids:
            continue
        runs.append(row)
    return {"directory": folder.name, "runs": plain(runs)}


_SUMMARIES = {}
_SUMMARIES_LOCK = threading.Lock()


def _summary(path):
    """Listing row of one saved run, cached by modification time and size."""
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (stat.st_mtime_ns, stat.st_size)
    with _SUMMARIES_LOCK:
        cached = _SUMMARIES.get(path)
    if cached and cached[0] == key:
        return cached[1]
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        report = None
    row = None
    if isinstance(report, dict) and is_number(report.get("terminal_energy_Wh")):
        evidence = report.get("evidence") if isinstance(report.get("evidence"), dict) else {}
        row = {
            "file": path.name,
            "run_id": report.get("run_id"),
            "label": report.get("label"),
            "project_id": report.get("project_id"),
            "project_revision": report.get("project_revision"),
            "source": source_of(report),
            "completed": not report.get("partial") and report.get("completed", True),
            "duration_s": report.get("duration_s"),
            "terminal_energy_Wh": report.get("terminal_energy_Wh"),
            "soc_loss": report.get("soc_loss"),
            "soc_final": report.get("soc_final"),
            "peak_current_A": report.get("peak_current_A"),
            "minimum_voltage_V": report.get("minimum_voltage_V"),
            "category_energy_Wh": report.get("category_energy_Wh"),
            "evidence_share_percent": evidence.get("share_percent"),
            "upper_bound_share_percent": evidence.get("upper_bound_share_percent"),
        }
    with _SUMMARIES_LOCK:
        _SUMMARIES[path] = (key, row)
    return row


def source_of(report):
    """``native`` for a HoloOcean run (runner output), ``offline`` for an energy-only run."""
    if report.get("source"):
        return report["source"]
    native = str(report.get("mode", "")).startswith("holoocean") or "native_mode" in report
    return "native" if native else "offline"


def load_run(runs_dir, name):
    """A saved run report; refused in plain language unless it is a report with an energy."""
    path = Path(runs_dir) / SAFE_NAME.sub("-", str(name))
    if path.suffix != ".json" or not path.is_file():
        raise error(404, "run not found", None, str(name)[:80])
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise error(
            422,
            f"The saved run {path.name} cannot be read as JSON.",
            "Remove or replace the file in the runs folder.",
            type(exc).__name__,
        ) from exc
    if not isinstance(report, dict) or not is_number(report.get("terminal_energy_Wh")):
        raise error(
            422,
            f"The file {path.name} is not a HoloEnergy run report (no terminal energy).",
            "Choose another run, or remove the file from the runs folder.",
            "expected an object with a numeric terminal_energy_Wh",
        )
    return plain(report)


def result(runs_dir, name):
    """Saved run as the Results stage needs it: report, series, environment and view."""
    from ...mission import Mission
    from .results import result_view

    report = load_run(runs_dir, name)
    run_id = SAFE_NAME.sub("-", str(name)).removesuffix(".json")
    rows = read_rows(Path(runs_dir) / run_id)
    try:
        environment = Mission.from_mapping(report["mission"]).environment_effects(
            report.get("mode", "energy-only")
        )
    except (KeyError, TypeError, ValueError, AttributeError, ConfigurationError):
        environment = []
    return {
        "run_id": run_id,
        "report": report,
        "display": display_values(report),
        "series": plain(_series(rows)),
        "environment": environment,
        "view": result_view(report, rows),
    }


def run_notes(runs_dir, name):
    """``{"name", "text"}``: the technical notes of a saved run (Markdown, on demand)."""
    from .technical_notes import notes_file, technical_notes

    report = load_run(runs_dir, name)
    run_file = SAFE_NAME.sub("-", str(name))
    return {"name": notes_file(run_file), "text": technical_notes(report, run_file)}


def _inside(path, folder):
    """``path`` resolves to an entry directly inside ``folder`` (no link leads elsewhere)."""
    try:
        return path.resolve(strict=True).parent == folder.resolve(strict=True)
    except OSError:
        return False


def _is_link(path):
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def delete_run(runs_dir, workspace, name, active_run_id=None):
    """Remove a saved run: ``<runs>/<run_id>.json`` and its log folder ``<runs>/<run_id>/``.

    Only the workspace's runs folder is touched: the name is reduced to a plain file name,
    the runs folder must lie inside the workspace, and each target must resolve to an entry
    directly inside the runs folder (a link pointing elsewhere is refused, never followed).
    """
    folder = Path(runs_dir)
    text = str(name or "")
    run_file = SAFE_NAME.sub("-", text)
    if not run_file.endswith(".json") or run_file != text or run_file.startswith("."):
        raise error(404, "run not found", None, text[:80])
    try:
        inside_workspace = folder.resolve(strict=True).is_relative_to(
            Path(workspace).resolve(strict=True)
        )
    except OSError:
        inside_workspace = False
    if not inside_workspace:
        raise error(
            409,
            "Runs can be deleted only from the workspace's own runs folder.",
            "Delete the files by hand, or start the application with its default runs folder.",
            "runs folder outside the workspace",
        )
    report_path = folder / run_file
    if not report_path.is_file() or _is_link(report_path) or not _inside(report_path, folder):
        raise error(404, "run not found", None, run_file)
    run_id = run_file.removesuffix(".json")
    if active_run_id and run_id == str(active_run_id):
        raise error(
            409,
            "This run is still being simulated.",
            "Stop the simulation first, then delete the run.",
            run_id,
        )
    log_dir = folder / run_id
    if log_dir.exists():
        if _is_link(log_dir) or not log_dir.is_dir() or not _inside(log_dir, folder):
            raise error(
                409,
                "The run's log folder is not a plain folder inside the runs folder.",
                "Remove it by hand.",
                run_id,
            )
        shutil.rmtree(log_dir)
    report_path.unlink()
    with _SUMMARIES_LOCK:
        _SUMMARIES.pop(report_path, None)
    return {"deleted": run_file}
