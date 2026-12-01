"""Publish Tauri installers and describe them to the Electron handoff client.

usage: migration_assets.py <update.json> <tauri-artifacts-dir> <release-out-dir>

Copies one installer per platform into the release directory under a stable name and adds
update.json "tauriMigrationV2": {"<platform>-<arch>": {"file", "sha256", "size"}}.
Do not emit the old "tauri" key: unpatched Electron shells would migrate before they
could offer the replacement shell.
"""
import hashlib
import json
import shutil
import sys
from pathlib import Path

# artifact name -> (Node platform-arch key, file pattern, stable file name)
TARGETS = {
    "tauri-windows-x64": ("win32-x64", "*-setup.exe", "ga-harness-tauri-windows-x64-setup.exe"),
    "tauri-macos-arm64": ("darwin-arm64", "*.dmg", "ga-harness-tauri-macos-arm64.dmg"),
    "tauri-macos-x64": ("darwin-x64", "*.dmg", "ga-harness-tauri-macos-x64.dmg"),
    "tauri-linux-x64": ("linux-x64", "*.AppImage", "ga-harness-tauri-linux-x64.AppImage"),
}


def main(update_json: Path, artifacts: Path, out: Path) -> None:
    info = json.loads(update_json.read_text(encoding="utf-8"))
    table = {}
    for artifact, (key, pattern, name) in TARGETS.items():
        found = sorted((artifacts / artifact).rglob(pattern))
        if len(found) != 1:
            sys.exit(f"{artifact}: expected one {pattern}, found {[str(p) for p in found]}")
        target = out / name
        shutil.copyfile(found[0], target)
        data = target.read_bytes()
        table[key] = {"file": name, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
    info.pop("tauri", None)
    info["tauriMigrationV2"] = table
    update_json.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(table, indent=2))


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
