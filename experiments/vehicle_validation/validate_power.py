"""Measured BlueROV2 Heavy electrical power against HoloEnergy's T200 propulsion model.

Protocol (see README.md):

* command source: ``/docking_control/pwm`` carries two sources. Messages whose channels 10-17
  are all MPC_TAIL_US come from the MPC controller, which ran with ArduSub in RC passthrough
  (one channel per thruster, no mixing). Messages whose channels 10-17 are all JOYSTICK_TAIL_US
  are joystick stick commands, which ArduSub mixes: they are never fed to the model. Any other
  message stops the analysis.
* compared intervals: battery intervals entirely under MPC commands no older than
  MAX_COMMAND_AGE_S, starting at least GUARD_S after the MPC took over;
* measurement lag: the battery monitor reports power late. Per run, the lag in
  [-MAX_LAG_S, MAX_LAG_S] (steps of LAG_STEP_S) that maximises the correlation between measured
  and model power is estimated; the measured series and the table voltage are then read that
  much later than the commands they are compared with;
* model: HoloEnergy's packaged T200 profile (manufacturer static/bollard data, 10-20 V),
  per-thruster electrical power P_k = f(u_k, V), u_k = (PWM_k - 1500 us) / 400 us, summed and
  integrated under zero-order hold;
* thruster channels: MAPPINGS holds the reading of the 2024 controller (channel k drives
  thruster k) and, as a check, thrusters 7-8 on channels 15-16 (the 2025 controller);
* hotel load: unshifted measured minus model power over the reference intervals (MPC in control,
  its eight outputs neutral for at least SETTLE_S), median per light command (channel 9), pooled
  over runs;
* metrics per run and mapping on the compared intervals: measured and predicted energy, the
  propulsion-energy ratio predicted / (measured - hotel), the interval power error. Pooled ratio
  with bootstrap intervals (MPC spells; runs then spells), its range with each run left out, and
  its sensitivity to a fixed lag (FIXED_LAGS_S), reference spells settled SETTLE_LONG_S,
  the guard (GUARDS_S), the hotel load (+-HOTEL_SHIFT_W) and the table voltage (-VOLTAGE_DROP_V,
  the unrecorded drop between the pack-voltage sensor and the thrusters' controllers);
* diagnostics: the ratio on intervals with any |PWM - 1500| >= HIGH_US and on the others, and a
  least-squares fit of measured propulsion power on the model power of each thruster group.

    python -I validate_power.py <csv_dir> <results_dir>
"""

import csv
import json
import pathlib
import sys

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[2]
PROFILE = ROOT / "holoenergy" / "profiles" / "thrusters" / "bluerobotics_t200.json"
NEUTRAL_US, SPAN_US = 1500.0, 400.0
VALID_US = (1100.0, 1900.0)  # T200 range; rejects CHAN_RELEASE (0) and CHAN_NOCHANGE (65535)
CHANNELS = 18
TAIL = slice(9, 17)  # channels 10-17
LIGHT = 8  # channel 9
MPC_TAIL_US, JOYSTICK_TAIL_US = 1600.0, 1500.0
MPC_OUTPUTS = slice(0, 8)  # the MPC writes its eight thruster commands to channels 1-8
MAPPINGS = {"ch7_8": [0, 1, 2, 3, 4, 5, 6, 7], "ch15_16": [0, 1, 2, 3, 4, 5, 14, 15]}
GROUPS = {"1-4": slice(0, 4), "5-6": slice(4, 6), "7-8": slice(6, 8)}  # thruster groups
GUARD_S = 1.0
MAX_COMMAND_AGE_S = 0.3
SETTLE_S = 2.0
SETTLE_LONG_S = 3.0  # sensitivity: reference spells settled this long, lights pooled
MIN_REFERENCE_INTERVALS = 5
MAX_LAG_S, LAG_STEP_S = 2.0, 0.1
LAG_MAPPING = "ch7_8"
FIXED_LAGS_S = (0.0, 0.4, 0.8, 1.2)
GUARDS_S = (0.0, 2.0)
HOTEL_SHIFT_W = 2.0
VOLTAGE_DROP_V = 0.1
HIGH_US = 200.0  # |u| >= 0.5
BOOTSTRAP_SAMPLES, BOOTSTRAP_SEED = 2000, 0
FULL = 1 - 1e-9


