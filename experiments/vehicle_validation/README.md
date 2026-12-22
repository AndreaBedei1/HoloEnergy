# Vehicle-level check of the propulsion power model on a BlueROV2 Heavy

This study compares HoloEnergy's thruster electrical model with the electrical power measured
on a real vehicle, over the intervals in which the vehicle's controller commanded every thruster
directly. It is the only public recording found that has, at the same time, the battery voltage
and current of a BlueROV2-class vehicle and per-thruster commands.

## Data

| Item | Value |
| --- | --- |
| Dataset | G. Hollinger, R. Vivekanandan, B. Robertson, C. Rusch, D. Okushemiya, J. Lou, *Co-Design of Marine Energy Converters for Autonomous Underwater Vehicle Docking and Recharging - Year 3 - Software and Data*, Marine and Hydrokinetic Data Repository, submission [646](https://mhkdr.openei.org/submissions/646) (2025), licence CC BY 4.0 |
| Vehicle and site | BlueROV2 Heavy (eight T200 thrusters) docking in waves at the O.H. Hinsdale Wave Research Laboratory |
| Recordings used | five ROS 1 bags with 1286 s of commands: four in 10 cm random waves (2024-08-22) and one in 30 cm regular waves (2024-08-28) |
| Battery | `/mavros/battery` (`sensor_msgs/BatteryState`): pack voltage and current as reported by the autopilot, published at 10 Hz, values refreshed in about 31 % of the messages (about 3 Hz) |
| Commands | `/docking_control/pwm` (`mavros_msgs/OverrideRCIn`, 18 RC channels), forwarded to the autopilot; `/docking_control/mpc_pwm`, the same messages published by the MPC controller alone. MPC messages arrive at 77–78 Hz in the 10 cm runs and at 21 Hz in the 30 cm run |
| Controller | [underwater_docking](https://github.com/Robotic-Decision-Making-Lab/underwater_docking), `docking_control/src/mission_control.py` and `manager.py` |

`MANIFEST.json` lists the archive and, for every member, its size, CRC-32 and SHA-256. The
16 GB archive is not downloaded: `fetch_bags.py` reads the five used members (105 MB) from it
with HTTP range requests and checks their hashes. The two other small bags hold only wrench
commands, and the 16 GB bag (20 cm random waves) was not read.

## Command sources

`/docking_control/pwm` carries two sources, and only one of them gives per-thruster commands.

* **MPC.** In autonomous mode the controller switches ArduSub to RC passthrough and sends its
  eight thruster commands on channels 1–8. Every MPC message has 1600 µs on channels 10–17 and a
  constant light command on channel 9 (1250 or 1300 µs, depending on the run).
  * **Origin of the signature.** The controller code committed on 2024-08-26 and 2024-08-28
    fills channels 9–18 with "no change" (65535) and clamps all 18 channels to its automatic
    limits of 1400–1600 µs. It then sets channel 9 to the light level and, for the final push
    into the dock, channels 1–4 to 1800 µs.
  * **Match with the runs.** Runs 23:47 and 23:53 match the 2024-08-26 commit (push at
    1800 µs, light at 1250 µs), and the 30 cm run matches the 2024-08-28 commit (light at
    1300 µs). Runs 23:23 and 23:27 (push at 1700 µs, light at 1300 µs) match neither, so their
    exact code is not in the repository history.
  * **Count check.** The number of signature messages equals the number of messages on
    `/docking_control/mpc_pwm` in four runs and falls one short of it (12 140 of 12 141) in the
    fifth, which `extract_bags.py` checks.
* **Joystick.** In manual mode passthrough is switched off, the stick values go to channels 3–6
  and 8, and channels 10–17 hold 1500 µs. ArduSub mixes these channels into thruster outputs
  according to a flight mode that is not recorded, so they are not per-thruster commands. These
  intervals (39 % of the command span) are never fed to the model.

**Channels of thrusters 7 and 8.** `manager.py` was committed on 2024-06-11 and next changed on
2025-07-30, so the same version ran on both recording dates. Both of those versions set the
servo function of the first eight outputs to RC passthrough, so channel k drives thruster k. A
revision of 2025-08-12 moved thrusters 7–8 to RC inputs 15–16 and, in the same commit,
moved the MPC's commands for them off channels 7–8 (onto channels 15–16 after a fix of
2025-09-09). The study evaluates that reading as a check, and the measurements reject it:

* **Hotel load.** Under the MPC, channels 15–16 hold 1600 µs, so two thrusters would draw 23–26 W
  that the reference intervals do not show. That reading therefore implies a hotel load of −5 to
  −7 W.
* **Comparison.** The reference intervals show 19.2 W. With the joystick in control, the sticks
  neutral and the lights at the same command, the measured power is 20.1 W. That is an upper
  bound on the hotel load, since a hold mode of the autopilot may drive thrusters with neutral
  sticks.
* **Fit by thruster group.** Measured propulsion power is fitted by least squares on the model
  power of each thruster group, with channel k driving thruster k. The gains are 0.96 for
  thrusters 1–4, 0.95 for 5–6 and 0.86 for 7–8. Leaving out one run at a time, they range over
  0.92–0.99, 0.90–0.99 and 0.82–0.92. The fit does not resolve differences between groups, but
  it shows that thrusters 7–8 draw power when channels 7–8 command them.

## Protocol

* **Compared intervals.** Battery intervals that lie entirely under MPC commands no older than
  0.3 s, starting at least 1 s after the MPC took over: 733 s over the five runs. The age limit
  removes 17 s in which no new MPC command arrived.
* **Measurement lag.** Measured power follows the commands with a delay. The bags carry receive
  times, so the delay may sit in the battery reporting, in the command path or in both. For
  each run, the lag (0.1 s steps, within ±2 s) that maximises the correlation between measured
  and model power is estimated: 0.4–0.9 s. Measured power and pack voltage are then read that
  much later than the commands they are compared with. The 30 cm run's estimate (0.4 s, at a
  correlation of 0.75) is the least certain.
