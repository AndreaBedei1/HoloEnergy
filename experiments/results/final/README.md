# Final results

All native runs come from commit 81b91ea with a clean tree, except five station-keeping runs added on 2026-12-16 to complete the layout matrix (EXP3-L6-STD-sway0.5, EXP3-L4-H45-sway0.5, EXP3-L8-VEC30-sway0.5, EXP4-a30-oblique0.5, EXP4-a60-oblique0.5), run from commit e6d28de with a clean tree and the same protocol. Two runs of 81b91ea were repeated at e6d28de as a control (EXP3-L8-HV-sway0.5, EXP4-a30-sway0.5): every metric is identical and the traces differ by at most 5e-14 W, so the two sets are directly comparable (the configuration SHA-256 differs only because the configuration schema gained fields in between). `final_runs.json` and `energy_verification.json` were regenerated over all 41 runs; the summaries' SHA-256 now match the archived files, which were edited after the first analysis to remove local paths. The comm matrix comes from 81b91ea; the cross-layer run started from commit b73ae9f with a clean tree. Documentation and result files were committed while it ran, so the per-strategy EnergyReports record HEAD at report time (b73ae9f, 275e226, 5d9e102) with a dirty tree; between b73ae9f and 5d9e102 the only code change is the new analysis script, which the run does not use. All runs use the drag-patched HoloOcean 2.3.0 build at 100 Hz. The experiment list and protocol are in `experiments/README.md`; EXP11–EXP14 record their own commit.

| Path | Content | Producer |
| --- | --- | --- |
| `native/EXP*/<label>.summary.json` | per-run summary, configuration SHA256, evidence, EnergyReport, provenance | `experiments/run_final_experiments.py` |
| `native/EXP*/<label>.trace10.jsonl.gz` | 0.1 s trace (every 10th tick) | same |
| `final_runs.{json,csv}` | one row per run: energies, steady state, feasibility, tracking, Unreal damping share | `experiments/analyze_final_experiments.py` |
| `energy_verification.json` | independent recomputation of every energy from the 100 Hz traces (tolerance 1e-9 relative) | `experiments/verify_final_energy.py` |
| `backend/` | EXP1 backend checks: patched build (PASS) and unpatched control build (FAIL, drag ×0.01) | `tools/check_holoocean_backend.py` |
| `comm_matrix.json` | EXP7, 9 configurations × 20 seeds | `experiments/run_comm_matrix.py` |
| `crosslayer.json` | EXP7 cross-layer, 8 strategies | `experiments/run_crosslayer.py` |
| `sensitivity.json` | EXP10 parts 1–4 | `experiments/run_sensitivity.py` |
| `tool_comparison.json` | constant-power and speed-cubic baselines on the same missions | `experiments/run_tool_comparison.py` |
| `decision_case.json` | EXP11, decision case on the 77 s mission | `experiments/run_decision_case.py` |
| `decision_case2.json` | EXP12, 60-minute inspection decision case (commit 5d17042, clean) | `experiments/run_decision_case2.py` |
| `trace_baseline.json` | EXP13, trace-integration baseline with the recorded-voltage control | `experiments/run_trace_baseline.py` |
| `native/EXP14/torpedo_cruise.json` | EXP14, TorpedoAUV cruise with the REMUS-derived proxy | `examples/native_torpedo_cruise.py` |

The 100 Hz traces (74 MB) are not committed. Each summary records their SHA256 (`traces.full_per_tick`),
and rerunning the same commit regenerates them.
