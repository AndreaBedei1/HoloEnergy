# Web application: quick start

The application runs on your machine and talks to the Python package. It holds no energy model
of its own: every value comes from the same API a script would call. Every run is a HoloOcean
run: the robot you configure is driven in the simulator with the HoloEnergy energy model in the
loop. There is no offline analysis in the application.

## Start it

Run it from the Python environment where HoloEnergy is installed:

```powershell
uv run holoenergy-dashboard --workspace my_work --open
```

- `--workspace <folder>`: holds `projects/` and `runs/`. Without it the application uses
  `holoenergy_workspace` in the current folder. `--runs <folder>` puts the runs elsewhere.
- `--port 8765` (default): the address of the application, `http://127.0.0.1:8765`.
- `--host <IPv4 address>`: serve on one address of this machine instead of 127.0.0.1, to use
  the application from other computers. There is no login: anyone who reaches the address can
  run missions, so allow it only from trusted networks with a firewall rule.
- `--telemetry-port 8766` (default): the UDP port on which the HoloOcean runner streams live data.
- `--holoocean-package <folder>`: read the installed worlds from a specific HoloOcean package.
- `--open`: open the application in your browser.

## Configure the local paths (once)

To run HoloOcean the application needs two paths that belong to your machine. Set them as
environment variables, or in a file:

- `HOLOENERGY_HOLOOCEAN_PYTHON`: the Python interpreter of the environment where HoloOcean is
  installed.
- `HOLOENERGY_HOLOOCEAN_BINARY`: the executable of the (patched) HoloOcean package.

Or copy `holoenergy.local.example.json` to `holoenergy.local.json` in the repository root and
fill in `holoocean_python` and `holoocean_binary`. For a backend installed by
HoloOcean-Research-Patches, `python -m holoenergy.cli setup-backend <installation folder>` writes
both from the installation receipt; environment variables, when set, take precedence over the
file. That file is ignored by git. Without these
paths the application still opens, but the Simulation stage cannot start a run.

## Projects

A **project** is one robot, its equipment, a mission and its runs. Every change is saved at once
(the header says *Saved*). The project name in the header opens the project menu: new, open,
rename, delete, export, import and **Duplicate as variant** (a copy to try an alternative and
compare it later). **Previous results** (next to it, shown once the project has runs) opens
earlier runs, one at a time.

The five stages are in the bar under the header, in order: **Robot, Equipment, Mission, Simulation, Results**.
Each shows its status (to do, needs attention, error, done) and the header suggests the next
action. The ticks on Simulation and Results appear only after a run of the current project
configuration: changing the robot, equipment or mission makes older runs "previous results".

## 1. Robot

