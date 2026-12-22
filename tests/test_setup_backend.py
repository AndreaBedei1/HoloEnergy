"""holoenergy setup-backend: finding and configuring HoloOcean-Research-Patches installations.

The installations are real folders with a receipt, an executable, a package config and an
interpreter file laid out as the installer writes them; nothing starts HoloOcean.
"""

import hashlib
import json

import pytest

from holoenergy import cli
from holoenergy.native import setup_backend as sb
from holoenergy.native.local_config import REPO_ROOT

OCEAN = "runtime/2.3.0/worlds/Ocean"
EXE = f"{OCEAN}/Windows/Holodeck/Binaries/Win64/Holodeck.exe"
PY = ".venv/Scripts/python.exe"
SONAR_OCTREE_PATCH_SHA256 = "963624952884277d87f79d4faff75c0d5dad9b98f14baa8b79b20d2b0243c37e"
TREES = {**sb.PATCHED_TREES, "sonar": "4442861840ce90df6f79462fd66c92597a56dcce"}


def make_install(folder, profile="drag", **changes):
    patches = {
        "drag": [("drag-units", sb.DRAG_PATCH_SHA256)],
        "sonar-drag": [
            ("sonar-octree", SONAR_OCTREE_PATCH_SHA256),
            ("drag-units", sb.DRAG_PATCH_SHA256),
        ],
        "sonar": [("sonar-octree", SONAR_OCTREE_PATCH_SHA256)],
    }[profile]
    exe = folder / EXE
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"built " + profile.encode())
    (folder / OCEAN / "config.json").write_text("{}", encoding="utf-8")
    (folder / PY).parent.mkdir(parents=True)
    (folder / PY).write_bytes(b"")
    receipt = {
        "status": "installed",
        "upstream_version": "2.3.0",
        "upstream_commit": sb.UPSTREAM_COMMIT,
        "patch_repository_version": "1.2.0",
        "profile": profile,
        "patches": [{"id": i, "sha256": h} for i, h in patches],
        "patched_git_tree": TREES[profile],
        "executable": EXE,
        "python_executable": PY,
        "executable_sha256": hashlib.sha256(exe.read_bytes()).hexdigest(),
        **changes,
    }
    (folder / sb.RECEIPT).write_text(json.dumps(receipt), encoding="utf-8")
    return folder


def test_drag_patch_hash_is_the_patch_in_this_repository():
    patch = REPO_ROOT / "patches" / "holoocean-2.3-drag-units.patch"
    assert hashlib.sha256(patch.read_bytes()).hexdigest() == sb.DRAG_PATCH_SHA256


@pytest.mark.parametrize("profile", ["drag", "sonar-drag"])
def test_drag_corrected_profiles_are_accepted(tmp_path, profile):
    found = sb.read_installation(make_install(tmp_path / "hb", profile))
    assert found["profile"] == profile
    assert found["binary"].endswith("Holodeck.exe") and found["python"].endswith("python.exe")


DRAG_WRONG_HASH = [{"id": "drag-units", "sha256": "0" * 64}]
SONAR_WITH_DRAG = [{"id": "drag-units", "sha256": sb.DRAG_PATCH_SHA256}]


@pytest.mark.parametrize(
    "profile, changes, reason",
    [
        ("sonar", {}, "no drag correction"),
        ("sonar", {"patches": SONAR_WITH_DRAG}, "no drag correction"),
        ("drag", {"patches": DRAG_WRONG_HASH}, "no drag correction"),
        ("drag", {"patches": 5}, "no drag correction"),
        ("drag", {"patched_git_tree": TREES["sonar-drag"]}, "patched source tree"),
        ("drag", {"status": "incomplete"}, "not complete"),
        ("drag", {"upstream_commit": "0" * 40}, "pinned commit"),
        ("drag", {"executable_sha256": "0" * 64}, "hash differs"),
        (
            "drag",
            {"python_executable": ".venv/Scripts/missing.exe"},
            "python_executable is missing",
        ),
    ],
)
def test_unusable_installations_are_refused_with_the_reason(tmp_path, profile, changes, reason):
    folder = make_install(tmp_path / "hb", profile, **changes)
    with pytest.raises(sb.SetupError, match=reason):
        sb.read_installation(folder)


@pytest.mark.parametrize("key", ["executable", "python_executable"])
@pytest.mark.parametrize("where", ["relative", "absolute"])
def test_existing_files_outside_the_installation_are_refused(tmp_path, key, where):
    outside = tmp_path / "outside.exe"
    outside.write_bytes(b"built drag")
    value = "../outside.exe" if where == "relative" else str(outside)
    changes = {key: value}
    if key == "executable":
        changes["executable_sha256"] = hashlib.sha256(b"built drag").hexdigest()
    folder = make_install(tmp_path / "hb", "drag", **changes)
    with pytest.raises(sb.SetupError, match=f"{key} is outside"):
        sb.read_installation(folder)


