// Versioned Electron-to-Tauri handoff. Contains paths only.
'use strict';

const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const { randomUUID } = require('node:crypto');

function automaticManifestPath() {
  return path.join(os.homedir(), '.ga-harness-migration', 'electron-to-tauri.json');
}

async function directory(value) {
  if (typeof value !== 'string' || !path.isAbsolute(value)) throw new Error('Expected an absolute source directory');
  const resolved = await fs.realpath(value);
  if (!(await fs.stat(resolved)).isDirectory()) throw new Error('Migration source must be a directory');
  return resolved;
}

async function migrationManifest(backend, sourceVersion, installDir) {
  const harnessHome = await directory(backend.dataDir().path);
  const gaRoot = await directory(backend.runningGaRoot?.path);
  if (!(await fs.stat(path.join(gaRoot, 'agentmain.py'))).isFile()) throw new Error('GenericAgent entry point is missing');
  const relative = installDir ? path.relative(await directory(installDir), gaRoot) : null;
  const inInstall = relative !== null && relative !== '..' && !relative.startsWith('..' + path.sep) && !path.isAbsolute(relative);
  return {
    schema: 1,
    source: 'gah-electron',
    sourceVersion,
    id: randomUUID(),
    createdAt: new Date().toISOString(),
    harnessHome,
    gaRoot,
    gaRootMode: inInstall || backend.runningGaRoot.source === 'bundled' ? 'copy' : 'reuse',
  };
}

async function writeMigrationManifest(file, manifest, { replace = false } = {}) {
  // Publish a complete file without overwriting another file, even if the name was claimed
  // after the save dialog closed. The temporary file lives on the same filesystem.
  const temp = await fs.mkdtemp(path.join(path.dirname(file), '.gah-handoff-'));
  const pending = path.join(temp, 'handoff.json');
  try {
    const handle = await fs.open(pending, 'wx', 0o600);
    try {
      await handle.writeFile(JSON.stringify(manifest, null, 2) + '\n', 'utf8');
      await handle.sync();
    } finally {
      await handle.close();
    }
    if (replace) await fs.rename(pending, file);
    else await fs.link(pending, file);
  } finally {
    await fs.rm(temp, { recursive: true, force: true });
  }
}

async function publishMigrationManifest(manifest) {
  const file = automaticManifestPath();
  await fs.mkdir(path.dirname(file), { recursive: true, mode: 0o700 });
  await writeMigrationManifest(file, manifest, { replace: true });
}

module.exports = { migrationManifest, writeMigrationManifest, publishMigrationManifest };
