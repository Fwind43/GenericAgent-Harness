"""Publish the last migration-capable Electron shells for older desktop updaters."""
import filecmp
import hashlib
import json
import re
import sys
import tempfile
from pathlib import Path
from urllib.request import urlopen

REPO = "https://github.com/Fwind43/GenericAgent-Harness/releases/download"
VERSION = "0.1.5"
PREFIX = f"GenericAgent-Harness-{VERSION}-"
# Windows 0.1.5 cannot start the Tauri installer, so Windows goes through a repaired shell that is
# published as a prerelease. Its tag does not start with "v": it must not run the release workflow.
WIN_VERSION = "0.1.6-bridge.1"
# The original electron-updater manifests contain the version, filenames and SHA-512s.
# The macOS and Linux archive updaters instead build their URL from update.json.version.
ASSETS = {
    f"electron-v{WIN_VERSION}": {
        "latest.yml": "eed44cdc1e19d7ee113ffc6b8daf21988081e2d826bc554f07c64c1d59226e28",
        f"GenericAgent-Harness-{WIN_VERSION}-win-x64.exe": "690c1e0c3500c17968e17adeb9217400b6d606c4faa99b11ac7631e08d9d29e1",
    },
    f"v{VERSION}": {
        "latest-linux.yml": "97a8e513c263fab37cfdd7734bd00c35d75a4b2d36da2d58aed0b6dd75da3389",
        PREFIX + "linux-x86_64.AppImage": "6eaa472dab0ef0ac2107eefb8094121b7a0f35f390f5e3ee542664c95166b37c",
        PREFIX + "mac-arm64.zip": "6eebfb6e6cee243d2f05f216ba79229b94d7e1b185ba101b07e4cb972e2271cd",
        PREFIX + "mac-x64.zip": "c3bd50097c5b7000bff75b9ba17596cc0c9d3f13d8351a98b8818ea4220cea40",
        PREFIX + "linux-x64.tar.gz": "86debbc4ae43a9da873bbec27e414d7f12f9a677f39c16addf0dae11b9205c41",
    },
}


def main(manifest: Path, out: Path) -> None:
    version = json.loads(manifest.read_text(encoding="utf-8"))["version"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.+-]+)?", version):
        sys.exit(f"Invalid desktop release version: {version!r}")
    with tempfile.TemporaryDirectory(dir=out) as directory:
        staging = Path(directory)
        for tag, name, expected in ((t, n, h) for t, files in ASSETS.items() for n, h in files.items()):
            dest = name.replace(PREFIX, f"GenericAgent-Harness-{version}-", 1) if name.endswith((".zip", ".tar.gz")) else name
            target = staging / dest
            digest = hashlib.sha256()
            with urlopen(f"{REPO}/{tag}/{name}", timeout=90) as source, target.open("xb") as output:
                while chunk := source.read(1024 * 1024):
                    digest.update(chunk)
                    output.write(chunk)
            if digest.hexdigest() != expected:
                sys.exit(f"Digest mismatch for {tag}/{name}")
            existing = out / dest
            if existing.exists() and not filecmp.cmp(target, existing, shallow=False):
                sys.exit(f"Conflicting release assets named {dest}")
            print(f"Verified {tag}/{name} for {dest}")
        for asset in staging.iterdir():
            asset.replace(out / asset.name)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: electron-bridge.py <update.json> <release-out-dir>")
    main(Path(sys.argv[1]), Path(sys.argv[2]))
