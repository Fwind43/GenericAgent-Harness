"""Publish Tauri installers and describe them to the Electron handoff client.

usage: migration_assets.py <update.json> <tauri-artifacts-dir> <release-out-dir>

Publish installers using the Electron release filename convention and add
update.json "tauriMigrationV2" (macOS, Linux) and "tauriMigrationV3" (Windows):
{"<platform>-<arch>": {"file", "sha256", "size"}}.
Windows hands off to a separate per-user installer: Electron v0.1.5 starts it from a
hidden PowerShell, where the regular installer's elevation prompt has no visible owner.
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
    # A distinct installer for the Electron handoff, published as "<name>-migration<ext>".
    handoff_glob: str | None = None

    def filename(self, version: str, suffix: str) -> str:
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?", version):
            raise ValueError(f"Invalid release version: {version!r}")
        return f"GenericAgent-Harness-{version}-{self.package_platform}{suffix}"


TARGETS = {
    "tauri-windows-x64": ReleaseTarget("win-x64", "win32-x64", "windows-x86_64", "*-setup.exe", handoff_glob="*-migration.exe"),
    "tauri-macos-arm64": ReleaseTarget("mac-arm64", "darwin-arm64", "darwin-aarch64", "*.dmg", ".app.tar.gz"),
    "tauri-macos-x64": ReleaseTarget("mac-x64", "darwin-x64", "darwin-x86_64", "*.dmg", ".app.tar.gz"),
    "tauri-linux-x64": ReleaseTarget("linux-x86_64", "linux-x64", "linux-x86_64", "*.AppImage"),
}


def publish(artifacts: Path, out: Path, artifact: str, pattern: str, name_for) -> Path:
    found = sorted((artifacts / artifact).rglob(pattern))
    if len(found) != 1:
        sys.exit(f"{artifact}: expected one {pattern}, found {[str(p) for p in found]}")
    installer, = found
    destination = out / name_for(installer.suffix)
    if destination.exists():
        if not filecmp.cmp(installer, destination, shallow=False):
            sys.exit(f"Conflicting release assets named {destination.name}")
    else:
        shutil.copyfile(installer, destination)
    return destination


def main(update_json: Path, artifacts: Path, out: Path) -> None:
    info = json.loads(update_json.read_text(encoding="utf-8"))
    version = info["version"]
    table = {}
    for artifact, target in TARGETS.items():
        destination = publish(artifacts, out, artifact, target.installer_glob, lambda ext: target.filename(version, ext))
        if target.handoff_glob:
            destination = publish(
                artifacts, out, artifact, target.handoff_glob,
                lambda ext: target.filename(version, f"-migration{ext}"),
            )
        data = destination.read_bytes()
        table[target.handoff_key] = {"file": destination.name, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
    info.pop("tauri", None)
    # Windows shells up to 0.1.5 read only V2 and cannot start the installer: keep Windows out of
    # it so they update the shell first. Fixed shells read both keys.
    info["tauriMigrationV2"] = {k: v for k, v in table.items() if not k.startswith("win32-")}
    info["tauriMigrationV3"] = {k: v for k, v in table.items() if k.startswith("win32-")}
    update_json.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(table, indent=2))


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
