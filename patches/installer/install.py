"""Prepare or build the pinned HoloOcean research profiles."""

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
UPSTREAM_URL = "https://github.com/byu-holoocean/HoloOcean.git"
UPSTREAM_TAG = "v2.3.0"
UPSTREAM_REVISION = "49e70552dfd97273b7dfbe755fbe65d7738b24b7"
VERSION = "2.3.0"
PROJECT_VERSION = "1.2.0"
PROFILE_PATCHES = {
    "sonar": ("sonar-octree",),
    "sonar-drag": ("sonar-octree", "drag-units"),
    "drag": ("drag-units",),
}
OCEAN_EXE = Path("Windows/Holodeck/Binaries/Win64/Holodeck.exe")
OCEAN_PAKS = tuple(Path("Windows/Holodeck/Content/Paks") / name for name in (
    "global.ucas", "global.utoc", "Holodeck-Windows.pak",
    "Holodeck-Windows.ucas", "Holodeck-Windows.utoc",
))
RUNTIME_OCEAN = Path("runtime") / VERSION / "worlds/Ocean"
VENV_PYTHON = Path(".venv/Scripts/python.exe")
GIT_LOCAL_VARS = {
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT", "GIT_OBJECT_DIRECTORY", "GIT_DIR", "GIT_WORK_TREE",
    "GIT_IMPLICIT_WORK_TREE", "GIT_GRAFT_FILE", "GIT_INDEX_FILE", "GIT_REPLACE_REF_BASE",
    "GIT_PREFIX", "GIT_SHALLOW_FILE", "GIT_COMMON_DIR",
}


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def git_env():
    env = {key: value for key, value in os.environ.items() if key not in GIT_LOCAL_VARS}
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    return env


def git(source, *args, env=None, timeout=None):
    return subprocess.check_output(["git", *args], cwd=source, env=env or git_env(),
                                   timeout=timeout).decode(
        "utf-8", errors="replace"
    ).strip()


def apply_profile(source, revision, patches):
    """Compute the expected Git tree and apply both patches in one operation."""
    actual = git(source, "rev-parse", "HEAD")
    if actual != revision:
        raise ValueError(f"Unsupported upstream revision {actual}; expected {revision}")
    patch_files = []
    for patch_id, path, expected_hash in patches:
        if sha256(path) != expected_hash:
            raise ValueError(f"SHA-256 mismatch for patch {patch_id}")
        patch_files.append(str(path))
    if git(source, "status", "--porcelain", "--untracked-files=all"):
        if git(source, "diff", "--name-only") or git(source, "ls-files", "--others", "--exclude-standard"):
            raise ValueError("Upstream working tree contains unstaged or untracked changes")
    with tempfile.TemporaryDirectory() as temp:
        env = dict(git_env(), GIT_INDEX_FILE=str(Path(temp) / "index"))
        git(source, "read-tree", revision, env=env)
        git(source, "apply", "--cached", "--whitespace=nowarn", *patch_files, env=env)
        expected_tree = git(source, "write-tree", env=env)
    actual_tree = git(source, "write-tree")
    if actual_tree != expected_tree:
        if actual_tree != git(source, "rev-parse", "HEAD^{tree}"):
            raise ValueError("Upstream index contains changes outside the selected profile")
        git(source, "apply", "--index", "--whitespace=nowarn", *patch_files)
        if git(source, "write-tree") != expected_tree:
            raise ValueError("Applied source differs from the expected Git tree")
    return expected_tree


def validate_ocean(ocean):
    config = json.loads((ocean / "config.json").read_text(encoding="utf-8-sig"))
    expected = {"name": "Ocean", "version": VERSION, "platform": "Windows",
                "path": OCEAN_EXE.with_suffix("").as_posix()}
    if not all(config.get(key) == value for key, value in expected.items()):
        raise ValueError("Expected an official Windows Ocean 2.3.0 package and executable path")
    for relative in (OCEAN_EXE, *OCEAN_PAKS):
        if not (ocean / relative).is_file():
            raise ValueError(f"Incomplete Ocean 2.3.0 package: missing {relative}")


