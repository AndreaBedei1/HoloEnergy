"""The benchmark runner builds each scenario exactly as the application applies the preset."""

import importlib.util
import json
from pathlib import Path

import pytest

from holoenergy.dashboard.api import projects
from holoenergy.dashboard.api.presets import preset, preset_ids
from holoenergy.dashboard.api.simulation import SimulationManager

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("run_benchmark", ROOT / "tools/run_benchmark.py")
run_benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_benchmark)

pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")


@pytest.mark.parametrize("preset_id", preset_ids())
def test_benchmark_project_is_the_default_robot_with_the_preset_mission(preset_id):
    built = run_benchmark.benchmark_project(preset_id)
    reference = projects.new_project()
    assert built["robot"] == reference["robot"]
    item = preset(preset_id)
    assert built["mission"]["preset"] == preset_id
    assert built["mission"]["scenario"]["world"] == item["world"]
    assert built["mission"]["scenario"]["location"] == list(item["start"]["location"])
    phases = [(p["name"], p["objective"]) for p in built["mission"]["phases"]]
    assert [name for name, _ in phases] == [p["name"] for p in item["mission"]["phases"]]
    for (_, built_objective), source in zip(phases, item["mission"]["phases"], strict=True):
        assert built_objective["type"] == source["objective"]["type"]
    projects.validate_project(built)


def test_default_inspection_is_the_new_project_mission_unchanged():
    built = run_benchmark.benchmark_project(run_benchmark.DEFAULT_MISSION)
    reference = projects.new_project()
    assert built["robot"] == reference["robot"]
    assert built["mission"]["phases"] == reference["mission"]["phases"]
    assert built["mission"]["scenario"]["world"] == "SimpleUnderwater"
    assert built["mission"].get("preset") is None
    projects.validate_project(built)
    job = SimulationManager(ROOT / "runs" / "unused", 0).build_job(built, "auto", "t", False)
    assert job["scenario"]["world"] == "SimpleUnderwater"
    assert job["scenario"]["agents"][0]["location"] == [0.0, 0.0, -5.0]


def test_runs_stay_out_of_the_repository():
    assert run_benchmark.RUNS.relative_to(ROOT).parts[0] == "runs"
    assert "runs/" in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()


class StubManager:
    """Stands in for the HoloOcean runner: writes the run record a finished run leaves behind."""

    def __init__(self, runs_dir, telemetry_port, outcomes=None, hang=False):
        self.runs_dir, self.port, self.hang, self.stopped = (
            Path(runs_dir),
            telemetry_port,
            hang,
            False,
        )
        self.outcomes = outcomes or ["arrived", "time"]

    def start(self, project, mode, label, viewport):
        assert mode == "auto" and viewport is False and label.startswith("benchmark-")
        self.run_id = "20261201-000000-abcdef-native-" + label
        record = self.runs_dir / self.run_id
        record.mkdir(parents=True)
        log = [{"name": f"p{i}", "outcome": o} for i, o in enumerate(self.outcomes)]
        (record / "native.json").write_text(json.dumps({"phase_log": log}), encoding="utf-8")
        return {"state": "running", "run_id": self.run_id}

    def status(self):
        state = "stopped" if self.stopped else ("running" if self.hang else "completed")
        return {"state": state, "run_id": self.run_id}

    def stop(self):
        self.stopped = True


def stub(monkeypatch, **kwargs):
    made = []

    def factory(runs_dir, telemetry_port):
        made.append(StubManager(runs_dir, telemetry_port, **kwargs))
        return made[-1]

    monkeypatch.setattr(run_benchmark, "SimulationManager", factory)
    return made


def test_a_completed_run_without_timeouts_is_accepted(monkeypatch, tmp_path):
    made = stub(monkeypatch)
    result = run_benchmark.run("out-and-back", runs_dir=tmp_path, poll_s=0, port=19001)
    assert result["accepted"] and result["phases_timed_out"] == []
    assert made[0].port == 19001


def test_a_phase_ended_on_its_timeout_fails_the_benchmark(monkeypatch, tmp_path):
    stub(monkeypatch, outcomes=["arrived", "timeout"])
    result = run_benchmark.run("seabed-survey", runs_dir=tmp_path, poll_s=0)
    assert result["state"] == "completed" and result["phases_timed_out"] == ["p1"]
    assert not result["accepted"]


def test_main_exit_code_follows_acceptance(monkeypatch, tmp_path):
    monkeypatch.setattr(run_benchmark, "POLL_S", 0)
    monkeypatch.setattr(run_benchmark, "RUNS", tmp_path / "ok")
    stub(monkeypatch)
    assert run_benchmark.main(["--preset", "dam-inspection"]) == 0
    monkeypatch.setattr(run_benchmark, "RUNS", tmp_path / "bad")
    stub(monkeypatch, outcomes=["timeout"])
    assert run_benchmark.main(["--preset", "dam-inspection"]) == 1


def test_a_hung_run_is_stopped_after_the_wall_time_limit(monkeypatch, tmp_path):
    made = stub(monkeypatch, hang=True)
    result = run_benchmark.run("pier-inspection", runs_dir=tmp_path, poll_s=0, max_wall_s=0)
    assert made[0].stopped and result["state"] == "stopped" and not result["accepted"]
