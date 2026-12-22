# Evidence and provenance

Every electrical parameter HoloEnergy ships is an evidence record that cites its source and the
place in the source where the value was read. A run reports how much of its energy rests on
each grade of evidence, which contributions are open, and which conclusions the evidence
supports. This document describes the registry, the per-run audit, the energy intervals and the
decision functions.

## 1. Registry

`holoenergy/evidence/data/` holds `sources.yaml` (datasheets, papers, datasets, simulator
source, user entries), `literature.yaml` (literature index, hashes only) and
`parameters/*.yaml` (records; a parameter file may declare its own `sources:`).
`holoenergy.evidence.default_registry()` loads them; `holoenergy evidence <record|component|profile>`
prints a record, the records of a component or the evidence of a packaged profile.

A record has `id, component, quantity, unit`, a value (`value`, or `value_min`/`value_max`, or
a packaged `dataset`), and `bound, relation, grade, sources, location, conditions, derivation,
uncertainty, notes`.

| Field | Values |
| --- | --- |
| `bound` | `exact`, `measured_mean`, `typical`, `nominal`, `upper_bound`, `lower_bound`, `range`, `budget`, `derived` (with `derivation`), `unknown` |
| `relation` (of the value to the configured item) | `exact`, `representative`, `proxy`, `user`, `unsupported` |
| `grade` | A–D, capped by the relation |
| `location` | `page, section, table, figure, equation, line, sheet, note` |
| `status` | `configured`, or `unconfigured` when no value exists (`value: null`) |

**Evidence grades.** A: exact vehicle or component, experimental or primary manufacturer
evidence. B: strong evidence for a representative real component or a closely matching
vehicle. C: literature proxy or incomplete mapping. D: user-defined, unsupported or
unconfigured. The relation caps the grade (`exact` → A, `representative` → B, `proxy` → C,
`user` and `unsupported` → D), so a proxy is never registered as grade A and is never upgraded.

**Unknown stays unknown.** A quantity without a defensible value keeps `value: null` and
`status: unconfigured`. A component state linked to such a record is excluded from the bus and
listed as an incomplete load; nothing is filled with a default.

**Units.** `holoenergy.units` (`to_si`, `convert`, `unit_kind`, `Quantity`, `dbm_to_watt`,
`watt_to_dbm`, `celsius_to_kelvin`) validates record units. Levels such as dB re 1 µPa or dBm
transmit levels are not electrical power; `C` is rejected as ambiguous (coulomb or Celsius).

## 2. Linking a configuration to evidence