def existing_install(output, request, expected_status):
    receipt = output / "provenance.json"
    if not receipt.is_file():
        raise ValueError("Output already exists without a complete install; choose a new directory")
    data = json.loads(receipt.read_text(encoding="utf-8"))
    if data.get("status") != expected_status or any(data.get(key) != value for key, value in request.items()):
        raise ValueError("Existing output has a different profile or revision, or is incomplete")
    if expected_status == "installed":
        ocean = output / RUNTIME_OCEAN
        exe = ocean / OCEAN_EXE
        if (data["executable"] != exe.relative_to(output).as_posix()
                or not exe.resolve().is_relative_to(output.resolve()) or not exe.is_file()):
            raise ValueError("Installed executable path is missing or outside the installation")
        if sha256(exe) != data["executable_sha256"]:
            raise ValueError("Installed executable hash does not match provenance")
        python = output / VENV_PYTHON
        if (data["python_executable"] != VENV_PYTHON.as_posix()
                or not python.resolve().is_relative_to(output.resolve()) or not python.is_file()):
            raise ValueError("Installed Python environment is missing")
        validate_ocean(ocean)
        if sha256(ocean / "config.json") != data["ocean_config_sha256"]:
            raise ValueError("Installed Ocean config hash does not match provenance")
    if expected_status == "prepared":
        source = output / "source"
        if (git(source, "rev-parse", "HEAD") != data["upstream_commit"]
                or git(source, "write-tree") != data["patched_git_tree"]
                or git(source, "diff", "--name-only")
                or git(source, "ls-files", "--others", "--exclude-standard")):
            raise ValueError("Prepared checkout does not match the recorded patched tree")
    return data


def patch_revision():
    if (ROOT / ".git").exists():
        if git(ROOT, "status", "--porcelain", "--untracked-files=all", "--",
               "install.py", "patches", "smoke.py"):
            raise ValueError("Commit installer and patch changes before preparing a build")
        return git(ROOT, "rev-parse", "HEAD")
    archival = (ROOT / "release-revision.txt").read_text(encoding="ascii").strip()
    if re.fullmatch(r"[0-9a-f]{40}", archival):
        return archival
    raise ValueError("Use a Git checkout or a source archive with an embedded commit hash")


def default_ocean():
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    return (local / "holoocean" / VERSION / "worlds/Ocean").resolve()


def find_unreal(explicit=None):
    """Unreal Engine 5.3: the given folder, the default Epic location, else the Epic Launcher record."""
    if explicit is not None:
        return explicit.resolve()
    default = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Epic Games/UE_5.3"
    if (default / "Engine/Build/Build.version").is_file():
        return default.resolve()
    record = Path(os.environ.get("ProgramData", "C:/ProgramData")) / "Epic/UnrealEngineLauncher/LauncherInstalled.dat"
    try:
        installed = json.loads(record.read_text(encoding="utf-8-sig")).get("InstallationList", [])
    except (OSError, ValueError, AttributeError):
        installed = []
    for item in installed if isinstance(installed, list) else []:
        location = item.get("InstallLocation") if isinstance(item, dict) else None
        if isinstance(location, str) and location and item.get("AppName") == "UE_5.3":
            return Path(location).resolve()
    return default.resolve()


