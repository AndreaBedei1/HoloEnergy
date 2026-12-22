# Live telemetry and the local server

`holoenergy-dashboard` is a local server built on the Python standard library. It serves the
web application ([ui_quickstart.md](ui_quickstart.md)) and receives live telemetry over UDP.
Any `EnergyAwareEnv` can publish to it, not only runs started from the application. The
telemetry is a read-only view of the rows HoloEnergy computes; it does not change the time
step, the commands or the energy accounting.

## Server

```powershell
holoenergy-dashboard --port 8765 --telemetry-port 8766 --history-seconds 120 --open
```

| Option | Meaning |
| --- | --- |
| `--port` | HTTP port (default 8765, address `http://127.0.0.1:8765`) |
| `--telemetry-port` | UDP port for telemetry (default 8766) |
| `--history-seconds` | simulated seconds kept for the live charts (default 120) |
| `--workspace`, `--runs` | folders of projects and runs of the application |
| `--reports` | folder of saved `EnergyReport` JSON files listed side by side (`GET /api/reports`) |
| `--holoocean-package` | HoloOcean package folder used to list the installed worlds |
| `--open` | open the application in the browser |

The server keeps the latest sample and a bounded history (the last `--history-seconds` of
simulated time, at most 2400 samples); a new run or episode clears it. `GET /api/state` returns
the latest row, the history and a status: `waiting`, `live`, `reset`, `disconnected` (no sample
for 3 s) or `ended`. The application's Simulation stage reads it for its live view.

## Publishing telemetry

Enable it in the configuration:

```yaml
telemetry: {enabled: true, port: 8766, publish_hz: 10}
```

or pass a publisher to the wrapper (a shared publisher is closed together with the wrapper):

```python
from holoenergy import EnergyAwareEnv
from holoenergy.telemetry import TelemetryPublisher

with TelemetryPublisher(port=8766, publish_hz=10) as telemetry:
    env = EnergyAwareEnv(backend, config=config, control_contract=contract, telemetry=telemetry)
```

The publisher sends JSON datagrams (`schema_version: 1`, `event`, `energy`) to `127.0.0.1` with
a non-blocking socket and no thread in the simulation loop. The rate is limited in wall-clock
time (default 10 Hz, at most 100 Hz), independent of the simulated step. A datagram larger than
60000 bytes, or a socket error, increments a `dropped` counter; the physics step continues.
`reset` and `end_mission` events bypass the rate limit, and the final event carries the last
row and the complete summary. The evidence summary is computed only when a sample is actually
sent, never per tick. Telemetry is separate from accounting: a lost datagram loses no energy,
and the full data remain in the run log.

Each sample carries the energy row: battery state of charge, voltage, current, terminal power,
battery and water temperature, remaining energy and battery state; power and energy by category
(propulsion, sensors, compute, communications, auxiliaries, converter and battery losses); per
actuator the original command, the applied effort and the power; requested, allocated and
applied body wrench and residuals in wrench mode; component states and power; the mission
phase; endurance estimates; and the evidence summary. Missing optional channels are absent,
never zero.

## Demonstration script

```powershell
python examples/realtime_energy_demo.py --backend synthetic --steps 600 --hold-seconds 30
& $py examples/realtime_energy_demo.py --backend holoocean --steps 600 --current 0.3 --hold-seconds 30
```

The script starts a server (unless `--no-dashboard`), runs the configured BlueROV2 profile with
a temporary 8 A current cap so that a power-limited phase is visible, writes its log under
`--output-dir` (default `logs/`), and keeps the server open for `--hold-seconds` after the
mission. `--backend synthetic` replays commands without vehicle dynamics (a software test of
the display); `--backend holoocean` needs the HoloOcean environment, `--current` applies a
native world-X current. `--no-pacing` runs faster than real time.

## Overhead

The cost of the energy layer and of telemetry is measured, not assumed:
`experiments/benchmark_native_overhead.py` steps the same HoloOcean scenario with and without
HoloEnergy in separate simulator processes. Results depend on the machine and its load.
