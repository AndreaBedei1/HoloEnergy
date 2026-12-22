# HoloEnergy

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25523601.svg)](https://doi.org/10.5281/zenodo.25523601)

[![CI](https://github.com/AndreaBedei1/HoloEnergy/actions/workflows/ci.yml/badge.svg)](https://github.com/AndreaBedei1/HoloEnergy/actions/workflows/ci.yml)
[![Python 3.10–3.13](https://img.shields.io/badge/python-3.10%E2%80%933.13-blue)](pyproject.toml)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-green)](LICENSE)
[![Release](https://img.shields.io/github/v/release/AndreaBedei1/HoloEnergy)](https://github.com/AndreaBedei1/HoloEnergy/releases)

**Energy-aware mission simulation for underwater robots, built on
[HoloOcean](https://byu-holoocean.github.io/holoocean-docs/v2.3.0/).**

HoloEnergy is a Python framework that adds an electrical model to HoloOcean. At every simulator
step it converts the commanded thrust into thruster and device power, draws that power from a
battery model, and feeds the battery's voltage and current limits back into the thrust the
simulator applies. Communication energy is taken from network events simulated by
[DESERT Underwater](https://github.com/signetlabdei/DESERT_Underwater). Every parameter is linked
to a documented source with an evidence grade; uncalibrated placeholders are flagged with a
warning.

![Results of a dam-inspection mission in the HoloEnergy web application](docs/figures/app_results.png)

## Features

- **Configurable vehicles**: actuators with arbitrary position and direction, wrench allocation,
  thruster power tables, devices with power states, supply rails.
- **Battery models**: energy bucket (L0) or equivalent circuit (L1 series resistance, L2 with RC
  branches) with current limit and thermal node, in closed loop with the simulated dynamics.
- **Communication energy**: transmit, receive and listening intervals of DESERT modems, charged to
  the same battery without altering the network simulation.
- **Parameter provenance**: graded evidence records (A–D), energy intervals and verdicts on whether
  a requirement or a comparison is supported.
- **Web application**: configure robot, equipment and mission, run it in HoloOcean, inspect and
  compare the energy per subsystem, device, actuator and phase.
- **Hardware library**: 63 packaged thrusters, sensors, computers, modems and batteries, each with
  its sources. Python API and command line for scripted studies.

<table>
  <tr>
    <td width="50%"><img src="docs/figures/app_mission.png" alt="Mission planning page with phases and route"></td>
    <td width="50%"><img src="docs/figures/app_energy.png" alt="Energy breakdown by subsystem, device, actuator and phase"></td>
  </tr>
  <tr>
    <td align="center"><sub>Mission planning</sub></td>
    <td align="center"><sub>Where the energy goes</sub></td>
  </tr>
</table>

## Requirements

| Use | Requirements |
| --- | --- |
| Energy model, Python API, command line | Python 3.10–3.13, NumPy ≥ 1.24, PyYAML 6 (any OS) |
| Native missions and web application runs | Windows 64-bit, GPU, HoloOcean 2.3.0 with the drag correction in [`patches/`](patches) |
| Communication energy (optional) | [`holo_desert`](https://github.com/AndreaBedei1/HoloWithDesertCommunications) 1.2.0 ([doi:10.5281/zenodo.25526110](https://doi.org/10.5281/zenodo.25526110)), DESERT Underwater 4.0 in Docker |

## Installation

**Energy model only:** use a Python 3.10–3.13 environment.

```bash
git clone https://github.com/AndreaBedei1/HoloEnergy.git
cd HoloEnergy
python -m pip install -e .
```

**With HoloOcean (Windows).** HoloOcean 2.3.0 applies 1 % of the drag force its vehicle model
declares ([details](docs/holoocean_backend.md)). The installer of
[HoloOcean-Research-Patches v1.2.0](https://github.com/AndreaBedei1/HoloOcean-Research-Patches/releases/tag/v1.2.0) ([Zenodo archive](https://doi.org/10.5281/zenodo.25521993)) builds a
corrected copy in a new folder with its own Python environment, leaving any existing installation
untouched. It needs Git, Python 3.12, Unreal Engine 5.3, Visual Studio 2022 with the C++ desktop
tools and HoloOcean 2.3.0 access ([HoloOcean installation guide](https://byu-holoocean.github.io/holoocean-docs/v2.3.0/usage/installation.html));
`install.py --check` reports what is missing.

```powershell
# 1. Corrected HoloOcean backend
git clone https://github.com/AndreaBedei1/HoloOcean-Research-Patches.git
cd HoloOcean-Research-Patches; git switch --detach v1.2.0
py -3.12 install.py --check
py -3.12 install.py --profile drag --output ..\holoocean-drag
cd ..

# 2. HoloEnergy in the backend's Python environment
git clone https://github.com/AndreaBedei1/HoloEnergy.git
cd HoloEnergy
$py = (Resolve-Path ..\holoocean-drag\.venv\Scripts\python.exe).Path
& $py -m pip install -e .
& $py -m holoenergy.cli setup-backend ..\holoocean-drag
& $py -m holoenergy.cli check-backend      # must print PASS
```

`setup-backend` checks the build receipt and writes the interpreter and executable paths to
`holoenergy.local.json`; `check-backend` measures the drag the executable applies. Manual build:
[docs/holoocean_patched_build.md](docs/holoocean_patched_build.md).

**Communication energy (optional).** DESERT runs in its own container on port 5571:

```powershell
& $py -m holoenergy.cli setup-backend ..\holoocean-drag --with-desert
& ..\holoocean-drag\.venv\Scripts\holo-desert.exe engine up     # builds the engine image
& ..\holoocean-drag\.venv\Scripts\holo-desert.exe engine down
docker run -d --init --name holoenergy-desert-5571 -p 127.0.0.1:5571:5555 holo-desert-engine:4.0.0-v2
```

## Quick start

**Web application:**

```bash
holoenergy-dashboard --open        # http://127.0.0.1:8765/
```

A project goes through five stages (Robot, Equipment, Mission, Simulation, Results); ready-made
missions in four HoloOcean worlds are available from the Mission page
([guide](docs/ui_quickstart.md)). Without HoloOcean the application still opens, edits projects
and shows saved results.

**Python library** (runs without a simulator, using a stand-in backend):

```python
from holoenergy import EnergyAwareEnv


class NullBackend:
    """Stands in for HoloOcean: accepts actions, simulates no motion."""

    def step(self, action):
        return {}

    def reset(self):
        return {}


contract = {"agent_type": "BlueROV2", "control_scheme": 0, "action_units": "force_N",
            "thruster_count": 8, "dt_s": 0.01}
with EnergyAwareEnv(NullBackend(), vehicle_profile="bluerov2-heavy",
                    control_contract=contract) as env:
    for _ in range(1000):                  # 10 s at 100 Hz
        state = env.step([10.0] * 8)       # thruster forces, N
    report = env.energy.report()

print(state["Energy"]["voltage_V"], report.terminal_energy_Wh)
```

With HoloOcean, pass the HoloOcean environment instead of `NullBackend()`: every observation gains
an `"Energy"` entry. Further examples (custom vehicles, batteries, layouts, modems) are in
[`examples/`](examples); `holoenergy profiles` lists the packaged hardware.

## Reproducing the results

The experimental datasets and scripts used to evaluate the software are listed below.
The source of the article is maintained separately.

| Study | Data | Procedure |
| --- | --- | --- |
| Battery models against measured cell data | [results](experiments/battery_validation/results) | [battery validation](experiments/battery_validation/README.md) |
| Propulsion model against measured BlueROV2 Heavy data | [results](experiments/vehicle_validation/results) | [vehicle validation](experiments/vehicle_validation/README.md) |
| Battery limits, propulsion configurations, payload scheduling and communications | [results](experiments/results/final) | [experiments](experiments/README.md) |
| Inspection energy assessment | [decision_case2.json](experiments/results/final/decision_case2.json) | [experiments](experiments/README.md) |
| Reference missions and application example | [run_numbers.json](experiments/article/run_numbers.json), [application workspace](experiments/article/app_figures) | [native missions](docs/native_runs.md) |

The per-tick traces and reference mission run reports are provided as assets of the
[software release](https://github.com/AndreaBedei1/HoloEnergy/releases).
Their provenance identifies the original experiment commits and simulator build.

**Scope.** The battery and propulsion models are checked against public measurements; vehicle
hydrodynamics are HoloOcean's own and have not been compared with a measured mission, so results
are best used to compare configurations and missions ([verification](docs/verification.md)).

## Documentation

- [Documentation index](docs/README.md)
- [Web application](docs/ui_quickstart.md) and [native missions](docs/app/native_missions.md)
- [Configuration reference](docs/configuration.md) and [evidence and sources](docs/evidence.md)
- [HoloOcean backend](docs/holoocean_backend.md) and [verification](docs/verification.md)

## Citation and licence

If you use HoloEnergy, please cite the software with its version ([CITATION.cff](CITATION.cff); release
all versions are archived at Zenodo, [doi:10.5281/zenodo.25523601](https://doi.org/10.5281/zenodo.25523601)) and
cite [HoloOcean](https://byu-holoocean.github.io/holoocean-docs/v2.3.0/) and
[DESERT Underwater](https://github.com/signetlabdei/DESERT_Underwater) where you use them.

HoloEnergy is released under the [MIT licence](LICENSE); [NOTICE](NOTICE) lists third-party data and
their terms. HoloOcean and DESERT Underwater are installed separately under their own licences and
are not redistributed; [`patches/`](patches) contains only diffs of HoloOcean's MIT-licensed source.