def windows_tools(ue):
    engine = ue / "Engine"
    version = json.loads((engine / "Build/Build.version").read_text(encoding="utf-8-sig"))
    if (version["MajorVersion"], version["MinorVersion"]) != (5, 3):
        raise ValueError("Unreal Engine 5.3 is required")
    matches = sorted((engine / "Binaries/ThirdParty/DotNet").glob("*/windows/dotnet.exe"))
    ubt = engine / "Binaries/DotNET/UnrealBuildTool/UnrealBuildTool.dll"
    if len(matches) != 1 or not ubt.is_file():
        raise ValueError("The installed Unreal Engine 5.3 toolchain must include bundled .NET and UnrealBuildTool")
    vswhere = (Path(os.environ.get("ProgramFiles(x86)") or os.environ["ProgramFiles"])
               / "Microsoft Visual Studio/Installer/vswhere.exe")
    if not vswhere.is_file() or not subprocess.check_output([
        vswhere, "-latest", "-products", "*", "-requires",
        "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath",
    ]).strip():
        raise ValueError("Install Visual Studio with the x64 C++ build tools and a Windows SDK")
    return version, matches[0], ubt


def logged(command, log_path, cwd, env=None, timeout=None):
    print(f"Running {Path(command[0]).name}. Log: {log_path}", flush=True)
    with log_path.open("wb") as log:
        subprocess.run(command, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT,
                       check=True, timeout=timeout)


def copy_ocean(source, destination, built_exe):
    # Exclude prior sandbox state and the stock game executable and symbols.
    excluded = {"octrees", "saved", "intermediate", "holodeck.exe", "holodeck.pdb"}
    shutil.copytree(source, destination, ignore=lambda _dir, names: [
        name for name in names if name.lower() in excluded
    ])
    shutil.copy2(built_exe, destination / OCEAN_EXE)


def provenance(output, data):
    temporary = output / ".provenance.tmp"
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    temporary.replace(output / "provenance.json")


