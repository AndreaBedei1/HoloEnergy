# Building the patched HoloOcean 2.3.0 package

This document describes how `tools/build_patched_holoocean.py` produces separate HoloOcean
2.3.0 Ocean packages with and without the drag-units patch
([holoocean_backend.md](holoocean_backend.md)), and how to check them:

```text
checkout source -> apply patch -> build -> assemble package -> manifest -> backend check
```

The installed Ocean package (`%LOCALAPPDATA%/holoocean/2.3.0/worlds/Ocean`) is the reference.
It is only read; its executable, cooked content and Python environment are never modified.
Two separate packages are produced:

| Variant | Source | Purpose |
| --- | --- | --- |
| `rebuilt-before` | tag `v2.3.0`, unmodified | control: must reproduce the official binary's behaviour |
| `patched-after` | tag `v2.3.0` + `patches/holoocean-2.3-drag-units.patch` | corrected drag backend |

## Ways to obtain the corrected backend

| Route | Result | When to use it |
| --- | --- | --- |
| [HoloOcean-Research-Patches](https://github.com/AndreaBedei1/HoloOcean-Research-Patches) installer, profile `drag` (v1.2.0 or later) | isolated `runtime/` with the rebuilt executable, a Python environment with the HoloOcean client, a `provenance.json` receipt | recommended installation ([README](../README.md#installation)); `holoenergy setup-backend` configures HoloEnergy from the receipt |
| Same installer, profile `sonar-drag` | as above, plus the sonar-octree patch | projects that also need runtime sonar rebuilds |
| `tools/build_patched_holoocean.py` (this document) | drag-only `patched-after` package and an unpatched `rebuilt-before` control, each with a build manifest | exact reproduction of the backend behind the published results, and the control build |

All routes apply the same drag patch: `patches/drag-units.patch` of HoloOcean-Research-Patches
and `patches/holoocean-2.3-drag-units.patch` of this repository have the same SHA256
(`00f1b303…`), and `holoenergy setup-backend` accepts an installation only if its receipt
records that hash. None of the routes modifies the installed HoloOcean package. A newly built
executable has its own SHA256 (the toolchain timestamps the binary), so it must pass the
backend check below before quantitative use, and its runs record its identity.

**Precompiled executable.** A rebuilt `Holodeck.exe` (with its `.pdb`) is the only file that
differs from the official Ocean package, so in principle it could be published on its own and
paired with the user's own official package, without redistributing cooked content. It is not
published, for three reasons. The executable is compiled from HoloOcean source that the
HoloOcean team shares only with users who link their GitHub and Epic accounts, and it contains
Unreal Engine code under Epic's EULA; the HoloOcean licence covers its non-Unreal code, but
whether a third party may redistribute such a binary has not been confirmed with the HoloOcean
maintainers. It also depends on the exact cooked content and runtime libraries of Ocean
2.3.0, which the installer checks but a downloaded file would not. And users would have to run
an unsigned 250 MB executable from a third party instead of one built on their machine from
verified source. The installer route needs the same accounts and packages that HoloOcean
already requires, plus Unreal Engine and Visual Studio, and reaches the same result
reproducibly.

## Why a code-only rebuild

The Ocean worlds (`engine/Content/Worlds`) are not in the public HoloOcean repository, so a
full Ocean cook is not possible outside the HoloOcean team. The patch changes one function
body and no reflected type, so the official cooked containers are reused unchanged (NTFS hard
links) next to a rebuilt `Holodeck.exe`. That the rebuild reproduces the official executable is
not assumed: the `rebuilt-before` control must reproduce the official binary's audit numbers
before the `patched-after` results are interpreted.

## Identity of the official binary

The official package ships `Holodeck.pdb`; its paths and the executable strings give:

| Item | Official 2.3.0 Ocean binary |
| --- | --- |
| Engine | Unreal Engine 5.3.2 Launcher build (`++UE5+Release-5.3-CL-29314046`) |
| Project source | a `develop` checkout of HoloOcean (exact commit not embedded) |
| Compiler | MSVC 14.44.35207 (Visual Studio 2022) |
| Windows SDK | 10.0.22621.0 |
| Configuration | Development |
| SHA256 | `8c206c9cc05c640fb2efea6bd43bda33c585536ab16a931c55780855e7602253` |

## Engine options

`--engine-kind` selects the Unreal Engine used for the build.

**`launcher`** builds against an installed Epic Launcher UE 5.3 (the engine family recorded in
the official PDB). Only the Holodeck module is compiled; the installed engine is only read and
the `engine` step does nothing. The packages behind the native results in
`experiments/results/native` were built this way, with these recorded differences from the
official build:

* the Windows SDK given with `--windows-sdk` (10.0.19041.0 for those packages);
* `-Define:PLATFORM_HAS_ASAN_INCLUDE=0`: when the optional MSVC AddressSanitizer headers are
  installed, `ConcurrentLinearAllocator.h` reaches `__has_feature`, which MSVC does not define
  (C4668 is an error); the definition reproduces the configuration of the official build
  machine without editing the installed engine;
* the sonar octree cache (`Windows/Holodeck/Octrees`, about 26 GB) is not copied; HoloOcean
  regenerates it on demand.

**`source`** (default) builds Unreal Engine 5.3.2 from the GitHub tag `5.3.2-release`
(commit `072300df18a94f18077ca20a14224b5d99fee872`, requires a GitHub account linked to Epic
Games) with the toolchain of the official binary:

| Component | Version | Notes |
| --- | --- | --- |
| Unreal Engine | 5.3.2, tag `5.3.2-release` | `Build.version` has `Changelist 0` (source build) |
| Engine dependencies | `GitDependencies.exe`, Win64 only | 20.5 GB instead of 60.9 GB (excluded folders below) |
| MSVC | 14.44.35207 (VS 2022 Build Tools 17.14) | same toolset as the official binary |
| Windows SDK | 10.0.22621.0 | same SDK as the official binary |
| HoloOcean | tag `v2.3.0`, commit `49e70552dfd97273b7dfbe755fbe65d7738b24b7` | cloned with `core.autocrlf=false` |

UnrealBuildTool 5.3 prefers MSVC 14.34–14.36 and SDK 10.0.18362; toolset and SDK are pinned
explicitly. Compiling every engine module with MSVC 14.44 exposes two known UE 5.3
incompatibilities, which the script fixes in the local engine copy after verifying the
original file hash. Neither fix changes semantics, and no Epic source file is redistributed:

| File (UE 5.3.2) | Failure with MSVC 14.44 | Fix | SHA256 before → after |
| --- | --- | --- | --- |
| `Core/Public/Experimental/ConcurrentLinearAllocator.h` | `#elif __has_feature(address_sanitizer)` is evaluated and MSVC does not define `__has_feature` (C4668/C4067 are errors in engine modules) | nest the test under `#elif defined(__has_feature)`; `IS_ASAN_ENABLED` stays `0` | `d97c1ccb…` → `92e5803d…` |
| `D3D12RHI/Private/D3D12CommandContext.h` | `FD3D12DynamicRHI::ResourceCast<RHIType, ObjectType>(…)` on an incomplete class: `<` is parsed as a comparison (C3878/C2760) | `template` disambiguator: `FD3D12DynamicRHI::template ResourceCast<…>(…)` | `8726657d…` → `6877d6ad…` |

Excluded engine dependency folders: `Android IOS TVOS Linux LinuxArm64 Mac osx osx64 HoloLens
Win32 VisionOS Lumin Content Samples Documentation Maya_AnimationRiggingTools P4VUtils
UnrealEngineLauncher`. Engine and plugin `Content` is not needed to compile the game target;
the packaged game uses the official cooked engine content.

The official executable initializes the `EOSShared` plugin, which the GitHub engine does not
compile by default; a cooked game exits at startup when a plugin listed in its cooked manifest
has no compiled module. The source build therefore passes `-EnablePlugin=EOSShared`. The
Launcher engine already provides it.

## Procedure

Run from the repository root (any Python ≥ 3.10). Every step is idempotent and verifies its
inputs; `--dry-run` prints the commands. `--work-root` and `--engine-root` are required; keep
them short, since Windows long paths may be disabled.

```powershell
# Launcher engine (only the Holodeck module is compiled)
python tools/build_patched_holoocean.py --engine-kind launcher `
  --engine-root <ue-5.3-root> --work-root <build-root> `
  --windows-sdk 10.0.19041.0 --steps source build assemble manifest

# Source engine
python tools/build_patched_holoocean.py --work-root <build-root> --engine-root <engine-root> --steps engine
python tools/build_patched_holoocean.py --work-root <build-root> --engine-root <engine-root> --steps source
python tools/build_patched_holoocean.py --work-root <build-root> --engine-root <engine-root> --steps build
python tools/build_patched_holoocean.py --work-root <build-root> --engine-root <engine-root> --steps assemble manifest
```

| Step | Action |
| --- | --- |
| `engine` | source engine only: clone `5.3.2-release`, Win64 dependencies, compatibility fixes |
| `source` | HoloOcean `v2.3.0`: build tree `src/before` and a separate read-only patched checkout `src/after` |
| `build` | build the pristine tree (`rebuilt-before`), apply the patch, rebuild incrementally (`patched-after`), restore the tree |
| `assemble` | separate packages next to the official cooked containers |
| `manifest` | `holoenergy_build_manifest.json` per package: commands, versions, hashes |

The UnrealBuildTool command, the same for both variants on one tree, is:

```text
<engine-root>\Engine\Build\BatchFiles\Build.bat Holodeck Win64 Development
  -Project=<build-root>\src\before\engine\Holodeck.uproject -WaitMutex -NoHotReload
  -DisableAdaptiveUnity -CompilerVersion=14.44.35207 -WindowsSDKVersion=10.0.22621.0
  -EnablePlugin=EOSShared -MaxParallelActions=10 -Log=<build-root>\logs\ubt_<variant>.log
```

In PowerShell, quote the `-CompilerVersion=` and `-WindowsSDKVersion=` arguments; unquoted,
PowerShell splits `14.44.35207` into two batch arguments.

HoloOcean's targets keep legacy build settings, so with the source engine UnrealBuildTool
compiles the whole engine into the project's `Intermediate` directory (about 20 GB). The
`after` variant is therefore built by applying the patch to the same tree and rebuilding
incrementally (only the Holodeck module and the link change). The script checks that the
patched file built is byte-identical to the one in `src/after`.

## Package layout

```text
<build-root>/packages/<variant>/Ocean/
  config.json, *.json, materials.csv                    copied from the official package
  Windows/Holodeck.exe, Engine/**, Manifest_*            copied
  Windows/Holodeck/Binaries/Win64/Holodeck.exe|.pdb     rebuilt
  Windows/Holodeck/Binaries/Win64/*.dll, D3D12/*        copied
  Windows/Holodeck/Content/Paks/*                       NTFS hard links to the official files
  holoenergy_build_manifest.json                        provenance (commands, versions, hashes)
```

`Saved/` folders of earlier runs are not copied. The hard links share the official bytes
without a second 5.4 GB copy; the runtime only reads them, and their SHA256 is checked against
the archived original values.

## Checking a package

Every native tool accepts the package executable. A package is used for quantitative work only
if the backend check prints `PASS` (drag observed/expected 1.000000, physics/client step
1.000000 at 100 Hz):

```powershell
$after = '<build-root>/packages/patched-after/Ocean/Windows/Holodeck/Binaries/Win64/Holodeck.exe'
& $py tools/check_holoocean_backend.py --binary $after --source-dir <build-root>/src/after --ticks-per-sec 100
```

`holoenergy.native.backend.make_env` and `tools/holoocean_backend.py` start any package with
the same parameters as `holoocean.make`, so the installed, rebuilt and patched binaries differ
only in the executable. Results of the control and the patched package:
[holoocean_backend.md, section 3](holoocean_backend.md#3-backend-check).

A rebuild reproduces the backend check, not the binary hash (the toolchain timestamps the
binary). The package used for the native results in this repository is recorded in every run
summary (`provenance.backend`):

| Item | SHA256 |
| --- | --- |
| `Holodeck.exe` (255722496 bytes) | `9575fb022403130844a5758bb72168402cb872e61ddf8146995510a97b064120` |
| `Holodeck.pdb` | `5b550ef34763ed0a1ac19701a48ec11e371c243731a1fe83ecdd70a5c156bf7e` |
| `config.json` | `f9830d1a259645a8671e26a614c5e8be8750afe7c0ccba4612ed84e01d660bcd` |
| `holoenergy_build_manifest.json` | `219b74d4925a5fa1a4e9ad58e2a2031d60d47e6a2730d6b2715976b815dc234a` |
| Patch (`patches/holoocean-2.3-drag-units.patch`) | `00f1b30383f4f40544a44c8660b84c4ade31c25bf6409b0d662a21728ab488fa` |
| HoloOcean source commit | `49e70552dfd97273b7dfbe755fbe65d7738b24b7` (tag `v2.3.0`) |

The 100 Hz traces of the native runs can be packed into a self-verifying archive with
`tools/make_trace_archive.py` and checked with `tools/verify_trace_archive.py`.

## Side effects and revert

* The build creates `<engine-root>` (source engine only) and `<build-root>` (checkouts, logs,
  packages). No system setting, Visual Studio installation, engine registration or installed
  HoloOcean file is changed.
* The first run of the .NET 6 SDK bundled with UnrealBuildTool may print its first-run notice
  and create an untrusted ASP.NET Core development certificate in the user store. The script
  sets `DOTNET_CLI_TELEMETRY_OPTOUT=1`, `DOTNET_NOLOGO=1`,
  `DOTNET_SKIP_FIRST_TIME_EXPERIENCE=1` and `DOTNET_GENERATE_ASPNET_CERTIFICATE=false`.
* To revert, delete `<build-root>\packages\patched-after` (or omit `--binary` to use the
  installed package). In a source checkout the patch is reversed with
  `git apply --reverse patches/holoocean-2.3-drag-units.patch`.