* **Model.** HoloEnergy's packaged T200 profile (Blue Robotics static bollard data, 10–20 V)
  gives each thruster's electrical input power from its command, u = (PWM − 1500 µs) / 400 µs.
  The eight powers are summed and held until the next message. Allocation is not involved,
  since the commands are per thruster.
* **Hotel load.** Measured minus model power over the reference intervals: the MPC in control,
  its eight outputs neutral for at least 2 s. The measured series is read unshifted, since 2 s
  exceeds the lag. The median is taken per light command, pooled over the runs, because the
  lights change the hotel load (about 8 W from 1300 to 1500 µs under the joystick).
  * 1250 µs: 18.4 W, from 9 intervals (0.9 s in three spells of run 23:47; 4 distinct battery
    readings, quartiles 18.3–18.9 W).
  * 1300 µs: 19.2 W, from 59 intervals (3.1 s in two spells of run 23:23 and 2.8 s in three
    spells of run 23:27; 21 readings, quartiles 18.8–20.0 W).
  * Run 23:53 and the 30 cm run have no reference interval of their own and take the value for
    their light command.
  * With spells settled for 3 s, the 1250 µs command has no reference interval. The sensitivity
    row therefore pools the two light commands.
* **Metrics.** Over the compared intervals of each run:
  * measured and predicted energy, hotel load included;
  * the propulsion-energy ratio, predicted / (measured − hotel);
  * the interval power error.

  The pooled ratio comes with two 95 % percentile bootstrap intervals (2000 resamples), both
  with the lag and the hotel load held fixed. One resamples the 31 compared MPC spells together.
  The other resamples the runs, then the spells within each drawn run. The pooled ratio is also
  recomputed with each run left out in turn. Its sensitivity is computed to:
  * a fixed lag of 0–1.2 s;
  * a 0 s or 2 s guard;
  * a ±2 W hotel error, and a hotel load from spells settled 3 s with the lights pooled;
  * a table voltage 0.1 V lower, standing for the unrecorded drop between the voltage sensor and
    the thrusters' controllers.