def test_search_finds_installations_next_to_each_other(tmp_path):
    make_install(tmp_path / "corrected", "drag")
    make_install(tmp_path / "sonar-only", "sonar")
    (tmp_path / "unrelated").mkdir()
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / sb.RECEIPT).write_text("[1, 2]", encoding="utf-8")
    usable, rejected = sb.find_installations([tmp_path])
    assert [u["profile"] for u in usable] == ["drag"]
    reasons = sorted(r["reason"] for r in rejected)
    assert len(reasons) == 2 and "no drag correction" in reasons[1]


def test_setup_writes_both_paths_keeps_other_keys_and_a_backup(tmp_path):
    folder = make_install(tmp_path / "corrected", "sonar-drag")
    config = tmp_path / "holoenergy.local.json"
    old = {"holoocean_python": "old", "other": 1}
    config.write_text(json.dumps(old), encoding="utf-8")
    result = sb.setup(roots=[tmp_path], install=False, config_path=config)
    written = json.loads(config.read_text(encoding="utf-8"))
    assert written["other"] == 1
    assert written["holoocean_python"] == result["python"] == str((folder / PY).resolve())
    assert written["holoocean_binary"] == result["binary"] == str((folder / EXE).resolve())
    backup = tmp_path / "holoenergy.local.json.bak"
    assert json.loads(backup.read_text(encoding="utf-8")) == old


def test_unreadable_config_is_refused_before_anything_changes(tmp_path, monkeypatch):
    folder = make_install(tmp_path / "corrected", "drag")
    config = tmp_path / "holoenergy.local.json"
    config.write_bytes("{}".encode("utf-16"))  # PowerShell 5.1 Out-File default
    monkeypatch.setattr(sb, "prepare_python", lambda *a, **k: pytest.fail("pip ran"))
    with pytest.raises(sb.SetupError, match="not readable UTF-8 JSON"):
        sb.setup(folder, config_path=config)
    assert config.read_bytes() == "{}".encode("utf-16")


def test_two_candidates_are_listed_instead_of_guessed(tmp_path):
    make_install(tmp_path / "a", "drag")
    make_install(tmp_path / "b", "sonar-drag")
    with pytest.raises(sb.SetupError, match="found 2"):
        sb.setup(roots=[tmp_path], install=False, config_path=tmp_path / "x.json")
    assert not (tmp_path / "x.json").exists()


def test_backend_python_gets_this_checkout_and_optionally_desert(monkeypatch):
    monkeypatch.setattr(sb, "_python_version", lambda python: (3, 12))
    monkeypatch.setenv("PYTHONPATH", "elsewhere")
    ran = []

    def run(command, check, env):
        assert "PYTHONPATH" not in env
        ran.append(command)

    commands = sb.prepare_python("backend-python", desert=True, run=run)
    assert (
        ran
        == commands
        == [
            ["backend-python", "-m", "pip", "install", "-e", str(REPO_ROOT)],
            ["backend-python", "-m", "pip", "install", sb.DESERT_PACKAGE],
        ]
    )
    assert "@" in sb.DESERT_PACKAGE.rsplit("/", 1)[-1]  # pinned to a commit


def test_desert_needs_a_backend_python_below_3_13(monkeypatch):
    monkeypatch.setattr(sb, "_python_version", lambda python: (3, 13))
    with pytest.raises(sb.SetupError, match="3.10-3.12"):
        sb.prepare_python("backend-python", desert=True, run=lambda *a, **k: None)


def test_command_line_configures_the_named_installation(tmp_path, monkeypatch, capsys):
    config = tmp_path / "local.json"
    monkeypatch.setenv("HOLOENERGY_LOCAL_CONFIG", str(config))
    monkeypatch.setenv("HOLOENERGY_HOLOOCEAN_BINARY", str(tmp_path / "old" / "Holodeck.exe"))
    monkeypatch.delenv("HOLOENERGY_HOLOOCEAN_PYTHON", raising=False)
    good = make_install(tmp_path / "good", "drag")
    assert cli.main(["setup-backend", str(good), "--no-install"]) == 0
    assert json.loads(config.read_text(encoding="utf-8"))["holoocean_binary"].endswith(
        "Holodeck.exe"
    )
    out, err = capsys.readouterr()
    assert "-m holoenergy.cli check-backend" in out
    assert "HOLOENERGY_HOLOOCEAN_BINARY" in err and "takes precedence" in err
    bad = make_install(tmp_path / "bad", "sonar")
    assert cli.main(["setup-backend", str(bad), "--no-install"]) == 1
    assert "no drag correction" in capsys.readouterr().err


def test_check_backend_uses_the_configured_package(tmp_path, monkeypatch):
    good = make_install(tmp_path / "good", "drag")
    monkeypatch.setenv("HOLOENERGY_HOLOOCEAN_BINARY", str(good / EXE))
    calls = []
    monkeypatch.setattr("subprocess.call", lambda command: calls.append(command) or 0)
    assert cli.main(["check-backend"]) == 0
    assert calls[0][1].endswith("check_holoocean_backend.py")
    assert calls[0][2:] == ["--binary", str(good / EXE)]
