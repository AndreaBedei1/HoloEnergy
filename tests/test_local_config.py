"""Machine-specific paths come from the environment or the git-ignored local file, never the code."""

import json

import pytest

from holoenergy.native import backend, launcher, local_config
from holoenergy.native.jobs import JobError
from holoenergy.native.launcher import LauncherSettings


@pytest.fixture
def local_file(tmp_path, monkeypatch):
    path = tmp_path / "holoenergy.local.json"
    monkeypatch.setenv(local_config.LOCAL_CONFIG_ENV, str(path))
    monkeypatch.delenv(backend.BINARY_ENV, raising=False)
    monkeypatch.delenv("HOLOENERGY_HOLOOCEAN_PYTHON", raising=False)
    return path


def test_environment_variable_wins_over_the_local_file(local_file, monkeypatch, tmp_path):
    local_file.write_text(json.dumps({"holoocean_binary": "from-file.exe"}), encoding="utf-8")
    assert backend.default_binary().name == "from-file.exe"
    monkeypatch.setenv(backend.BINARY_ENV, str(tmp_path / "from-env.exe"))
    assert backend.default_binary().name == "from-env.exe"


def test_unconfigured_paths_are_refused_with_the_setting_to_use(local_file):
    with pytest.raises(backend.BackendError, match="holoocean_binary"):
        backend.default_binary()
    with pytest.raises(JobError, match="HOLOENERGY_HOLOOCEAN_PYTHON"):
        LauncherSettings().python()


def test_python_comes_from_the_local_file(local_file, tmp_path):
    interpreter = tmp_path / "python.exe"
    interpreter.write_text("", encoding="utf-8")
    local_file.write_text(json.dumps({"holoocean_python": str(interpreter)}), encoding="utf-8")
    assert LauncherSettings().python() == interpreter


@pytest.mark.parametrize("content", ["not json", "[1, 2]", json.dumps({"holoocean_binary": 3})])
def test_a_broken_local_file_is_reported_not_ignored(local_file, content):
    local_file.write_text(content, encoding="utf-8")
    with pytest.raises(backend.BackendError, match="holoenergy.local.json"):
        backend.default_binary()
    with pytest.raises(JobError, match="holoenergy.local.json"):
        LauncherSettings().python()


def test_no_machine_specific_default_remains_in_the_code():
    for module in (backend, launcher, local_config):
        source = open(module.__file__, encoding="utf-8").read()
        assert ":/" not in source.replace("://", "")
