"""Run directory of a native run, readable by the dashboard results reader.

Layout (``runs_dir`` is the dashboard's runs folder)::

    <runs_dir>/<run_id>.json          EnergyReport + label, mode, mission, robot, native summary
    <runs_dir>/<run_id>/energy.jsonl  rows every ``row_every_ticks`` ticks (instantaneous values)
    <runs_dir>/<run_id>/report.json   the same report
    <runs_dir>/<run_id>/native.json   provenance: binary, world, agent, mode, outcome, timings
    <runs_dir>/<run_id>/job.json      the job as launched (no token)
    <runs_dir>/<run_id>/runner.log    runner stdout/stderr
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path


def plain(value):
    """JSON-safe copy: non-finite floats become None, numpy scalars/arrays become Python."""
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if hasattr(value, "tolist"):
        return plain(value.tolist())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def write_json(path, data):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(plain(data), indent=2, allow_nan=False, default=str), encoding="utf-8"
    )
    os.replace(tmp, path)
    return path


def compact_row(row, obs, phase, wrench, manual_status=None):
    """Instantaneous row for ``energy.jsonl`` (keys read by the dashboard series, plus motion)."""
    actuation = row.get("actuation") or {}
    environment = row.get("environment") or {}
    return plain(
        {
            "time_s": row["time_s"],
            "phase": phase,
            **{
                k: row.get(k)
                for k in (
                    "soc",
                    "voltage_V",
                    "current_A",
                    "power_total_W",
                    "power_propulsion_W",
                    "power_payload_W",
                    "power_hotel_W",
                    "power_conversion_loss_W",
                    "power_battery_loss_W",
                    "derating_factor",
                    "battery_state",
                    "battery_temperature_C",
                    "energy_used_Wh",
                    "depth_m",
                    "component_power_W",
                    "component_states",
                )
            },
            "position_m": obs.position,
            "rpy_deg": list(obs.rpy_deg),
            "velocity_m_s": obs.velocity,
            # World-frame water current applied in HoloOcean at this step (m/s).
            "current_m_s": environment.get("current_velocity_m_s"),
            "requested_wrench": list(wrench),
            "allocated_wrench": actuation.get("allocated_wrench"),
            "applied_wrench": actuation.get("applied_wrench"),
            "allocation_residual_norm": actuation.get("allocation_residual_norm"),
            "backend_residual_norm": actuation.get("backend_residual_norm"),
            "backend_N": actuation.get("backend_action"),
            "actuators": actuator_summary(row),
            "manual_status": manual_status,
        }
    )


def actuator_summary(row):
    return {
        name: {"command_N": a["command"], "applied_N": a["force_N"], "power_W": a["power_W"]}
        for name, a in (row.get("actuators") or {}).items()
    }


def component_summary(row):
    powers = row.get("component_power_W") or {}
    states = row.get("component_states") or {}
    return {name: {"state": states.get(name), "power_W": powers.get(name)} for name in states}


def mission_mapping(plan, phase_log):
    """Phase log as a :class:`holoenergy.mission.Mission` mapping (actual durations)."""
    phases = []
    by_name = {p["name"]: p for p in plan["phases"]}
    for item in phase_log:
        duration = (item["end_s"] or item["start_s"]) - item["start_s"]
        if duration <= 0:
            continue
        spec = by_name[item["name"]]
        phase = {"name": item["name"], "duration_s": duration, "action": spec["objective"]["type"]}
        if spec["component_states"]:
            phase["component_states"] = dict(spec["component_states"])
        current = item.get("current_m_s")  # applied current, recorded at phase entry
        if current is not None:
            phase["current_m_s"] = list(current)
        phases.append(phase)
    return {"schema_version": 1, "name": plan["name"], "phases": phases}


class RunWriter:
    """Writes rows while the run progresses and the report/provenance at the end."""

    def __init__(self, runs_dir, run_id, every_ticks=10):
        if isinstance(every_ticks, bool) or not isinstance(every_ticks, int) or every_ticks < 1:
            raise ValueError("row_every_ticks must be a positive integer")
        self.runs_dir = Path(runs_dir)
        self.run_id = run_id
        self.run_dir = self.runs_dir / run_id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.every = every_ticks
        self.count = 0
        self.rows_written = 0
        self.handle = (self.run_dir / "energy.jsonl").open("w", encoding="utf-8")
        self._pending = None

    def _write(self, args):
        self.handle.write(json.dumps(compact_row(*args), allow_nan=False) + "\n")
        self.handle.flush()
        self.rows_written += 1

    def row(self, row, obs, phase, wrench, manual_status=None):
        self.count += 1
        args = (row, obs, phase, wrench, manual_status)
        if self.every == 1 or self.count % self.every == 1:
            self._write(args)
            self._pending = None
        else:
            self._pending = args

    def close(self):
        """Write the final tick (if decimated away) and close the rows file."""
        if self.handle.closed:
            return
        if self._pending is not None:
            self._write(self._pending)
            self._pending = None
        self.handle.close()

    def finish(self, report, native):
        self.close()
        write_json(self.run_dir / "native.json", native)
        if report is not None:
            write_json(self.run_dir / "report.json", report)
            write_json(self.runs_dir / f"{self.run_id}.json", report)
