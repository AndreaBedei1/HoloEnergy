# Reproducing results

How the native HoloOcean and DESERT results in [`experiments/results`](../experiments/results)
are produced and how to reproduce them without disturbing other simulations on the same
machine. The list of experiment scripts and their outputs is in
[`experiments/README.md`](../experiments/README.md); the scripts that produce the figures and
numbers cited in the article are in [`experiments/article`](../experiments/article).

## 1. Interpreters

* `uv run python` (the locked HoloEnergy environment): offline campaigns, analysis, figures and
  the web application.
* `$py`, the Python of the environment where HoloOcean 2.3.0 is installed (with HoloEnergy
  installed in it, and `holo_desert` for the communication experiments): every command that
  starts HoloOcean or talks to DESERT.

## 2. Verified backend (required for quantitative runs)

1. Build separate packages with the drag-units patch and an unpatched control
   ([holoocean_patched_build.md](holoocean_patched_build.md)).
2. Check the patched package at 100 Hz before any experiment:

   ```powershell
   $after = '<build-root>/packages/patched-after/Ocean/Windows/Holodeck/Binaries/Win64/Holodeck.exe'
   & $py tools/check_holoocean_backend.py --binary $after --source-dir <build-root>/src/after --ticks-per-sec 100 --output experiments/results/native/backend/check_patched_after.json
   ```

   Required: `PASS`, drag observed/expected 1.000000 (current and still water), physics/client
   step 1.000000. The campaign scripts refuse a package without a build manifest that records
   the patch, and a source tree without the unit conversion.
3. Use 100 Hz (`dt = 0.01 s`). Rates below 30 Hz are never used for quantitative results
   ([holoocean_backend.md](holoocean_backend.md#4-physics-time-step)).

## 3. Running next to other HoloOcean instances

HoloOcean 2.3 on Windows opens no TCP port for its client channel: each process is identified
by a UUID that names its shared-memory blocks and semaphores. HoloEnergy therefore:

* inspects running `Holodeck.exe` processes first and never touches processes started from
  other packages;
* gives every process it starts a fresh `uuid4` (`holoenergy.native.backend.make_env`,
  `tools/holoocean_backend.py`) and runs it from its own package directory, so logs and `Saved/`
  state are never shared with another installation;
* never launches the installed package (`%LOCALAPPDATA%/holoocean/2.3.0`) from the campaign
  scripts, and refuses it, and any `holoocean_patched_root*` directory, in the web application
  launcher;
* closes every process it starts in a `finally` block (the launcher additionally uses a
  Windows Job Object, see [app/native_missions.md](app/native_missions.md)).

The physics is synchronous and fixed-step, so wall-clock speed (which depends on machine load)
does not change the results.

## 4. DESERT engine

`holo_desert` would start (or reuse) its own Compose service on port 5555 when no healthy
engine answers. To avoid recreating another user's container, HoloEnergy uses its own engine
container on a non-default port and always connects with `manage_engine=False`:

```bash
docker run -d --init --name holoenergy-desert-5571 --label owner=holoenergy --cpus=2 --memory=2g -p 127.0.0.1:5571:5555 holo-desert-engine:4.0.0-v2
```

The image `holo-desert-engine:4.0.0-v2` is the engine `holo_desert` builds from
`uwsignet/desert:4.0.0` (`holo-desert engine up` in HoloWithDesertCommunications). The engine
fingerprint reported by the container must equal the one of the installed `holo_desert`
package:

```powershell
& $py -c "from holo_desert.desert_adapter.backend import DESERTAdapter as D; from holo_desert.resources.docker.stack_builder import engine_fingerprint as f; print(D(port=5571).health_info()['engine_fingerprint'], f())"
```

Check that energy accounting does not perturb the network simulation, then remove only this
container when done:

```powershell
& $py tools/check_desert_noninterference.py --mode native --port 5571 --output <scratch>/desert_noninterference.json
docker rm -f holoenergy-desert-5571
```

## 5. Commands

Pass a scratch location to reproduce without overwriting committed results: `--output-dir` and
`--full-trace-dir` (native campaign), `--output-dir` (final experiments, their analysis,
figures), `--output` (offline campaign, energy recomputation, DESERT check).

```powershell
# Final experiment set (experiments/results/final); requires a clean working tree
& $py experiments/run_final_experiments.py --binary $after --source-dir <build-root>/src/after --list
& $py experiments/run_final_experiments.py --binary $after --source-dir <build-root>/src/after --output-dir <scratch>
uv run python experiments/analyze_final_experiments.py --results-dir <scratch>/results --output-dir <scratch>
uv run python experiments/verify_final_energy.py --final-dir <scratch> --output <scratch>/energy_verification.json
uv run python experiments/make_final_figures.py --output-dir <scratch>     # default docs/figures/final

# Communication energy and cross-layer runs (DESERT engine on port 5571)
& $py experiments/run_comm_matrix.py --port 5571
& $py experiments/run_crosslayer.py --binary $after --port 5571

# Offline studies on archived traces (no simulator)
uv run python experiments/run_offline_campaign.py --output <scratch>

# Ready scenarios of the web application, one HoloOcean run each
uv run python tools/run_benchmark.py
```

Full per-tick traces are written outside the repository (`logs/`, not committed); every
summary records their SHA256, and 0.1 s traces are committed next to the summaries.
[`experiments/results/final/README.md`](../experiments/results/final/README.md) lists each
result file and the script that produced it. The figure generator writes a manifest with the SHA256 of each input file.

## 6. Reproducibility record

Each native `*.summary.json` stores: HoloEnergy version and Git state; backend identity
(executable and PDB SHA256, package configuration SHA256, build manifest with the HoloOcean
commit and the patch SHA256, toolchain); the source parameters used for the chain closure;
physics rate; instance isolation; scenario; controller gains (a demonstration policy, not
calibrated); evidence registry version and size; the run specification (layout, mapping,
current, plan, payload suite, battery changes); and the random seed (none: plan and controller
are deterministic). DESERT outputs store the `holo_desert` version, the engine port, the
scenario including its RNG seed, and the traffic definition. Runs started from the web
application store the same identity in `native.json` ([app/native_missions.md](app/native_missions.md)).