* **Diagnostics.** The pooled ratio is also computed separately on intervals with a command of
  |u| ≥ 0.5 and on the others, and the gains are fitted by thruster group as above.

A first version of this study fed every message to the model, joystick commands included.
Independent reviews found the two sources. They also found that, without removing the
measurement lag, push energy cut off at the handovers to the joystick inflated the ratio (1.09
against 1.04 here). The protocol above was fixed after those reviews, and the sensitivity rows
show how far its choices move the result.

## Results

Thrusters 7–8 on channels 7–8; in brackets, the number of the run's own reference intervals:

| Run | Command span (s) | Compared (s) | Lag (s) | r (lag 0 / lag) | Hotel (W) | Measured (Wh) | Predicted (Wh) | Energy error | Propulsion ratio | Ratio, hotel ±2 W | RMSE (W) | Peak (W) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 10 cm random waves, 23:23 | 275 | 148 | 0.7 | 0.85 / 0.95 | 19.2 (31) | 3.41 | 3.55 | +4.0 % | 1.05 | 1.02–1.09 | 26 | 297 |
| 10 cm random waves, 23:27 | 276 | 181 | 0.7 | 0.83 / 0.94 | 19.2 (28) | 4.06 | 4.20 | +3.6 % | 1.05 | 1.01–1.08 | 28 | 309 |
| 10 cm random waves, 23:47 | 305 | 169 | 0.9 | 0.96 / 0.99 | 18.4 (9) | 7.95 | 8.47 | +6.5 % | 1.07 | 1.06–1.09 | 42 | 655 |
| 10 cm random waves, 23:53 | 312 | 169 | 0.8 | 0.82 / 0.96 | 18.4 (0) | 7.51 | 7.45 | −0.8 % | 0.99 | 0.98–1.00 | 63 | 918 |
| 30 cm regular waves | 119 | 66 | 0.4 | 0.61 / 0.75 | 19.2 (0) | 1.00 | 1.07 | +6.7 % | 1.10 | 1.04–1.17 | 9 | 106 |
| All five | 1286 | 733 | | | | 23.93 | 24.74 | +3.4 % | 1.04 | | | |

| Pooled propulsion ratio | Value |
| --- | ---: |
| Protocol above | 1.04 |
| 95 % bootstrap: spells / runs then spells | 0.99–1.07 / 0.98–1.08 |
| Each run left out in turn | 1.02–1.06 |
| Fixed lag 0 / 0.4 / 0.8 / 1.2 s | 1.09 / 1.06 / 1.04 / 1.02 |
| Guard 0 s / 2 s | 1.04 / 1.04 |
| Hotel −2 W / +2 W | 1.02 / 1.06 |
| Hotel from spells settled 3 s, lights pooled | 1.05 |
| Table voltage 0.1 V lower | 1.03 |
| Intervals with a command of \|u\| ≥ 0.5 / the others | 1.05 / 1.02 |
| Thrusters 7–8 on channels 15–16 (rejected above) | 0.98 |

* **Under MPC control the static table predicted 1.04 times the measured propulsion energy
  pooled, and 0.99–1.10 times per run.** With the hotel load included, the predicted energy is
  −0.8 to +6.7 % from the measured one per run. The bootstrap intervals (0.99–1.07 over spells,
  0.98–1.08 over runs and spells) depend on the resampling unit. They leave out the lag, the
  hotel load and the current-sensor calibration, so they understate the uncertainty.
* **The measurement lag is the largest analysis choice.** Without removing it the pooled ratio
  is 1.09. With fixed lags of 0.4–1.2 s it is 1.06–1.02.