def thruster_model():
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from holoenergy.models.propulsion import ThrusterModel

    return ThrusterModel(json.loads(PROFILE.read_text(encoding="utf-8")))


def load(path):
    data = np.genfromtxt(path, delimiter=",", names=True)
    return {name: np.asarray(data[name], float) for name in data.dtype.names}


def command_source(channels):
    """True for MPC messages, False for joystick messages; anything else is an error."""
    tail = channels[:, TAIL]
    mpc = np.all(tail == MPC_TAIL_US, axis=1)
    unknown = ~mpc & ~np.all(tail == JOYSTICK_TAIL_US, axis=1)
    if np.any(unknown):
        raise SystemExit(f"{int(unknown.sum())} commands match neither the MPC nor the joystick")
    return mpc


def check_commands(pwm):
    bad = (pwm < VALID_US[0]) | (pwm > VALID_US[1])
    if np.any(bad):
        raise SystemExit(f"thruster command outside {VALID_US} us: {sorted(set(pwm[bad]))[:5]}")


def propulsion_power(model, pwm, voltage):
    """T200 electrical power of every thruster at every command sample."""
    volts = np.round(np.broadcast_to(voltage[:, None], pwm.shape), 3)
    keys, inverse = np.unique(
        np.stack([pwm.ravel(), volts.ravel()], axis=1), axis=0, return_inverse=True
    )
    values = np.array(
        [model.power((p - NEUTRAL_US) / SPAN_US, float(v), "normalized_command") for p, v in keys]
    )
    return values[inverse.ravel()].reshape(pwm.shape)


def interval_mean(tp, values, tb):
    """Mean over each interval of tb of a zero-order-hold signal sampled at tp."""
    if np.any(np.diff(tb) <= 0):
        raise SystemExit("battery timestamps not strictly increasing")
    if np.any(np.diff(tp) < 0):
        raise SystemExit("command timestamps not increasing")
    t_cmd = np.r_[tp, max(tp[-1], tb[-1])]
    cum = np.r_[0.0, np.cumsum(values * np.diff(t_cmd))]
    return np.diff(np.interp(tb, t_cmd, cum)) / np.diff(tb)


def run_start(flag, tp):
    """For each command, the time its current run of True flags began (-inf where False)."""
    starts = np.where(flag & ~np.r_[False, flag[:-1]], tp, -np.inf)
    return np.where(flag, np.maximum.accumulate(starts), -np.inf)


def settled(flag, tp, tb, in_force, settle=SETTLE_S):
    """Intervals entirely under `flag` whose flag run began `settle` seconds or more before."""
    full = interval_mean(tp, flag.astype(float), tb) >= FULL
    return full & (tb[:-1] - run_start(flag, tp)[in_force] >= settle)


def fresh(tp, tb):
    """Fraction of each interval in which the command in force is at most MAX_COMMAND_AGE_S old."""
    stale_at = tp[:-1][np.diff(tp) > MAX_COMMAND_AGE_S] + MAX_COMMAND_AGE_S
    t = np.r_[tp, stale_at]
    order = np.argsort(t, kind="stable")
    return interval_mean(t[order], np.r_[np.ones(tp.size), np.zeros(stale_at.size)][order], tb)


def command_grid(battery, commands):
    """Lag-independent part of a run: command source, battery-interval grid and masks."""
    tp, t_all = commands["time_s"], battery["time_s"]
    channels = np.column_stack([commands[f"pwm{k}_us"] for k in range(1, CHANNELS + 1)])
    mpc = command_source(channels)
    for cols in MAPPINGS.values():
        check_commands(channels[mpc][:, cols])
    lights = sorted(set(channels[mpc, LIGHT].tolist()))
    if len(lights) != 1:
        raise SystemExit(f"MPC light command not constant: {lights}")
    tb = t_all[(t_all >= tp[0]) & (t_all <= tp[-1])]
    in_force = np.clip(np.searchsorted(tp, tb[:-1], side="right") - 1, 0, len(tp) - 1)
    full = interval_mean(tp, mpc.astype(float), tb) >= FULL
    under = full & (fresh(tp, tb) >= FULL)
    neutral = np.all(channels[:, MPC_OUTPUTS] == NEUTRAL_US, axis=1)
    segment = run_start(mpc, tp)[in_force]
    return {
        "tp": tp,
        "tb": tb,
        "channels": channels,
        "mpc": mpc,
        "dt": np.diff(tb),
        "time_s": tb[:-1] - tb[0],
        "mpc_age_s": np.where(under, tb[:-1] - segment, np.nan),
        "segment": np.where(under, segment, np.nan),
        "stale_s": float(np.diff(tb)[full & ~under].sum()),
        "reference": settled(mpc & neutral, tp, tb, in_force) & under,
        "reference_long": settled(mpc & neutral, tp, tb, in_force, SETTLE_LONG_S) & under,
        "reference_spell": run_start(mpc & neutral, tp)[in_force],
        "joystick_reference": settled(~mpc & neutral, tp, tb, in_force),
        "light_in_force_us": channels[in_force, LIGHT],
        "mpc_light_us": lights[0],
    }