Component states link a record with `{evidence: <record id>, use: value|value_min|value_max}`
([configuration.md](configuration.md#5-components-and-power-states)). Vehicle-level quantities
are linked in the configuration's `evidence` block:

| Key | Content |
| --- | --- |
| `propulsion`, `battery_losses`, `converters`, `hotel_constant`, `geometry` | `{record, relation}` |
| `actuators` | `{<actuator id>: {record, relation}}`; the record must be actuator evidence |
| `vehicle_relation` | relation of the configured vehicle to the evidence |
| `double_counting` | `warn` (default) or `error` ([double_counting_policy.md](double_counting_policy.md)) |
| `sources`, `records` | the user's own sources and records, validated like packaged ones; ids may not reuse packaged ids |
| `dynamics` | `source` (`simulator_literal`, `published_measurement`, `identified_model`, `proxy`, `unsupported`), `records`, `external_consistency` (`consistent`, `weak`, `conflicting`, `not_assessed`), `validation` (`validated`, `partial`, `absent`), `notes`; default `unsupported`, `not_assessed`, `absent` |

From Python the same links are made with `Ref`, `EvidenceSourceSpec` and `EvidenceRecordSpec`
([configuration.md](configuration.md#12-python-builder)).

## 3. Per-run evidence audit

`env.energy.summary()["evidence"]` and `EnergyReport.evidence` report:

* energy (Wh and %) per grade, for the electrical models only;
* the share computed from published upper bounds and the share derived from proxies;
* unconfigured loads and components without a record;
* the grade and record of every actuator;
* `dynamics_evidence`: the dynamics labels above and the share of energy that follows the
  simulated dynamics, kept apart from the electrical grades (vehicle hydrodynamics are owned by
  the simulator);
* double-counting warnings and stale links;
* `scientific_warnings`, each with its kind, subject, energy and effect:

| Kind | Effect on the estimate |
| --- | --- |
| `unknown` | excluded from the bus: the estimate is low by an unknown amount |
| `grade_D` | user value or placeholder without published evidence |
| `proxy` | evidence for a different but related device or condition |
| `upper_bound_only` | published maximum used as the value: biases the estimate upward |
| `supply_domain_mismatch` | device supply domain does not contain the bus voltage |
| `conversion_unverified` | conversion loss not modelled |
| `voltage_independent_table` | actuator table used outside its measured voltage range |

**Stale links.** When a configured value no longer matches the record its profile links to
(for example a user override of `battery.internal_resistance_ohm`, or replaced actuator
tables), the link is dropped, that energy is graded D and a warning names it.

The grade distribution describes provenance; it is not a confidence interval.

## 4. Energy intervals

`holoenergy.uncertainty.energy_intervals`, also available as `EnergyReport.intervals`,
propagates the published ranges and bounds of the parameters a run actually used to the
terminal energy, on the bus side (each load divided by the efficiency of its rail):

* `terminal_energy_Wh`: `nominal`, `low`, `high`, `open_low`, `open_high`,
  `unknown_contributions`;
* per contribution: device, state, rail, record and bounds;
* `rail_efficiency`, `rail_verified`, battery losses and the open-circuit-voltage evidence.

A side without a published bound stays open and is listed in `open_low` or `open_high`; no
distribution is assumed. A power without a lower bound is taken at zero (it cannot be
negative). Unconfigured loads and unverified conversion open the upper side.

## 5. Decisions supported by the evidence

`holoenergy.assess_energy_requirement(report, max_energy_wh, *, propulsion_factor_range=None,
dynamics_source=None, assume_verified=(), min_grade=None, dynamics_policy="conditional")`
assesses "terminal energy ≤ limit":

| Verdict | Meaning |
| --- | --- |
| `SUPPORTED_PASS` | the supported upper bound exists and is within the limit |
| `SUPPORTED_FAIL` | the supported lower bound already exceeds the limit |
| `INDETERMINATE` | the evidence admits both outcomes |

Propulsion has no published uncertainty: it enters at its nominal value (the result says so)
unless `propulsion_factor_range` gives a defensible range, for example from alternative
published hydrodynamics named in `dynamics_source`. `dynamics_policy="strict"` refuses a
supported pass when the dynamics evidence is not validated and no range is given.
`assume_verified` (`"payload"`, `"hotel"`) treats a rail's conversion as verified and records
this assumption. `min_grade` (for example `"B"`) opens the bounds of every contribution graded
below it.

`holoenergy.compare_energy(report_a, report_b, *, tolerance=1e-9, min_grade=None,
dynamics_policy="conditional")` compares two runs of the same mission on the bus side.
Contributions identical in both runs (same device, state, record, energy, bounds and
conversion) cancel; the others enter with their supported interval. Verdicts:
`A_LOWER_SUPPORTED`, `B_LOWER_SUPPORTED`, `RANKING_NOT_SUPPORTED`, `NO_DIFFERENCE`. When the two
runs use different battery voltage models, a propulsion difference that rests on a grade-D
open-circuit curve is not supported. With `dynamics_policy="strict"`, unless both runs carry
validated dynamics evidence, propulsion has no upper bound: identical propulsion still cancels,
but a propulsion difference cannot support a ranking. The default `"conditional"` keeps the
simulated propulsion and records that assumption. The web application's run comparison applies
the policy chosen in the project's assessment settings.

## 6. Run provenance and reports

Every run records, in memory and in the log sidecar: UTC time, run UUID, package, Python and
HoloOcean versions, Git commit and dirty state, scenario, the fully resolved configuration and
its hash, profile hashes, input hashes, seed, remaining placeholders and declared calibration
status; closing the run adds the output hash and whether it ended complete or partial.
`env.energy.report()` returns an `EnergyReport`; `holoenergy compare a.json b.json` and
`holoenergy.report.compare_runs` tabulate saved reports side by side. Native runs add the
simulator identity (executable, PDB and package hashes, build manifest) and instance isolation
([native_runs.md](native_runs.md)).
