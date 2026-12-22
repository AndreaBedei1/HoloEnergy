"""Download the measured cell data listed in MANIFEST.json and check every SHA-256.

The Panasonic 18650PF files (Kollmeyer, Mendeley Data, doi:10.17632/wykht8y7tg.1, CC BY 4.0)
are fetched from the public GitHub mirror cited by gz_ecm_battery_plugin; each file must
match the SHA-256 recorded in MANIFEST.json, which equals the hash published by Mendeley for
the archived record. With ``--with-gz`` the gz_ecm_battery_plugin v1.3.0 archive (Zenodo,
doi:10.5281/zenodo.22905761, MIT) is also fetched; only its reported-metrics CSV is read.

    python experiments/battery_validation/fetch_data.py <data_dir> [--with-gz]
"""

import argparse
import hashlib
import json
import pathlib
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("data_dir", type=pathlib.Path)
    ap.add_argument("--with-gz", action="store_true")
    args = ap.parse_args()
    manifest = json.loads((HERE / "MANIFEST.json").read_text(encoding="utf-8"))
    for entry in manifest["files"]:
        if entry["file"].startswith("zenodo_gz_ecm/") and not args.with_gz:
            continue
        target = args.data_dir / entry["file"]
        if not (target.exists() and sha256(target) == entry["sha256"]):
            target.parent.mkdir(parents=True, exist_ok=True)
            request = urllib.request.Request(
                entry["downloaded_from"], headers={"User-Agent": "holoenergy-fetch/1"}
            )
            with urllib.request.urlopen(request, timeout=120) as response:
                target.write_bytes(response.read())
        digest = sha256(target)
        if digest != entry["sha256"]:
            target.unlink()
            raise SystemExit(f"SHA-256 mismatch for {entry['file']}: {digest}")
        print(f"ok  {entry['file']}")


if __name__ == "__main__":
    main()
