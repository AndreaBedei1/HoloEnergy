"""Comparison of two runs: numeric differences, feasibility against the battery's rated
energy (:func:`holoenergy.decision.assess_energy_requirement`) and the evidence-supported
conclusion (:func:`holoenergy.decision.compare_energy`)."""

from __future__ import annotations

from .errors import CONFIG_ERRORS, error, is_number, plain
from .results import SUBSYSTEMS, clean

# The application's words for the verdicts of :mod:`holoenergy.decision` (the evidence
# intervals behind them go into the technical notes, not on screen).
VERDICTS = {
    "A_LOWER_SUPPORTED": "{a} uses less energy than {b}.",
    "B_LOWER_SUPPORTED": "{b} uses less energy than {a}.",
    "RANKING_NOT_SUPPORTED": "Too close to call: the difference is within the uncertainty of "
    "the hardware values.",
    "NO_DIFFERENCE": "No difference: both runs use the same energy.",
}


FEASIBILITY = {
    "SUPPORTED_PASS": "Fits in the battery",
    "SUPPORTED_FAIL": "Needs more energy than the battery holds",
    "INDETERMINATE": "Close to the battery's capacity: it may or may not fit",
}


def feasibility(report, min_grade=None, dynamics_policy="conditional", settings=None):
    """Does the run fit in the energy available? The requirement follows the project's
    assessment settings (rated energy less a reserve, or an energy budget); without settings
    it is the battery's full rated energy."""
    from ...decision import assess_energy_requirement
    from .assessment import DEFAULTS, requirement

    need = requirement(report, settings or DEFAULTS)
    if need["requirement_Wh"] is None:
        return {"verdict": None, "text": "unavailable: the battery's rated energy is not known"}
    try:
        outcome = assess_energy_requirement(
            report,
            need["requirement_Wh"],
            min_grade=min_grade,
            dynamics_policy=dynamics_policy,
            assume_verified=tuple((settings or DEFAULTS)["assume_verified"]),
        )
    except CONFIG_ERRORS as exc:
        return {"verdict": None, "text": f"unavailable: {exc}"}
    data = outcome.to_dict()
    return {
        "verdict": data["verdict"],
        "text": FEASIBILITY.get(data["verdict"], data["verdict"]),
        "rated_Wh": need["rated_Wh"],
        "requirement_Wh": need["requirement_Wh"],
        "requirement_text": need["text"],
        "supported_low_Wh": clean(data.get("supported_low_Wh")),
        "supported_high_Wh": clean(data.get("supported_high_Wh")),
        "dynamics": data.get("dynamics"),
    }


def compare_runs(a, b, *, min_grade=None, dynamics_policy="conditional", settings=None):
    """Numeric differences, feasibility and the evidence-supported conclusion (A vs B)."""
    from ...decision import compare_energy

    if min_grade not in (None, "A", "B", "C", "D"):
        raise error(422, "The minimum grade is A, B, C or D.")
    if dynamics_policy not in ("conditional", "strict"):
        raise error(422, "The dynamics policy is conditional or strict.")
    try:
        outcome = compare_energy(
            a, b, min_grade=min_grade, dynamics_policy=dynamics_policy
        ).to_dict()
    except (KeyError, TypeError, ValueError, AttributeError) + CONFIG_ERRORS as exc:
        raise error(
            422,
            "These runs cannot be compared: a saved report lacks the evidence intervals.",
            "Compare runs saved by this version of HoloEnergy, or run the missions again.",
            f"{type(exc).__name__}: {exc}",
        ) from exc
    la, lb = a.get("label") or "A", b.get("label") or "B"
    rows = []
    for key, label, unit in (
        ("terminal_energy_Wh", "Total energy", "Wh"),
        ("soc_final", "Remaining SOC", "%"),
        ("minimum_voltage_V", "Minimum voltage", "V"),
        ("peak_current_A", "Peak current", "A"),
        ("duration_s", "Duration", "s"),
    ):
        va, vb = a.get(key), b.get(key)
        if unit == "%":
            va = 100 * va if is_number(va) else None
            vb = 100 * vb if is_number(vb) else None
        rows.append(_difference(label, unit, va, vb))
    ca, cb = a.get("category_energy_Wh") or {}, b.get("category_energy_Wh") or {}
    total = max(
        (
            abs(v)
            for v in (a.get("terminal_energy_Wh"), b.get("terminal_energy_Wh"))
            if is_number(v)
        ),
        default=0.0,
    )
    for key, label in SUBSYSTEMS:
        # Subsystem residues are judged against the run's total energy (a 1e-12 Wh converter
        # loss is 0, and gets no percentage).
        rows.append(_difference(label, "Wh", ca.get(key), cb.get(key), total))
    verdict = outcome["verdict"]
    caveats = comparability(a, b)
    conclusion = VERDICTS.get(verdict, verdict).format(a=la, b=lb)
    if caveats:
        conclusion = "Not a like-for-like comparison (" + "; ".join(caveats) + "). " + conclusion
    low, high = clean(outcome.get("difference_low_Wh")), clean(outcome.get("difference_high_Wh"))
    return plain(
        {
            "a": {
                "label": la,
                "source": a.get("source", "offline"),
                "completed": a.get("completed", True),
            },
            "b": {
                "label": lb,
                "source": b.get("source", "offline"),
                "completed": b.get("completed", True),
            },
            "rows": rows,
            "verdict": verdict,
            "conclusion": conclusion,
            "comparable": not caveats,
            "caveats": caveats,
            "interval_Wh": [low, high],
            "interval_text": interval_text(low, high),
            "assumptions": outcome.get("assumptions") or [],
            "feasibility": {
                "a": feasibility(a, min_grade, dynamics_policy, settings),
                "b": feasibility(b, min_grade, dynamics_policy, settings),
            },
            "same_mission": schedule(a) == schedule(b) and not shared_state_differences(a, b),
            "same_propulsion": propulsion(a) == propulsion(b),
            "policy": {"min_grade": min_grade, "dynamics_policy": dynamics_policy},
        }
    )


