"""Shared helpers: CSV loading, HoloEnergy import, metrics.

Dataset sign convention (Kollmeyer readme): current < 0 = discharge.
HoloEnergy convention: battery current >= 0 = discharge (RintBattery.step takes a
non-negative power demand). Conversion: i_holo = -i_dataset.
"""

import gzip
import json
import pathlib
import sys

import numpy as np

HOLOENERGY_ROOT = pathlib.Path(__file__).resolve().parents[2]  # repository root


def import_holoenergy():
    """Explicit path insert: scripts run with ``python -I`` (no implicit sys.path)."""
    if str(HOLOENERGY_ROOT) not in sys.path:
        sys.path.insert(0, str(HOLOENERGY_ROOT))
    from holoenergy.models.battery import make_battery
    from holoenergy.robot import BatteryProfile

    return BatteryProfile, make_battery


def load_csv(path):
    """Columns of a converted file. A sample whose time does not increase (a repeated timestamp
    in the original record, including the duplicated final row) is dropped; the number dropped
    is returned under ``"dropped_samples"``."""
    d = np.genfromtxt(path, delimiter=",", names=True)
    t = np.asarray(d["time_s"], float)
    keep = np.r_[True, np.diff(t) > 0]
    if np.any(np.diff(t[keep]) <= 0):
        raise ValueError(f"{path}: time goes backwards")
    out = {k: np.asarray(d[k], float)[keep] for k in d.dtype.names}
    out["dropped_samples"] = int(t.size - keep.sum())
    return out


def metrics(err_V):
    e = np.asarray(err_V, float)
    if e.size == 0:
        return {"n": 0, "rmse_mV": None, "mae_mV": None, "max_abs_mV": None, "mean_mV": None}
    return {
        "n": int(e.size),
        "rmse_mV": float(np.sqrt(np.mean(e**2)) * 1e3),
        "mae_mV": float(np.mean(np.abs(e)) * 1e3),
        "max_abs_mV": float(np.max(np.abs(e)) * 1e3),
        "mean_mV": float(np.mean(e) * 1e3),
    }


def write_json(path, obj):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2) + "\n")


def write_timeseries_gz(path, columns):
    names = list(columns)
    arr = np.column_stack([np.asarray(columns[n], float) for n in names])
    with gzip.open(path, "wt", newline="") as fh:
        fh.write(",".join(names) + "\n")
        np.savetxt(fh, arr, delimiter=",", fmt="%.6g")
