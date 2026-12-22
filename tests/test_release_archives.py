"""Path sanitisation and input checks of tools/make_release_archives.py."""

import importlib.util
import json
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("mra", ROOT / "tools" / "make_release_archives.py")
mra = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mra)


def patterns(*roots):
    return mra.path_patterns([(Path(r), n) for r, n in roots])


def test_every_form_of_a_root_is_replaced_up_to_a_path_boundary():
    pats = patterns(("C:\\Build\\Pkg", "<build>"), ("C:\\Users\\someone", "<home>"))
    text = (
        '{"a": "C:\\\\Build\\\\Pkg\\\\Ocean\\\\x.exe", "b": "C:/Build/Pkg/y", '
        '"c": "/c/Build/Pkg/z", "d": "C:\\\\Build\\\\Pkg2\\\\keep", "e": "c:/build/pkgs"}'
    )
    out = mra.sanitise(text.encode(), pats).decode()
    assert '"<build>\\\\Ocean\\\\x.exe"' in out
    assert '"<build>/y"' in out and '"<build>/z"' in out
    assert "Pkg2" in out and "pkgs" in out  # no partial-name replacement


def test_user_name_and_residual_paths_are_detected():
    data = mra.sanitise(b"owner someone at D:\\data\\x", [], user="someone")
    assert b"someone" not in data and b"<user>" in data
    assert mra.residuals(data) == ["D:\\d"]
    assert mra.residuals(b"http://example.org/a b:c 1.5") == []


@pytest.mark.parametrize("bad", ["C:/Build", "=<x>", "C:/Build=", "  =  "])
def test_malformed_placeholders_are_refused(bad):
    with pytest.raises(mra.ArchiveError):
        mra.parse_placeholder(bad)


def test_missing_or_empty_inputs_and_duplicate_folders_are_refused(tmp_path):
    with pytest.raises(mra.ArchiveError):
        mra.collect([(tmp_path / "nope", "x")])
    (tmp_path / "empty").mkdir()
    with pytest.raises(mra.ArchiveError):
        mra.collect([(tmp_path / "empty", "x")])
    a, b = tmp_path / "a" / "runs", tmp_path / "b" / "runs"
    for d in (a, b):
        d.mkdir(parents=True)
        (d / "r.json").write_text("{}")
    with pytest.raises(mra.ArchiveError):
        mra.collect([(a, "runs"), (b, "runs")])


def test_archive_keeps_original_hashes_and_refuses_leftover_paths(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "report.json").write_text('{"p": "C:/Build/Pkg/x"}', encoding="utf-8")
    (runs / "helper.py").write_text("print('not archived')")
    (runs / "frame.jpg").write_bytes(b"\xff\xd8")
    archive = tmp_path / "out.zip"
    n = mra.build(archive, [(runs, "runs")], "readme", patterns(("C:/Build/Pkg", "<b>")))
    assert n == 1
    with zipfile.ZipFile(archive) as zf:
        manifest = json.loads(zf.read("MANIFEST.json"))
        assert zf.read("runs/report.json") == b'{"p": "<b>/x"}'
    (entry,) = manifest["files"]
    assert entry["paths_replaced"] and entry["original_sha256"] != entry["sha256"]
    (runs / "other.json").write_text('{"p": "E:/elsewhere/x"}', encoding="utf-8")
    with pytest.raises(mra.ArchiveError, match="remain"):
        mra.build(archive, [(runs, "runs")], "readme", patterns(("C:/Build/Pkg", "<b>")))
