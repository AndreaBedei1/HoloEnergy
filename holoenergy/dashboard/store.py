"""Live telemetry store (UDP samples from a running simulation) and the saved-report listing.

The store keeps the latest sample, a bounded history for the live charts and the end-of-run
summary; it never computes energy. Samples older than ``history_s`` are dropped; a new run or
episode clears the history.
"""

import json
import threading
from collections import deque
from pathlib import Path
from time import monotonic

PLOT_KEYS = (
    "time_s",
    "soc",
    "voltage_V",
    "current_A",
    "power_total_W",
    "battery_temperature_C",
    "power_propulsion_W",
    "power_payload_W",
    "power_sensors_W",
    "power_compute_W",
    "power_auxiliary_W",
    "actuator_power_W",
    "power_communications_W",
    "energy_used_Wh",
)


def compare_reports(directory):
    """Side-by-side rows of saved EnergyReport JSON files (read-only, for 'Compare runs')."""
    if directory is None or not Path(directory).is_dir():
        return {"directory": None if directory is None else str(directory), "runs": []}
    runs = []
    for path in sorted(Path(directory).glob("*.json"))[:50]:
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(report, dict) or "terminal_energy_Wh" not in report:
            continue
        evidence = report.get("evidence") or {}
        runs.append(
            {
                "file": path.name,
                "run_id": report.get("run_id"),
                "duration_s": report.get("duration_s"),
                "terminal_energy_Wh": report.get("terminal_energy_Wh"),
                "soc_loss": report.get("soc_loss"),
                "peak_current_A": report.get("peak_current_A"),
                "minimum_voltage_V": report.get("minimum_voltage_V"),
                "category_energy_Wh": report.get("category_energy_Wh"),
                "evidence_share_percent": evidence.get("share_percent"),
                "upper_bound_share_percent": evidence.get("upper_bound_share_percent"),
            }
        )
    return {"directory": str(directory), "runs": runs}


class DashboardStore:
    @staticmethod
    def _plot_row(row):
        return {key: row.get(key) for key in PLOT_KEYS}

    def __init__(self, history_s=120, max_samples=2400, stale_after_s=3):
        if history_s <= 0 or max_samples <= 0 or stale_after_s <= 0:
            raise ValueError(
                "Dashboard history, maximum samples and stale timeout must be positive"
            )
        self.history_s = history_s
        self.stale_after = stale_after_s
        self.history = deque(maxlen=max_samples)
        self.latest = None
        self.last_received = None
        self.status = "waiting"
        self.summary = None
        self.evidence = None
        self.warnings = []
        self.mission = None
        self.native = None
        self.lock = threading.Lock()

    def accept(self, message):
        if not isinstance(message, dict) or message.get("schema_version") != 1:
            return
        event = message.get("event")
        with self.lock:
            if event == "sample" and isinstance(message.get("energy"), dict):
                row = message["energy"]
                time = row.get("time_s")
                if not isinstance(time, (int, float)) or isinstance(time, bool):
                    return
                if self.latest and (row.get("run_id"), row.get("episode")) != (
                    self.latest.get("run_id"),
                    self.latest.get("episode"),
                ):
                    self.history.clear()
                elif self.history and time < self.history[-1]["time_s"]:
                    self.history.clear()  # time went back: a new run reuses the identifiers
                self.latest = row
                if isinstance(message.get("evidence"), dict):
                    self.evidence = message["evidence"]
                if isinstance(message.get("warnings"), list):
                    self.warnings = [str(w) for w in message["warnings"]]
                if isinstance(message.get("mission"), dict):
                    self.mission = message["mission"]
                if isinstance(message.get("native"), dict):
                    self.native = message["native"]
                self.history.append(self._plot_row(row))
                while self.history and self.history[0]["time_s"] < time - self.history_s:
                    self.history.popleft()
                self.status = "live"
                self.summary = None
            elif event == "reset":
                self.history.clear()
                self.latest = None
                self.summary = None
                self.mission = None
                self.native = None
                self.status = "reset"
            elif event == "end_mission":
                if isinstance(message.get("energy"), dict):
                    self.latest = message["energy"]
                    if not self.history or self.history[-1].get("time_s") != self.latest.get(
                        "time_s"
                    ):
                        self.history.append(self._plot_row(self.latest))
                self.summary = message.get("summary")
                if isinstance(self.summary, dict) and isinstance(
                    self.summary.get("evidence"), dict
                ):
                    self.evidence = self.summary["evidence"]
                self.status = "ended"
            else:
                return
            self.last_received = monotonic()

    @staticmethod
    def derived(row):
        """Display quantities of the live view (sums and percentages of sampled values)."""
        if not isinstance(row, dict):
            return {}

        def value(key):
            v = row.get(key)
            return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None

        parts = [value(k) for k in ("power_sensors_W", "power_compute_W", "power_auxiliary_W")]
        soc = value("soc")
        return {
            "power_equipment_W": sum(parts) if all(v is not None for v in parts) else None,
            "soc_percent": None if soc is None else 100.0 * soc,
            "phase": row.get("mission_phase") or row.get("phase"),
        }

    def snapshot(self):
        with self.lock:
            age = None if self.last_received is None else monotonic() - self.last_received
            status = (
                "disconnected" if self.status == "live" and age > self.stale_after else self.status
            )
            return {
                "status": status,
                "age_s": age,
                "latest": self.latest,
                "derived": self.derived(self.latest),
                "history": list(self.history),
                "summary": self.summary,
                "evidence": self.evidence,
                "warnings": list(self.warnings),
                "mission": self.mission,
                "native": self.native,
                "history_s": self.history_s,
            }