def measured_power(battery, tb, lag):
    """Mean measured power over each interval of tb shifted by `lag` (NaN past the record)."""
    t = battery["time_s"]
    p = battery["voltage_V"] * -battery["current_A"]  # BatteryState: negative while discharging
    cum = np.r_[0.0, np.cumsum(p[:-1] * np.diff(t))]
    a, b = tb[:-1] + lag, tb[1:] + lag
    inside = (a >= t[0] - 1e-9) & (b <= t[-1] + 1e-9)
    energy = np.interp(b, t, cum) - np.interp(a, t, cum)
    return np.where(inside, energy / np.diff(tb), np.nan)


def model_view(model, grid, battery, lag, voltage_drop=0.0):
    """Model and measured power per interval, with measurement and voltage read `lag` later."""
    tp, tb, t = grid["tp"], grid["tb"], battery["time_s"]
    idx = np.clip(np.searchsorted(t, tp + lag, side="right") - 1, 0, len(t) - 1)
    voltage = battery["voltage_V"][idx] - voltage_drop
    power, groups, high = {}, {}, {}
    for name, cols in MAPPINGS.items():
        pwm = np.where(grid["mpc"][:, None], grid["channels"][:, cols], NEUTRAL_US)
        per = propulsion_power(model, pwm, voltage)
        power[name] = interval_mean(tp, per.sum(axis=1), tb)
        groups[name] = {g: interval_mean(tp, per[:, s].sum(axis=1), tb) for g, s in GROUPS.items()}
        strong = np.any(np.abs(pwm - NEUTRAL_US) >= HIGH_US, axis=1)
        high[name] = interval_mean(tp, strong.astype(float), tb) > 0
    return {
        "lag_s": float(lag),
        "p_meas": measured_power(battery, tb, lag),
        "model": power,
        "groups": groups,
        "high": high,
    }


def pearson(a, b):
    if len(a) < 3 or min(np.std(a), np.std(b)) <= 1e-9 * max(1.0, np.max(np.abs(a))):
        return None
    return float(np.corrcoef(a, b)[0, 1])


def estimate_lag(grid, view0, battery):
    """Lag maximising r between measured and model power, on one common set of intervals."""
    lags = np.round(np.arange(-MAX_LAG_S, MAX_LAG_S + 1e-9, LAG_STEP_S), 6)
    series = {lag: measured_power(battery, grid["tb"], lag) for lag in lags}
    common = grid["mpc_age_s"] >= GUARD_S
    for s in series.values():
        common &= ~np.isnan(s)
    if not common.any():
        raise SystemExit("no compared intervals: lag undefined")
    pred = view0["model"][LAG_MAPPING][common]
    r = {lag: pearson(s[common], pred) for lag, s in series.items()}
    candidates = [lag for lag in lags if r[lag] is not None]
    if not candidates:
        raise SystemExit(
            "measured or model power constant on the compared intervals: lag undefined"
        )
    best = max(candidates, key=lambda lag: (r[lag], -abs(lag)))
    return float(best), r[best], r[lags[np.argmin(np.abs(lags))]]


