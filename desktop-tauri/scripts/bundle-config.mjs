// Write an overlay next to tauri.conf.json. Development does not require staged resources.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const shell = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const stage = path.join(shell, '..', 'desktop', 'stage');
const python = process.platform === 'win32' ? 'python/python.exe' : 'python/bin/python3';
for (const name of [python, 'py/ga_harness/plugins/ui-web/dist/index.html', 'py/genericagent/agentmain.py']) {
  if (!fs.statSync(path.join(stage, name), { throwIfNoEntry: false })?.isFile()) {
    throw new Error(`Missing staged resource: ${name}. Run desktop/scripts/prepare.mjs first.`);
  }
}

const version = (process.argv[2] || JSON.parse(fs.readFileSync(path.join(shell, 'tauri.conf.json'), 'utf8')).version).replace(/^v/, '');
if (!/^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?$/.test(version)) throw new Error('Expected vX.Y.Z[-pre]');
const pubkey = Boolean(process.env.GAH_TAURI_UPDATER_PUBKEY?.trim());
const signing = Boolean(process.env.TAURI_SIGNING_PRIVATE_KEY?.trim());
if (pubkey !== signing) throw new Error('Configure both the Tauri updater public key and signing key, or neither');
// The Electron handoff package is per-user only: no UAC prompt, and it keeps the updater
// public key so the installed app can update normally. The regular feed is still built from `both`.
const installMode = process.env.GAH_TAURI_INSTALL_MODE?.trim() || 'both';
if (!['both', 'currentUser'].includes(installMode)) throw new Error(`Unsupported GAH_TAURI_INSTALL_MODE: ${installMode}`);
const config = {
  version,
  ...(signing ? { plugins: { updater: { pubkey: process.env.GAH_TAURI_UPDATER_PUBKEY.trim() } } } : {}),
  bundle: {
    active: true,
    createUpdaterArtifacts: signing && installMode === 'both',
    resources: { '../desktop/stage/python/': 'runtime/python/', '../desktop/stage/py/': 'runtime/py/' },
    windows: { nsis: { installMode, languages: ['SimpChinese', 'English'], displayLanguageSelector: false, template: 'windows/installer.nsi', installerHooks: 'windows/hooks.nsh' } },
  },
};
fs.writeFileSync(path.join(shell, '.bundle-config.json'), JSON.stringify(config, null, 2) + '\n');
