"""Assemble the Tauri static feed for manually attaching to an existing release."""
import json
from pathlib import Path
import re
import shutil
import sys
from urllib.parse import quote

from migration_assets import TARGETS

BASE = 'https://github.com/Fwind43/GenericAgent-Harness/releases/download'


def main(tag: str, artifacts: Path) -> None:
    if not re.fullmatch(r'v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?', tag):
        raise ValueError('Expected a vX.Y.Z[-pre] release tag')
    platforms, names = {}, set()
    for artifact, target in TARGETS.items():
        suffix = target.updater_suffix or Path(target.installer_glob).suffix
        files = sorted((artifacts / artifact).rglob(f'*{suffix}.sig'))
        if len(files) != 1:
            raise ValueError(f'{artifact}: expected one signed {suffix}, got {len(files)}')
        sig, = files
        archive = sig.with_suffix('')
        release_name = target.filename(tag[1:], suffix)
        if not archive.is_file():
            raise ValueError(f'Missing signed payload: {archive}')
        signature = sig.read_text(encoding='utf-8').strip()
        if not signature or release_name in names:
            raise ValueError(f'Invalid signature or duplicate: {archive}')
        names.add(release_name)
        shutil.copyfile(archive, artifacts / release_name)
        platforms[target.updater_key] = {'signature': signature, 'url': f'{BASE}/{quote(tag)}/{release_name}'}
        print(f'Attach {archive} as {release_name}')
    (artifacts / 'tauri-latest.json').write_text(
        json.dumps({'version': tag, 'platforms': platforms}, indent=2) + '\n', encoding='utf-8',
    )


if __name__ == '__main__':
    main(sys.argv[1], Path(sys.argv[2]))