def prepare(model, battery, commands):
    """A run's grid and its model views: best lag, fixed lags and the voltage variant."""
    grid = command_grid(battery, commands)
    view0 = model_view(model, grid, battery, 0.0)
    lag, r_best, r0 = estimate_lag(grid, view0, battery)
    views = {"best": model_view(model, grid, battery, lag)}
    for fixed in FIXED_LAGS_S:
        views[f"lag_{fixed:.1f}s"] = (
            view0 if fixed == 0 else model_view(model, grid, battery, fixed)
        )
    views["voltage_drop"] = model_view(model, grid, battery, lag, VOLTAGE_DROP_V)
    tp, mpc, v, i = grid["tp"], grid["mpc"], battery["voltage_V"], battery["current_A"]
    info = {
        "command_span_s": float(grid["tb"][-1] - grid["tb"][0]),
        "under_mpc_s": float(grid["dt"][~np.isnan(grid["mpc_age_s"])].sum()),
        "stale_mpc_s": grid["stale_s"],
        "mpc_command_rate_hz": float(mpc[:-1].sum() / np.diff(tp)[mpc[:-1]].sum()),
        "mpc_command_range_us": [
            [int(c.min()), int(c.max())] for c in grid["channels"][mpc][:, MPC_OUTPUTS].T
        ],
        "mpc_light_us": grid["mpc_light_us"],
        "battery_interval_median_s": float(np.median(grid["dt"])),
        "battery_value_update_fraction": float(
            np.mean(np.r_[True, (np.diff(v) != 0) | (np.diff(i) != 0)])
        ),
        "voltage_V_range": [float(v.min()), float(v.max())],
        "peak_power_W": float(np.max(v * -battery["current_A"])),
        "lag_s": lag,
        "pearson_r_lag0": r0,
        "pearson_r_best_lag": r_best,
    }
    return {"grid": grid, "views": views, "info": info}


def summarise(values):
    return {
        "median_W": float(np.median(values)),
        "p25_W": float(np.percentile(values, 25)),
        "p75_W": float(np.percentile(values, 75)),
        "intervals": int(values.size),
        "distinct_readings": int(np.unique(np.round(values, 6)).size),
    }


def hotel_loads(
    prepared, mapping, key="best", reference="reference", pool_lights=False, required=True
):
    """Median of measured minus model power over the reference intervals, per MPC light.

    The measured series is read unshifted: a reference interval starts SETTLE_S or more after
    the last command, longer than the measurement lag, so it holds hotel power only. Shifting
    it by the lag would pull in power from the commands that follow the neutral spell. With
    pool_lights, one value pooled over all light commands is returned for each of them. Too
    few reference intervals stop the analysis, or return None when not `required`.
    """
    groups = {}
    for prep in prepared.values():
        ref = prep["grid"][reference]
        measured = prep["views"]["lag_0.0s"]["p_meas"]
        residual = measured[ref] - prep["views"][key]["model"][mapping][ref]
        light = "all" if pool_lights else prep["grid"]["mpc_light_us"]
        groups.setdefault(light, []).append(residual[~np.isnan(residual)])
    out = {}
    for light, parts in sorted(groups.items()):
        values = np.concatenate(parts)
        if values.size < MIN_REFERENCE_INTERVALS:
            if not required:
                return None
            raise SystemExit(f"light {light} us: {values.size} reference intervals")
        out[light] = summarise(values)
    if pool_lights:
        return {prep["grid"]["mpc_light_us"]: out["all"] for prep in prepared.values()}
    return out


def joystick_idle(prepared):
    """Measured power with the joystick in control and its sticks neutral, per light command."""
    groups = {}
    for prep in prepared.values():
        grid, meas = prep["grid"], prep["views"]["lag_0.0s"]["p_meas"]
        ref = grid["joystick_reference"] & ~np.isnan(meas)
        for light in np.unique(grid["light_in_force_us"][ref]):
            sel = ref & (grid["light_in_force_us"] == light)
            groups.setdefault(float(light), []).append(meas[sel])
    return {light: summarise(np.concatenate(parts)) for light, parts in sorted(groups.items())}


def compared(prep, key="best", guard=GUARD_S):
    return (prep["grid"]["mpc_age_s"] >= guard) & ~np.isnan(prep["views"][key]["p_meas"])


def energies(prep, mapping, hotel, key="best", guard=GUARD_S, mask=None):
    """Measured, predicted-propulsion and hotel energy (Wh) and time over compared intervals."""
    sel = compared(prep, key, guard) if mask is None else mask
    view, dt = prep["views"][key], prep["grid"]["dt"][sel]
    return np.array(
        [
            float(np.sum(view["p_meas"][sel] * dt)) / 3600,
            float(np.sum(view["model"][mapping][sel] * dt)) / 3600,
            hotel * float(dt.sum()) / 3600,
            float(dt.sum()),
        ]
    )