def install(args):
    if sys.version_info < (3, 11) or not shutil.which("git"):
        raise ValueError("Python 3.11 or newer and Git are required")
    output = args.output.resolve()
    lock = json.loads((ROOT / "patches/manifest.json").read_text(encoding="utf-8"))
    patches = [(name, ROOT / "patches" / f"{name}.patch", lock[name])
               for name in PROFILE_PATCHES[args.profile]]
    for name, patch, expected in patches:
        if sha256(patch) != expected:
            raise ValueError(f"SHA-256 mismatch for patch {name}")
    request = {
        "schema": 1,
        "upstream_version": VERSION,
        "upstream_commit": UPSTREAM_REVISION,
        "patch_repository_version": PROJECT_VERSION,
        "patch_repository_commit": patch_revision(),
        "profile": args.profile,
        "patches": [{"id": name, "sha256": digest} for name, _, digest in patches],
    }
    upstream = args.source.resolve() if args.source else None
    protected = [ROOT]
    if upstream is not None:
        protected.append(upstream)
    if not args.prepare_only:
        if os.name != "nt" or platform.machine().lower() not in ("amd64", "x86_64"):
            raise ValueError("Engine builds require 64-bit Windows")
        official = default_ocean()
        ocean = (args.ocean or official).resolve()
        ue = find_unreal(args.ue)
        protected.extend((ocean, official.parents[2], ue))
    if any(output == p or p in output.parents or output in p.parents for p in protected):
        raise ValueError("Output must be separate from the project, upstream, Unreal and official package")

    status = "prepared" if args.prepare_only else "installed"
    if output.exists():
        return existing_install(output, request, status)
    if upstream is not None:
        git(upstream, "cat-file", "-e", f"{UPSTREAM_REVISION}^{{commit}}")
    else:
        remote = git(ROOT, "ls-remote", "--exit-code", UPSTREAM_URL, f"refs/tags/{UPSTREAM_TAG}")
        if remote.split()[0] != UPSTREAM_REVISION:
            raise ValueError("Authenticated upstream tag does not match the pinned revision")
    if not args.prepare_only:
        validate_ocean(ocean)
        engine_version, dotnet, ubt = windows_tools(ue)

    output.mkdir(parents=True, exist_ok=False)
    logs = output / "logs"
    logs.mkdir()
    source = output / "source"
    data = {**request, "status": "incomplete", "os": platform.platform()}
    provenance(output, data)
    clone = ["git", "clone", "--no-checkout", "-c", "core.autocrlf=false", "-c", "core.longpaths=true"]
    if upstream is not None:
        clone += ["--no-hardlinks", str(upstream)]
    else:
        clone += ["--depth", "1", "--single-branch", "--branch", UPSTREAM_TAG, UPSTREAM_URL]
    logged([*clone, str(source)], logs / "clone.log", output, git_env())
    git(source, "checkout", "--detach", UPSTREAM_REVISION)
    data["patched_git_tree"] = apply_profile(source, UPSTREAM_REVISION, patches)
    provenance(output, data)
    if not args.prepare_only:
        runtime = output / "runtime"
        destination = output / RUNTIME_OCEAN
        python = output / VENV_PYTHON
        env = {key: value for key, value in git_env().items() if key not in ("PYTHONHOME", "PYTHONPATH")}
        env["HOLODECKPATH"] = str(runtime)
        env["DOTNET_CLI_TELEMETRY_OPTOUT"] = "1"
        env["DOTNET_NOLOGO"] = "1"
        scratch = output / "scratch"
        scratch.mkdir()
        env["TMP"] = env["TEMP"] = str(scratch)
        build = [dotnet, ubt, "Holodeck", "Win64", "Development",
                 f"-Project={source / 'engine/Holodeck.uproject'}", "-WaitMutex",
                 "-NoHotReload", f"-MaxParallelActions={args.jobs}",
                 f"-Log={logs / 'unreal-build-tool.log'}"]
        if args.compiler_version:
            build.append(f"-CompilerVersion={args.compiler_version}")
        if args.windows_sdk:
            build.append(f"-WindowsSDKVersion={args.windows_sdk}")
        logged(build, logs / "build.log", ue / "Engine/Source", env)
        exe = destination / OCEAN_EXE
        copy_ocean(ocean, destination, source / "engine/Binaries/Win64/Holodeck.exe")
        logged([sys.executable, "-m", "venv", output / ".venv"], logs / "venv.log", output, env)
        logged([python, "-m", "pip", "install", "--disable-pip-version-check",
                "numpy>=2", source / "client"], logs / "client-install.log", output, env)
        with (logs / "python-packages.txt").open("wb") as packages:
            subprocess.run([python, "-m", "pip", "list", "--format=freeze"], cwd=output,
                           env=env, stdout=packages, check=True)
        build_log = (logs / "build.log").read_text(encoding="utf-8", errors="replace")
        toolchain = re.search(r"Using Visual Studio (\d{4}) ([\d.]+) toolchain .*?Windows ([\d.]+) SDK",
                              build_log)
        data.update(
            unreal_engine=engine_version,
            compiler=({"visual_studio": toolchain[1], "msvc": toolchain[2], "windows_sdk": toolchain[3]}
                      if toolchain else None),
            python_version=platform.python_version(),
            python_client_version=VERSION,
            python_executable=python.relative_to(output).as_posix(),
            executable=exe.relative_to(output).as_posix(),
            executable_sha256=sha256(exe),
            ocean_config_sha256=sha256(destination / "config.json"),
            build_log_sha256=sha256(logs / "build.log"),
        )
        provenance(output, data)
        logged(smoke_command(python, exe, args.profile), logs / "smoke.log", scratch, env, timeout=200)
        data["smoke"] = "passed"
    data.update(status=status, timestamp_utc=datetime.now(timezone.utc).isoformat())
    provenance(output, data)
    return data


def smoke_command(python, exe, profile):
    """The installation smoke test; the sonar rebuild is checked only when the profile has it."""
    command = [python, ROOT / "smoke.py", exe]
    if "sonar-octree" not in PROFILE_PATCHES[profile]:
        command.append("--no-sonar")
    return command


