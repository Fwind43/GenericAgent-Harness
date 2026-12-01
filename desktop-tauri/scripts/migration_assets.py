"""Publish Tauri installers and describe them to the Electron handoff client.

usage: migration_assets.py <update.json> <tauri-artifacts-dir> <release-out-dir>

Publish installers using the Electron release filename convention and add
update.json "tauriMigrationV2": {"<platform>-<arch>": {"file", "sha256", "size"}}.
Do not emit the old "tauri" key: unpatched Electron shells would migrate before they
could offer the replacement shell.
"""
import filecmp
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path
from typing import NamedTuple


class ReleaseTarget(NamedTuple):
    package_platform: str
    handoff_key: str
    updater_key: str
    installer_glob: str
    # Windows and Linux sign the installer itself. macOS signs a separate app archive.
    updater_suffix: str | None = None

    def filename(self, version: str, suffix: str) -> str:
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?", version):
            raise ValueError(f"Invalid release version: {version!r}")
        return f"GenericAgent-Harness-{version}-{self.package_platform}{suffix}"


TARGETS = {
    "tauri-windows-x64": ReleaseTarget("win-x64", "win32-x64", "windows-x86_64", "*-setup.exe"),
    "tauri-macos-arm64": ReleaseTarget("mac-arm64", "darwin-arm64", "darwin-aarch64", "*.dmg", ".app.tar.gz"),
    "tauri-macos-x64": ReleaseTarget("mac-x64", "darwin-x64", "darwin-x86_64", "*.dmg", ".app.tar.gz"),
    "tauri-linux-x64": ReleaseTarget("linux-x86_64", "linux-x64", "linux-x86_64", "*.AppImage"),
}


def main(update_json: Path, artifacts: Path, out: Path) -> None:
    info = json.loads(update_json.read_text(encoding="utf-8"))
    table = {}
    for artifact, target in TARGETS.items():
        found = sorted((artifacts / artifact).rglob(target.installer_glob))
        if len(found) != 1:
            sys.exit(f"{artifact}: expected one {target.installer_glob}, found {[str(p) for p in found]}")
        installer, = found
        name = target.filename(info["version"], installer.suffix)
        destination = out / name
        if destination.exists():
            if not filecmp.cmp(installer, destination, shallow=False):
                sys.exit(f"Conflicting release assets named {name}")
        else:
            shutil.copyfile(installer, destination)
        data = destination.read_bytes()
        table[target.handoff_key] = {"file": name, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
    info.pop("tauri", None)
    info["tauriMigrationV2"] = table
    update_json.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(table, indent=2))


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