def ratio(e):
    """Predicted over measured propulsion energy (None when nothing was measured)."""
    measured = e[0] - e[2]
    return float(e[1] / measured) if abs(measured) > 1e-12 else None


def segment_parts(prep, mapping, hotel):
    """Per MPC spell: measured and predicted propulsion energy (Wh) over compared intervals."""
    mask, segment = compared(prep), prep["grid"]["segment"]
    parts = []
    for start in np.unique(segment[mask]):
        e = energies(prep, mapping, hotel, mask=mask & (segment == start))
        parts.append([e[0] - e[2], e[1]])
    return np.array(parts).reshape(-1, 2)


def metrics(prep, mapping, hotel):
    mask = compared(prep)
    if not mask.any():
        raise SystemExit("a run has no compared intervals")
    view = prep["views"]["best"]
    e = energies(prep, mapping, hotel)
    p_meas, p_pred = view["p_meas"][mask], view["model"][mapping][mask] + hotel
    err = p_pred - p_meas
    dt = prep["grid"]["dt"][mask]
    groups = {g: float(np.sum(s[mask] * dt)) / 3600 for g, s in view["groups"][mapping].items()}
    return {
        "compared_s": e[3],
        "lag_s": view["lag_s"],
        "hotel_W": hotel,
        "energy_measured_Wh": e[0],
        "energy_predicted_Wh": e[1] + e[2],
        "energy_error_pct": 100 * (e[1] + e[2] - e[0]) / e[0],
        "propulsion_energy_measured_Wh": e[0] - e[2],
        "propulsion_energy_predicted_Wh": e[1],
        "propulsion_energy_ratio": ratio(e),
        f"propulsion_energy_ratio_hotel_minus_{HOTEL_SHIFT_W:.0f}W": ratio(
            energies(prep, mapping, hotel - HOTEL_SHIFT_W)
        ),
        f"propulsion_energy_ratio_hotel_plus_{HOTEL_SHIFT_W:.0f}W": ratio(
            energies(prep, mapping, hotel + HOTEL_SHIFT_W)
        ),
        "predicted_share_by_group": {g: v / e[1] for g, v in groups.items()},
        "power_rmse_W": float(np.sqrt(np.mean(err**2))),
        "power_bias_W": float(np.mean(err)),
        "pearson_r": pearson(p_meas, p_pred),
        "measured_power_max_W": float(np.max(p_meas)),
        "measured_above_predicted_max_s": float(dt[p_meas > np.max(p_pred)].sum()),
        "segment_ratio_range": segment_ratio_range(segment_parts(prep, mapping, hotel)),
    }


def segment_ratio_range(parts):
    ratios = [p / m for m, p in parts if abs(m) > 1e-12]
    return [min(ratios), max(ratios)] if ratios else None


def pooled(prepared, mapping, hotels, key="best", guard=GUARD_S, shift=0.0):
    total = np.zeros(4)
    for prep in prepared.values():
        hotel = hotels[prep["grid"]["mpc_light_us"]]["median_W"] + shift
        total += energies(prep, mapping, hotel, key, guard)
    return ratio(total)


def bootstrap(prepared, mapping, hotels):
    """95 % percentile intervals of the pooled ratio, with lag and hotel load held fixed.

    ``segments`` resamples the MPC spells of all runs together; ``two_stage`` resamples the
    runs, then the spells within each drawn run, which keeps the spells of one run together.
    """
    per_run = [
        segment_parts(prep, mapping, hotels[prep["grid"]["mpc_light_us"]]["median_W"])
        for prep in prepared.values()
    ]
    per_run = [p for p in per_run if len(p)]
    if not per_run:
        raise SystemExit("no MPC spells to resample")
    flat = np.vstack(per_run)
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    sums = flat[rng.integers(0, len(flat), size=(BOOTSTRAP_SAMPLES, len(flat)))].sum(axis=1)
    two_stage = np.empty(BOOTSTRAP_SAMPLES)
    for b in range(BOOTSTRAP_SAMPLES):
        total = np.zeros(2)
        for k in rng.integers(0, len(per_run), len(per_run)):
            run = per_run[k]
            total += run[rng.integers(0, len(run), len(run))].sum(axis=0)
        two_stage[b] = total[1] / total[0]
    return {
        "segments": len(flat),
        "ci95_segments": percentiles(sums[:, 1] / sums[:, 0]),
        "ci95_two_stage": percentiles(two_stage),
    }