def check_environment(args):
    """Report each prerequisite of a build as (name, ok, detail) without building anything."""
    results = [("Python 3.11 or newer", sys.version_info >= (3, 11), platform.python_version()),
               ("Git", bool(shutil.which("git")), shutil.which("git") or "not found")]
    windows = os.name == "nt" and platform.machine().lower() in ("amd64", "x86_64")
    results.append(("64-bit Windows", windows, platform.platform()))
    ue = find_unreal(args.ue)
    try:
        version = windows_tools(ue)[0] if windows else None
        detail = (f"{ue} ({version['MajorVersion']}.{version['MinorVersion']}.{version['PatchVersion']})"
                  if version else "requires Windows")
        results.append(("Unreal Engine 5.3 and Visual Studio C++ tools", version is not None, detail))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        results.append(("Unreal Engine 5.3 and Visual Studio C++ tools", False, f"{ue}: {error}"))
    ocean = (args.ocean or default_ocean()).resolve()
    try:
        validate_ocean(ocean)
        results.append(("Official Ocean 2.3.0 package", True, str(ocean)))
    except (OSError, ValueError) as error:
        results.append(("Official Ocean 2.3.0 package", False, f"{ocean}: {error}"))
    try:
        if args.source:
            git(args.source.resolve(), "cat-file", "-e", f"{UPSTREAM_REVISION}^{{commit}}")
            detail = f"{args.source.resolve()} contains {UPSTREAM_TAG}"
        else:
            quiet = dict(git_env(), GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
            remote = git(ROOT, "ls-remote", "--exit-code", UPSTREAM_URL, f"refs/tags/{UPSTREAM_TAG}",
                         env=quiet, timeout=60)
            if remote.split()[0] != UPSTREAM_REVISION:
                raise ValueError("upstream tag does not match the pinned revision")
            detail = f"authenticated access to {UPSTREAM_URL}"
        results.append(("HoloOcean 2.3.0 source", True, detail))
    except (OSError, ValueError, IndexError, subprocess.SubprocessError) as error:
        results.append(("HoloOcean 2.3.0 source", False,
                        f"{error}; pass --source or configure Git access to {UPSTREAM_URL}"))
    return results


def version_argument(value):
    if not re.fullmatch(r"\d+(?:\.\d+){1,3}", value):
        raise argparse.ArgumentTypeError("expected a dotted version number")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=PROFILE_PATCHES,
                        help="sonar, sonar-drag or drag (drag correction only)")
    parser.add_argument("--output", type=Path, help="new isolated installation directory")
    parser.add_argument("--source", type=Path, help="an authorized Git checkout containing upstream v2.3.0")
    parser.add_argument("--ue", type=Path, help="installed Unreal Engine 5.3 (defaults to Epic Launcher location)")
    parser.add_argument("--ocean", type=Path, help="authorized local official Windows Ocean 2.3.0 package")
    parser.add_argument("--jobs", type=int, default=4, choices=range(1, 65), metavar="1-64")
    parser.add_argument("--compiler-version", type=version_argument)
    parser.add_argument("--windows-sdk", type=version_argument)
    parser.add_argument("--prepare-only", action="store_true", help="apply patches without building")
    parser.add_argument("--check", action="store_true",
                        help="report the detected prerequisites and exit without building")
    args = parser.parse_args()
    if args.check:
        results = check_environment(args)
        for name, ok, detail in results:
            print(f"[{'ok' if ok else 'missing'}] {name}: {detail}")
        parser.exit(0 if all(ok for _, ok, _ in results) else 1)
    if not args.profile or not args.output:
        parser.error("--profile and --output are required unless --check is given")
    try:
        result = install(args)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Installation failed: {error}\n")
    output = args.output.resolve()
    print(f"Provenance: {output / 'provenance.json'}")
    if result["status"] == "installed":
        print(f"$env:HOLODECKPATH = '{str(output / 'runtime').replace(chr(39), chr(39)*2)}'")
        print(f"& '{str(output / result['python_executable']).replace(chr(39), chr(39)*2)}'")


if __name__ == "__main__":
    main()