def _difference(label, unit, va, vb, reference=0.0):
    scale = max(abs(va) if is_number(va) else 0, abs(vb) if is_number(vb) else 0, reference or 0.0)
    a, b = clean(va, scale), clean(vb, scale)
    if reference:  # a share below 1e-6 of the run's energy is a numerical residue: shown as 0
        a, b = (0.0 if v is not None and abs(v) < 1e-6 * reference else v for v in (a, b))
    diff = clean(a - b, scale) if a is not None and b is not None else None
    meaningful = b is not None and abs(b) >= 1e-6 * max(scale, 1e-300)
    return {
        "label": label,
        "unit": unit,
        "a": a,
        "b": b,
        "difference": diff,
        # no percentage of a zero (or residue) reference value
        "percent": clean(100 * diff / b, 100) if diff is not None and meaningful else None,
    }


def _phases(report):
    phases = (report.get("mission") or {}).get("phases") or []
    return [p for p in phases if isinstance(p, dict)]


def schedule(report):
    """The mission's timeline: phase names and durations (no propulsion, no equipment)."""
    return [(p.get("name"), p.get("duration_s")) for p in _phases(report)]


def shared_state_differences(a, b):
    """Phases where a device present in both runs is switched to different states."""
    out = []
    for pa, pb in zip(_phases(a), _phases(b), strict=False):
        sa, sb = pa.get("component_states") or {}, pb.get("component_states") or {}
        if any(sa[k] != sb[k] for k in set(sa) & set(sb)):
            out.append(str(pa.get("name")))
    return out


def propulsion(report):
    phases = (report.get("mission") or {}).get("phases") or []
    return [p.get("propulsion") for p in phases if isinstance(p, dict)]


def comparability(a, b):
    """Reasons why a ranking of A and B would compare unlike runs (stated in the verdict)."""
    from .runs import source_of

    out = []
    if schedule(a) != schedule(b):
        out.append("the mission timelines differ (phases or durations)")
    states = shared_state_differences(a, b)
    if states:
        out.append(f"shared equipment is switched differently in phase(s) {', '.join(states)}")
    if source_of(a) != source_of(b):
        out.append("one run is offline, the other ran in HoloOcean")
    for side, report in (("this run", a), ("the other run", b)):
        if report.get("partial") or report.get("completed") is False:
            out.append(f"{side} stopped before the end")
    return out


def interval_text(low, high):
    if low is None and high is None:
        return (
            "not bounded by the evidence: some contributions have no published bound "
            "(evidence grade D or none), so the difference could take any sign and size"
        )
    if high is None:
        return f"at least {low:.3g} Wh, with no upper bound (open above)"
    if low is None:
        return f"at most {high:.3g} Wh, with no lower bound (open below)"
    return f"from {low:.3g} Wh to {high:.3g} Wh"


def legacy_compare(a, b):
    """``POST /api/compare`` (kept): nominal, evidence-aware and strict policies."""
    from ...decision import compare_energy

    rows = []
    try:
        for label, min_grade in (("evidence-aware", None), ("grade A or B only", "B")):
            rows.append(
                {"policy": label, **plain(compare_energy(a, b, min_grade=min_grade).to_dict())}
            )
    except (KeyError, TypeError, ValueError, AttributeError) + CONFIG_ERRORS as exc:
        raise error(
            422,
            "These runs cannot be compared: a saved report lacks the evidence intervals.",
            "Compare runs saved by this version of HoloEnergy, or run the missions again.",
            f"{type(exc).__name__}: {exc}",
        ) from exc
    na, nb = a["terminal_energy_Wh"], b["terminal_energy_Wh"]

    def side(r):
        return {
            "label": r.get("label"),
            "terminal_energy_Wh": r["terminal_energy_Wh"],
            "soc_final": r.get("soc_final"),
            "evidence": (r.get("evidence") or {}).get("share_percent"),
        }

    return plain(
        {
            "a": side(a),
            "b": side(b),
            "nominal": {
                "difference_Wh": na - nb,
                "difference_percent": 100 * (na - nb) / nb if nb else None,
                "lower": "a" if na < nb else "b" if nb < na else "tie",
            },
            "policies": rows,
            "same_mission": schedule(a) == schedule(b) and not shared_state_differences(a, b),
            "same_propulsion": propulsion(a) == propulsion(b),
        }
    )