def percentiles(values):
    return [float(np.percentile(values, 2.5)), float(np.percentile(values, 97.5))]


def leave_one_run_out(prepared, mapping, hotels):
    """Range of the pooled ratio with each run left out in turn (None for a single run)."""
    if len(prepared) < 2:
        return None
    ratios = [
        pooled({k: v for k, v in prepared.items() if k != run}, mapping, hotels) for run in prepared
    ]
    return [min(ratios), max(ratios)]


def command_level_split(prepared, mapping, hotels, key="best"):
    """Pooled ratio on intervals touched by high commands and on the others."""
    totals = {"high_commands": np.zeros(4), "other": np.zeros(4)}
    for prep in prepared.values():
        hotel = hotels[prep["grid"]["mpc_light_us"]]["median_W"]
        mask, high = compared(prep, key), prep["views"][key]["high"][mapping]
        totals["high_commands"] += energies(prep, mapping, hotel, key, mask=mask & high)
        totals["other"] += energies(prep, mapping, hotel, key, mask=mask & ~high)
    return {
        name: {"propulsion_measured_Wh": float(e[0] - e[2]), "propulsion_energy_ratio": ratio(e)}
        for name, e in totals.items()
    }


def group_fit(prepared, mapping, hotels):
    """Group gains on all runs, and their range with each run left out in turn."""
    out = {"all": group_gains(prepared, mapping, hotels)}
    if len(prepared) > 1:
        loo = [
            group_gains({k: v for k, v in prepared.items() if k != run}, mapping, hotels)
            for run in prepared
        ]
        out["leave_one_run_out"] = {
            g: [min(x[g] for x in loo), max(x[g] for x in loo)] for g in GROUPS
        }
    return out


def group_gains(prepared, mapping, hotels):
    """Least-squares gains of measured propulsion power on each thruster group's model power."""
    rows, target = [], []
    for prep in prepared.values():
        hotel = hotels[prep["grid"]["mpc_light_us"]]["median_W"]
        view, mask = prep["views"]["best"], compared(prep)
        rows.append(np.column_stack([view["groups"][mapping][g][mask] for g in GROUPS]))
        target.append(view["p_meas"][mask] - hotel)
    gains = np.linalg.lstsq(np.vstack(rows), np.concatenate(target), rcond=None)[0]
    return dict(zip(GROUPS, (float(g) for g in gains), strict=True))


def mapping_summary(prepared, mapping, hotels, runs):
    ratios = [r["propulsion_energy_ratio"] for r in runs.values()]
    hotel_range = [
        r[f"propulsion_energy_ratio_hotel_{side}_{HOTEL_SHIFT_W:.0f}W"]
        for r in runs.values()
        for side in ("minus", "plus")
    ]
    ratios = [x for x in ratios if x is not None] or [None]
    hotel_range = [x for x in hotel_range if x is not None] or [None]
    keys = [f"lag_{lag:.1f}s" for lag in FIXED_LAGS_S] + ["voltage_drop"]
    sensitivity = {k: pooled(prepared, mapping, hotel_loads(prepared, mapping, k), k) for k in keys}
    for guard in GUARDS_S:
        sensitivity[f"guard_{guard:.0f}s"] = pooled(prepared, mapping, hotels, guard=guard)
    for side, shift in (("minus", -HOTEL_SHIFT_W), ("plus", HOTEL_SHIFT_W)):
        sensitivity[f"hotel_{side}_{HOTEL_SHIFT_W:.0f}W"] = pooled(
            prepared, mapping, hotels, shift=shift
        )
    long_hotels = hotel_loads(
        prepared, mapping, reference="reference_long", pool_lights=True, required=False
    )
    sensitivity[f"hotel_settled_{SETTLE_LONG_S:.0f}s_lights_pooled"] = (
        None if long_hotels is None else pooled(prepared, mapping, long_hotels)
    )
    return {
        "compared_s": sum(r["compared_s"] for r in runs.values()),
        "energy_measured_Wh": sum(r["energy_measured_Wh"] for r in runs.values()),
        "energy_predicted_Wh": sum(r["energy_predicted_Wh"] for r in runs.values()),
        "propulsion_energy_ratio_pooled": pooled(prepared, mapping, hotels),
        "bootstrap": bootstrap(prepared, mapping, hotels),
        "propulsion_energy_ratio_runs": [min(ratios), max(ratios)],
        "propulsion_energy_ratio_leave_one_run_out": leave_one_run_out(prepared, mapping, hotels),
        "propulsion_energy_ratio_runs_hotel_shift": [min(hotel_range), max(hotel_range)],
        "sensitivity": sensitivity,
        "command_level_split": command_level_split(prepared, mapping, hotels),
        "group_gains": group_fit(prepared, mapping, hotels),
    }


