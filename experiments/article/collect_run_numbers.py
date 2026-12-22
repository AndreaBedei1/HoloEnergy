"""Collect the values that the article cites from native run reports.

Reads the saved reports of the illustrative example (Table 2) and of the scenario verification
runs (Table 3) and writes ``run_numbers.json`` next to this script, with the SHA256 of every report
read, so each number in the manuscript can be traced to a run, a commit and a simulator binary.
Run directories are ignored by git; this file is the committed record of what was read.

Usage: python experiments/article/collect_run_numbers.py [runs_dir]
"""

import hashlib
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Runs at the release (v0.3.0), one simulator instance at a time:
# experiments/article/run_example_mission.py --tag v030 and tools/verify_scenarios.py
# --repeat 3 --no-frames (dam inspection: tags v030, v030b and v030c; out-and-back: v030r).
EXAMPLE = ("example_mission/runs", "20261209-194818-v030")
SCENARIOS = {
    "out-and-back": ("SimpleUnderwater", "*-v030r-*"),
    "dam-inspection": ("Dam", "*-v030*-*"),
    "pier-inspection": ("PierHarbor", "*-v030-*"),
    "seabed-survey": ("OpenWater", "*-v030-*"),
}


def _load(path):
    data = path.read_bytes()
    return json.loads(data), hashlib.sha256(data).hexdigest()


def _provenance(report):
    git = report["provenance"]["git"]
    return {
        "commit": git["commit"],
        "dirty": git["dirty"],
        "binary_sha256": report["native"]["binary_sha256"],
        "resolved_config_sha256": report["provenance"]["resolved_config_sha256"],
    }


def modem_recount(run_dir, report):
    """DESERT-charged modem energy recomputed from DESERT's own event export.

    Transmission intervals of the vehicle (node 1) are taken from the exported phy_tx_start events
    and clipped to the phases with traffic; the rest of those phases is listening (the vehicle
    receives nothing in this mission). State powers are the adapter's configured ones.
    """
    with zipfile.ZipFile(run_dir / "desert_events.zip") as z:
        events = [json.loads(x) for x in z.read("events.jsonl").decode("utf-8").splitlines() if x]
    spans, t0 = {}, 0.0
    for name, phase in report["phases"].items():
        spans[name] = (t0, t0 + phase["duration_s"])
        t0 += phase["duration_s"]
    windows = [spans[p] for p in report["communications"]["active_phases"]]
    tx = [
        (e["time"], e["time"] + e["duration_s"])
        for e in events
        if e.get("event") == "phy_tx_start" and e.get("node") == 1
    ]
    tx_time = sum(max(0.0, min(b, w1) - max(a, w0)) for a, b in tx for w0, w1 in windows)
    listen = sum(w1 - w0 for w0, w1 in windows) - tx_time
    ledger = report["communications"]["phy"]["interfaces"]["comms.acoustic"]
    p_tx = ledger["state_energy_Wh"]["TX"] * 3600 / ledger["state_duration_s"]["TX"]
    p_l = ledger["state_energy_Wh"]["LISTEN"] * 3600 / ledger["state_duration_s"]["LISTEN"]
    recount = (p_tx * tx_time + p_l * listen) / 3600
    charged = sum(report["communications"]["charged_to_battery_Wh"].values())
    return {
        "recount_Wh": recount,
        "charged_Wh": charged,
        "relative_error": abs(recount - charged) / charged,
        "transmissions": len(tx),
        "mean_tx_duration_s": sum(b - a for a, b in tx) / len(tx),
    }


def example(runs):
    folder, run_id = EXAMPLE
    report, digest = _load(runs / folder / run_id / "report.json")
    comms = report["communications"]
    phy = comms["phy"]["interfaces"]["comms.acoustic"]
    terminal = report["intervals"]["terminal_energy_Wh"]
    return {
        "run_id": run_id,
        "report_sha256": digest,
        **_provenance(report),
        "simulated_time_s": report["duration_s"],
        "terminal_energy_Wh": report["terminal_energy_Wh"],
        "ocv_work_Wh": report["total_ocv_work_Wh"],
        "category_energy_Wh": report["category_energy_Wh"],
        "peak_current_A": report["peak_current_A"],
        "soc_loss": report["soc_loss"],
        "evidence_share_percent": report["evidence"]["share_percent"],
        "upper_bound_share_percent": report["evidence"]["upper_bound_share_percent"],
        "interval_open_low": terminal["open_low"],
        "interval_open_high": terminal["open_high"],
        "unconfigured": [u["component"] for u in report["incomplete"]],
        "comms_charged_to_battery_Wh": comms["charged_to_battery_Wh"],
        "modem_scheduled_state_Wh": report["device_energy_Wh"]["modem"],
        "comms_state_energy_whole_run_Wh": phy["state_energy_Wh"],
        "messages": comms["network"],
        "desert_steps": comms["desert_steps"],
        "max_clock_drift_s": comms["max_clock_drift_s"],
        "modem_recount": modem_recount(runs / folder / run_id, report),
        "settings": {
            k: comms[k]
            for k in ("mac", "message_bytes", "interval_s", "destination_m", "active_phases")
        },
    }


def scenario(runs, name, world, pattern):
    rows = []
    found = sorted(
        p
        for p in (runs / "scenario_verification" / name / "runs").glob(pattern)
        if (p / "report.json").is_file()  # an interrupted run leaves no report
    )
    if len(found) != 3:
        raise SystemExit(f"{name}: expected 3 runs matching {pattern}, found {len(found)}")
    for run_dir in found:
        report, digest = _load(run_dir / "report.json")
        summary, _ = _load(runs / "scenario_verification" / name / run_dir.name / "summary.json")
        closest = summary["clearance"]["closest"]
        rows.append(
            {
                "run_id": run_dir.name,
                "report_sha256": digest,
                **_provenance(report),
                "simulated_time_s": report["duration_s"],
                "terminal_energy_Wh": report["terminal_energy_Wh"],
                "soc_loss": report["soc_loss"],
                "peak_current_A": report["peak_current_A"],
                "min_derating_factor": summary["min_derating_factor"],
                "ticks_in_contact": summary["collision"]["ticks_in_contact"],
                "phases_timed_out": summary["phases_timed_out"],
                "clearance_m": {ray: round(v["clearance_m"], 3) for ray, v in closest.items()},
            }
        )
    keys = ("terminal_energy_Wh", "soc_loss", "peak_current_A", "simulated_time_s")
    identical = all(len({r[k] for r in rows}) == 1 for k in keys)
    return {"world": world, "identical_repeats": identical, "runs": rows}


def main(argv):
    runs = Path(argv[1]) if len(argv) > 1 else ROOT / "runs"
    out = {
        "note": "Values cited in the article; read from the saved run reports.",
        "example": example(runs),
        "scenarios": {n: scenario(runs, n, w, s) for n, (w, s) in SCENARIOS.items()},
    }
    target = Path(__file__).with_name("run_numbers.json")
    target.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {target.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
