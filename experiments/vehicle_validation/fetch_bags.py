"""Download the ROS bags listed in MANIFEST.json and check every SHA-256.

The bags are members of one 16 GB zip archive (MHKDR submission 646, CC BY 4.0). Each used
member is read from the remote archive with HTTP range requests, so only those members are
transferred. Standard library only:

    python -I fetch_bags.py <data_dir>
"""

import hashlib
import io
import json
import pathlib
import sys
import urllib.request
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
HEADERS = {"User-Agent": "holoenergy-fetch/1"}


class RemoteFile(io.RawIOBase):
    """Seekable read-only view of a URL served with HTTP range support."""

    def __init__(self, url):
        head = urllib.request.Request(url, method="HEAD", headers=HEADERS)
        with urllib.request.urlopen(head, timeout=60) as response:
            if response.headers.get("Accept-Ranges") != "bytes":
                raise SystemExit("the server does not accept range requests")
            self.size = int(response.headers["Content-Length"])
        self.url, self.pos = url, 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=0):
        self.pos = {0: offset, 1: self.pos + offset, 2: self.size + offset}[whence]
        return self.pos

    def readinto(self, buffer):
        n = min(len(buffer), self.size - self.pos)
        if n <= 0:
            return 0
        request = urllib.request.Request(
            self.url, headers={**HEADERS, "Range": f"bytes={self.pos}-{self.pos + n - 1}"}
        )
        with urllib.request.urlopen(request, timeout=120) as response:
            data = response.read()
        buffer[: len(data)] = data
        self.pos += len(data)
        return len(data)


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    target_dir = pathlib.Path(sys.argv[1])
    target_dir.mkdir(parents=True, exist_ok=True)
    manifest = json.loads((HERE / "MANIFEST.json").read_text(encoding="utf-8"))
    archive = None
    for entry in (m for m in manifest["members"] if m["used"]):
        target = target_dir / entry["member"]
        if not (target.exists() and sha256(target) == entry["sha256"]):
            if archive is None:
                remote = RemoteFile(manifest["dataset"]["archive"])
                if remote.size != manifest["dataset"]["archive_size_bytes"]:
                    raise SystemExit("the remote archive changed size")
                archive = zipfile.ZipFile(io.BufferedReader(remote, buffer_size=1 << 20))
            with archive.open(entry["member"]) as src, target.open("wb") as dst:
                for block in iter(lambda src=src: src.read(1 << 20), b""):
                    dst.write(block)
        digest = sha256(target)
        if digest != entry["sha256"]:
            target.unlink()
            raise SystemExit(f"SHA-256 mismatch for {entry['member']}: {digest}")
        print(f"ok  {entry['member']}")


if __name__ == "__main__":
    main()
