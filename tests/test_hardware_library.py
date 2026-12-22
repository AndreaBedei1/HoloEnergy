"""Hardware library: cards come from the profiles and evidence records, nothing else."""

import pytest

from holoenergy.evidence import default_registry
from holoenergy.hardware import hardware_detail, hardware_library, library_counts


@pytest.fixture(scope="module")
def cards():
    return {(c["kind"], c["id"]): c for c in hardware_library()}


def test_every_displayed_power_is_a_registry_value_or_an_explicit_user_number(cards):
    registry = default_registry()
    for card in cards.values():
        for state in card.get("states", []):
            if state["record"] is None:
                assert state["grade"] == "D" and state["bound"] == "user"
                continue
            record = registry.get(state["record"])
            assert state["grade"] in ("A", "B", "C", "D")
            for shown, truth in (
                (state["min_W"], record.value_min),
                (state["max_W"], record.value_max),
            ):
                if shown is not None:
                    assert shown == pytest.approx(
                        record.si("value_min" if truth == record.value_min else "value_max")
                    )


def test_energy_model_and_simulation_mapping_are_separate_facts(cards):
    oculus = cards[("component", "blueprint-oculus-m750d")]
    assert oculus["energy_model"] == "available" and oculus["simulation"] is None
    assert oculus["power_range_W"] == [10.0, 35.0] and oculus["upper_bound"] is True
    gemini = cards[("component", "tritech-gemini-720is")]
    assert gemini["supply_V"] == [19, 74] and gemini["simulation"] == "ImagingSonar"
    unknown = cards[("component", "edgetech-2205")]
    assert unknown["energy_model"] == "unconfigured" and unknown["grade"] is None


def test_actuator_and_battery_grades_follow_their_records_and_relation(cards):
    assert cards[("actuator", "bluerobotics-t200")]["grade"] == "A"
    assert cards[("actuator", "proxy-remus-propulsor")]["grade"] == "C"
    assert cards[("battery", "bluerobotics-4s-18ah")]["grade"] == "D"
    assert cards[("battery", "bluerobotics-4s-18ah-30q-proxy")]["grade"] == "C"


def test_detail_carries_source_location_and_conditions():
    detail = hardware_detail("component", "tritech-gemini-720is")
    record = detail["records"][0]
    assert record["id"] == "tritech_gemini_720is.power_range"
    assert record["source_details"][0]["kind"] == "Manufacturer datasheet"
    assert record["location"]
    with pytest.raises(KeyError):
        hardware_detail("component", "does-not-exist")


def test_counts_add_up():
    counts = library_counts()
    assert counts["total"] == sum(counts["by_kind"].values()) == 63
    assert counts["unconfigured"] >= 1


def test_counts_match_the_catalogue_inventory():
    # Counts of the packaged library (63 items).
    counts = library_counts()
    assert counts["by_kind"] == {"component": 39, "modem": 13, "actuator": 7, "battery": 4}
    assert (counts["paper"], counts["datasheet"]) == (8, 43)
    assert (counts["upper_bound_or_proxy"], counts["unconfigured"]) == (31, 1)


# Items added to the original 44-item library (docs/app/HARDWARE_CATALOGUE.md).
ADDED_2026_11_26 = frozenset(
    "advancednavigation-certus-oem blueprint-oculus-m1200d bluerobotics-bar30 bluerobotics-celsius "
    "bluerobotics-fathom-x bluerobotics-newton-gripper cerulean-omniscan-450-ss "
    "cerulean-tracker-650 imagenex-852 jetson-orin-nano nortek-dvl1000-300m nortek-nucleus1000 "
    "raspberry-pi-5 teledyne-blueview-m900-2250 teledyne-pathfinder-600khz ublox-neo-m8n "
    "waterlinked-dvl-a125 waterlinked-ugps-g2 xsens-mti-630".split()
)


def test_original_library_counts_are_unchanged_by_the_extension():
    """The original 44 items keep their counts; the extension only adds items."""
    from holoenergy.hardware import hardware_library

    original = [card for card in hardware_library() if card["id"] not in ADDED_2026_11_26]
    counts = library_counts(original)
    assert counts["total"] == 44
    assert counts["by_kind"] == {"component": 20, "modem": 13, "actuator": 7, "battery": 4}
    assert (counts["paper"], counts["datasheet"]) == (6, 29)
    assert (counts["upper_bound_or_proxy"], counts["unconfigured"]) == (22, 1)