def analyse(model, recordings):
    """recordings: {run: (battery, commands)} -> the full results document."""
    prepared = {run: prepare(model, b, c) for run, (b, c) in recordings.items()}
    hotel_table, mappings = {}, {}
    for mapping in MAPPINGS:
        hotels = hotel_loads(prepared, mapping)
        runs = {
            run: metrics(prep, mapping, hotels[prep["grid"]["mpc_light_us"]]["median_W"])
            for run, prep in prepared.items()
        }
        hotel_table[mapping] = {f"{k:.0f}": h for k, h in hotels.items()}
        mappings[mapping] = {
            "summary": mapping_summary(prepared, mapping, hotels, runs),
            "runs": runs,
        }
    run_info = {}
    for run, prep in prepared.items():
        grid = prep["grid"]
        ref = grid["reference"] & ~np.isnan(prep["views"]["lag_0.0s"]["p_meas"])
        run_info[run] = {
            **prep["info"],
            "hotel_reference_intervals": int(ref.sum()),
            "hotel_reference_s": float(grid["dt"][ref].sum()),
            "hotel_reference_spells": int(np.unique(grid["reference_spell"][ref]).size),
        }
    return {
        "protocol": {
            "guard_s": GUARD_S,
            "max_command_age_s": MAX_COMMAND_AGE_S,
            "settle_s": SETTLE_S,
            "settle_long_s": SETTLE_LONG_S,
            "max_lag_s": MAX_LAG_S,
            "lag_step_s": LAG_STEP_S,
            "high_command_us": HIGH_US,
            "voltage_drop_V": VOLTAGE_DROP_V,
            "bootstrap_samples": BOOTSTRAP_SAMPLES,
            "mpc_tail_us": MPC_TAIL_US,
            "joystick_tail_us": JOYSTICK_TAIL_US,
            "mappings": {k: [c + 1 for c in v] for k, v in MAPPINGS.items()},
        },
        "runs": run_info,
        "hotel_by_light_us": hotel_table,
        "joystick_idle_by_light_us": {f"{k:.0f}": h for k, h in joystick_idle(prepared).items()},
        "mappings": mappings,
    }


def write_csv(path, document):
    rows = []
    for mapping, block in document["mappings"].items():
        for run, r in block["runs"].items():
            rows.append({"mapping": mapping, "run": run, **document["runs"][run], **r})
    if not rows:
        raise SystemExit("no runs to write")
    with path.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {k: json.dumps(x) if isinstance(x, (list, dict)) else x for k, x in row.items()}
            )


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    csv_dir, results = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    recordings = {}
    for battery_file in sorted(csv_dir.glob("*.battery.csv")):
        run = battery_file.name[: -len(".battery.csv")]
        recordings[run] = (load(battery_file), load(csv_dir / f"{run}.pwm.csv"))
    if not recordings:
        raise SystemExit(f"no *.battery.csv files in {csv_dir}")
    document = analyse(thruster_model(), recordings)
    results.mkdir(parents=True, exist_ok=True)
    (results / "metrics.json").write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    write_csv(results / "summary.csv", document)
    for mapping, block in document["mappings"].items():
        s = block["summary"]
        lo, hi = s["propulsion_energy_ratio_runs"]
        print(
            f"{mapping}: {s['compared_s']:.0f} s, ratio pooled "
            f"{s['propulsion_energy_ratio_pooled']:.3f} (runs {lo:.3f}-{hi:.3f}, "
            f"CI {s['bootstrap']}), sensitivity {s['sensitivity']}, "
            f"split {s['command_level_split']}, gains {s['group_gains']}"
        )
    print("hotel:", document["hotel_by_light_us"])
    print("joystick idle:", document["joystick_idle_by_light_us"])


if __name__ == "__main__":
    main()