* **Other choices.** A ±2 W hotel error moves the pooled ratio to 1.02–1.06. Per run it moves to
  0.98–1.17, most in the short 30 cm run, where hotel energy is a third of the measured energy.
  Each 0.1 V less on the table voltage lowers the ratio by about 0.014. The guard does not
  matter.
* **Push and the rest.** Above 1600 µs the commands take only two values, 1700 and 1800 µs.
  These are set on the four horizontal thrusters together during the final push into the dock,
  so the |u| ≥ 0.5 split separates that push from the rest of the control. The push intervals
  carry 66 % of the measured propulsion energy, with a ratio of 1.05; the others give 1.02.
  The vehicle's speed during the push is not part of the comparison.
* **Interval-level errors reflect the measurement.** The battery values refresh at about 3 Hz,
  and the correlation rises from 0.61–0.96 at zero lag to 0.75–0.99 at the estimated lag. The
  interval RMSE is 9–63 W. Peaks reach 106–918 W in the compared intervals and 662–918 W over
  the whole runs. `figures/vehicle_power.*` shows the run whose ratio is the median of the five.
* **Spells.** The per-spell ratio spans 0.86–1.23. In run 23:53, 7.2 s of compared intervals
  show more power than the run's largest prediction, up to 918 W. That run also holds the
  spell with the lowest ratio, 0.86.

**Command domain.** The comparison covers a narrow range of commands. Thrusters 1–4 carry 82–93 %
of the predicted propulsion energy, with forward commands up to 1600, 1700 or 1800 µs depending
on the run (|u| ≤ 0.75, the two highest values only during the push). All reverse commands, and
all commands on thrusters 5–8, stay within 1400–1600 µs (|u| ≤ 0.25). For these commands on this
vehicle, the T200 table reproduced the measured propulsion energy within the ranges above. That
is evidence for HoloEnergy's command-to-power model, not for reverse or strong vertical
commands, nor for the simulated vehicle's hydrodynamics.

## Limits

* **Current-sensor calibration.** The result depends on the autopilot's current-sensor
  calibration, which is not documented for these runs. A scale error of a few percent in that
  calibration shifts the ratio by the same amount.
* **Voltage reference.** The table is read at the pack voltage measured by the autopilot. The
  voltage at the thrusters' controllers, lower by the wiring drop, is not recorded (−0.014 on
  the ratio per 0.1 V).
* **Hotel load.** The hotel load rests on 25 distinct battery readings from three runs, the
  1250 µs value on 0.9 s of one run. Two runs borrow it, among them the 30 cm run, recorded six
  days later. Per run, a ±2 W hotel error moves the ratio by up to 0.07 (the 30 cm run).
* **Scope.** One vehicle, one site and one kind of mission: close-range docking in waves.
* **Unknown conditions.** The thrusters' inflow and the wave forcing are unknown. The table comes
  from static bollard tests, and a propeller moving through the water draws a different power at
  the same command. The study cannot separate this effect from calibration or from differences
  between thruster units.
* **Joystick control.** Intervals under the joystick are not compared, because the mixing and the
  flight mode are not recorded.
* **What it checks.** It checks HoloEnergy's command-to-electrical-power model, not HoloOcean's
  hydrodynamics, because the commands come from the real controller and not from a simulation.

## Reproduce

```bash
uv sync --extra dev
uv run python experiments/vehicle_validation/fetch_bags.py data/external/vehicle_validation/bags
uv run --with rosbags python experiments/vehicle_validation/extract_bags.py data/external/vehicle_validation/bags data/external/vehicle_validation/csv
uv run python experiments/vehicle_validation/validate_power.py data/external/vehicle_validation/csv experiments/vehicle_validation/results
uv run --with matplotlib python experiments/vehicle_validation/make_figure.py data/external/vehicle_validation/csv experiments/vehicle_validation/results experiments/vehicle_validation/figures
```

`results/metrics.json` holds every number above, for both channel mappings; `results/summary.csv`
has one row per run and mapping.