The base robot is **BlueROV2 Heavy** (the simulator's own 8-thruster geometry). **Customize
configuration** makes an editable copy: each actuator has a name, a thruster model (or your own
maximum thrust, power and supply range, recorded as user supplied), a position and an
orientation, and the schematic follows every change. The battery is a library pack or your own.

## 2. Equipment

Search the catalogue or filter by category, then **Add**. The same item can be installed several
times; each instance has its own name, initial state and rail. The rail selector shows the
voltage the device needs and what the rail supplies; an incompatible device gets a one-click
fix. **Source** shows the evidence behind each number. Custom hardware is recorded as user
supplied and never reported as measured.

## 3. Mission

Choose how the vehicle is driven. The Mission stage has no run button: it only prepares what the
Simulation stage will run.

- **Pilot it yourself**: pick the HoloOcean world and the start position; you drive with a
  gamepad or the keyboard during the run.
- **Own waypoints**: set the world and start pose, then build phases (hold, go to waypoint,
  change depth, transit, return to start, drift, manual), how each ends and the equipment
  states it sets.
- **Ready scenario**: one of four, with world and route set for you (it replaces the project's
  world, start pose and phases): Dam inspection, Seabed survey, Pier inspection and
  Out-and-back transect (the lightest world). **Edit as my own plan** turns it into your
  waypoints. A scenario verified in native HoloOcean runs (collision sensor and range rays, see
  `tools/verify_scenarios.py`) is marked *verified in HoloOcean*. If a ready scenario is updated
  after you set it up, Mission and Simulation say so and **Use the updated scenario** applies the
  new start and route (nothing is changed without that click).

### Communications (only with a modem installed)

Without a modem on the robot this section does not exist and DESERT is never contacted. With an
acoustic, optical or radio (EM) modem the section offers:

- **Send messages during the run** (off by default). Off: the modem consumes the state each
  phase gives it (OFF, SLEEP, LISTEN…), like any other device.
- On: modem, message size (bytes), time between messages, the fixed destination position and
  the phases during which messages are sent (for piloting: *Send messages while I pilot*).
  *Advanced network settings* hold the MAC protocol available for that medium, acknowledgements
  and the DESERT engine port (default 5571, HoloEnergy's engine; holo_desert's default 5555 is
  refused).

With messages on, the run is coupled to DESERT (holo_desert `NetworkSession`): DESERT advances
one HoloOcean step at a time with the vehicle position HoloOcean measures, and the modem's energy
comes from the transmissions and receptions DESERT reports plus listening in between, using the
installed modem's electrical profile, on the same battery as everything else. The modem's
per-phase states are then not used (no double counting). Optical links are limited to 0–20 m
depth (DESERT's optical noise table). HoloEnergy never starts or stops the engine: start it once
with Docker (the image is built by HoloWithDesertCommunications' `holo-desert engine up`):

```bash
docker run -d --init --name holoenergy-desert-5571 --label owner=holoenergy -p 127.0.0.1:5571:5555 holo-desert-engine:4.0.0-v2
```

If no engine answers on the port, Readiness blocks the run and says so; if the engine stops
during a run, the run fails with that error and keeps its partial result. No fixed-power
substitute is ever used in its place.

## 4. Simulation

One run button; its label follows the Mission mode (*Start piloting in HoloOcean*, *Run the
ready scenario in HoloOcean* or *Run my mission in HoloOcean*). HoloOcean runs in the
background (no window opens) and the live view shows the vehicle as HoloOcean sees it, next to
the battery and the route: "Loading HoloOcean…" while the world opens, then the image updated
several times a second. The option *Watch HoloOcean live on this page* (on by default; always
on for piloting) can be switched off for automatic runs: no image, as fast as possible. With the
image on, HoloOcean renders every step at low quality, which slows the run; the physics step and
the energy do not depend on this option. Only one run at a time.

Loading a HoloOcean world can take minutes; the runner waits up to 600 s before giving up. The
**Readiness** list shows what blocks a run (each with a link to the stage that fixes it) and what
needs attention. The live view shows the phase, simulation time, battery charge, power, voltage
and current, and the power of propulsion, equipment and communications. **Stop and save** keeps
a partial result.

Piloting reads a gamepad (standard mapping: left stick surge/sway, right stick heave/yaw) or
the keyboard (W/S, A/D, R/F, Q/E; Space stops). A disconnected gamepad sends a neutral command
at once.

## 5. Results

Summary tiles (energy, remaining charge, average and peak power, minimum voltage, duration);
for HoloOcean runs the **Route** panel (planned route and the recorded track seen from above,
same scale on both axes, start A and the end marked, plus the depth over time); power,
cumulative energy, charge and voltage over time; and the energy by subsystem, device, actuator
and phase. A robot with a modem adds **Communications**: communication energy, average and peak
communication power, share of the mission energy and the energy per modem state (the DESERT
event log is saved with the run as `desert_events.zip`). A missing value reads *unavailable*,
never 0. The track is drawn only from the run's own samples and is broken, never joined, where
the position jumps farther than the vehicle could have moved (a reset or respawn).

- **Run** picker and **Previous results** switch between the project's runs.
- **Compare with another run** (same project or its variants) reports the differences.
- **Delete run** removes a run and its files after confirmation; this cannot be undone.
- **Download technical notes**: each run has a notes document with provenance, evidence and
  limits, instead of showing them on screen.

## Where runs are saved

Each run is a folder under `<workspace>/runs/` (or the `--runs` folder); projects are under
`<workspace>/projects/`. Deleting a project keeps its runs.

More on how native runs work: [app/native_missions.md](app/native_missions.md).
