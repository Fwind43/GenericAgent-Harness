// Spawns and supervises the Python ui-web backend for the desktop shell.
//
// Contract with ga_harness/plugins/ui-web (see its module docstring):
//   GAH_WEB_PORT=0                 bind a free port on 127.0.0.1 (never the 8765 web instance)
//   GAH_WEB_OPEN_BROWSER=0         the shell owns the window
//   GAH_WEB_TOKEN=<token>          every request needs it; the page enters via /?gah_token=
//   GAH_WEB_TOKEN_FILE=<path>      <userData>/backend-token: random once, then reused so remote
//                                  links (web-lan/web-tailscale) survive restarts; the backend
//                                  writes runtime changes (plugin "reset token") back to it
//   GAH_WEB_READY_FILE=<path>      {"url","pid"} appears once the server listens
//   GAH_STARTUP_PROGRESS_FILE=<p>  {"pid","seq","stage","detail","ts"} rewritten at each startup
//                                  stage (ga_harness/startup.py); any change keeps waitReady waiting
//   GAH_WEB_EXIT_ON_STDIN_EOF=1    backend stops by itself if this process dies
'use strict';

const { spawn, spawnSync } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const REPO = path.resolve(__dirname, '..', '..');

// ---- Versions and updated code ---------------------------------------------------------
// A release ships the shell installer and a small "app bundle" (just the ga_harness package).
// Code-only updates unpack into <userData>/app/<version>/ga_harness; app/state.json records
// {"current", "previous", "bad": [...]}. The packaged resources/py stays the last fallback.

function parseVersion(v) {
  const m = /^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?/.exec(String(v || '').trim());
  return m ? { nums: [Number(m[1]), Number(m[2]), Number(m[3])], pre: m[4] || null } : null;
}

// -1 / 0 / 1; unparsable versions sort first. A prerelease sorts before its release.
function compareVersions(a, b) {
  const x = parseVersion(a);
  const y = parseVersion(b);
  if (!x || !y) return (x ? 1 : 0) - (y ? 1 : 0);
  for (let i = 0; i < 3; i += 1) if (x.nums[i] !== y.nums[i]) return x.nums[i] < y.nums[i] ? -1 : 1;
  if (x.pre === y.pre) return 0;
  if (!x.pre) return 1;
  if (!y.pre) return -1;
  return x.pre.localeCompare(y.pre, 'en', { numeric: true }) < 0 ? -1 : 1;
}

// __version__ of the ga_harness package under `dir`, or null.
function readCodeVersion(dir) {
  try {
    const text = fs.readFileSync(path.join(dir, 'ga_harness', '__init__.py'), 'utf8');
    const m = /^__version__\s*=\s*["']([^"']+)["']/m.exec(text);
    return m ? m[1] : null;
  } catch { return null; }
}

function appDir(userData) { return path.join(userData, 'app'); }

function readAppState(userData) {
  try {
    const data = JSON.parse(fs.readFileSync(path.join(appDir(userData), 'state.json'), 'utf8'));
    return { current: data.current || null, previous: data.previous || null, bad: Array.isArray(data.bad) ? data.bad.map(String) : [] };
  } catch { return { current: null, previous: null, bad: [] }; }
}

function writeAppState(userData, state) {
  const file = path.join(appDir(userData), 'state.json');
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const tmp = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, `${JSON.stringify(state, null, 2)}\n`, 'utf8');
  fs.renameSync(tmp, file);
}

// The newest usable updated code, if it is newer than what the installer shipped.
function selectUpdatedCode(userData, builtinVersion) {
  const state = readAppState(userData);
  for (const version of [state.current, state.previous]) {
    if (!version || state.bad.includes(version)) continue;
    const dir = path.join(appDir(userData), version);
    if (readCodeVersion(dir) !== version) continue;
    if (compareVersions(version, builtinVersion) <= 0) continue;   // a newer installer wins
    return { dir, version, source: 'update' };
  }
  return null;
}

// Where the backend comes from. Packaged builds carry a standalone CPython under
// resources/python and the ga_harness package under resources/py (see scripts/prepare.mjs);
// a code-only update replaces resources/py with <userData>/app/<version>.
// From source we use the repository checkout and its .venv.
function runtime(resourcesPath, userData, builtinVersion) {
  if (resourcesPath) {
    const python = process.platform === 'win32'
      ? path.join(resourcesPath, 'python', 'python.exe')
      : path.join(resourcesPath, 'python', 'bin', 'python3');
    const builtin = path.join(resourcesPath, 'py');
    const code = selectUpdatedCode(userData, builtinVersion)
      || { dir: builtin, version: readCodeVersion(builtin) || builtinVersion, source: 'builtin' };
    return { python, cwd: code.dir, pythonPath: code.dir, code };
  }
  const venv = process.platform === 'win32'
    ? path.join(REPO, '.venv', 'Scripts', 'python.exe')
    : path.join(REPO, '.venv', 'bin', 'python');
  const python = fs.existsSync(venv) ? venv : (process.platform === 'win32' ? 'python' : 'python3');
  return { python, cwd: REPO, pythonPath: null, code: { dir: REPO, version: readCodeVersion(REPO), source: 'source' } };
}

// Optional <userData>/desktop.json:
//   {"ga_root": "...", "python": "...", "args": [...], "cwd": "...", "env": {},
//    "update": {"mirror": "", "auto_check": true}}
// ga_root and update are written by the shell itself (folder picker, tray menu).
function readSettingsFile(file) {
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch (err) {
    if (err.code === 'ENOENT') return {};
    throw new Error(`${file}: ${err.message}`);
  }
}

function loadSettings(userData, rt) {
  const file = path.join(userData, 'desktop.json');
  const data = readSettingsFile(file);
  return {
    file,
    gaRoot: typeof data.ga_root === 'string' ? data.ga_root : null,
    python: process.env.GAH_DESKTOP_PYTHON || data.python || rt.python,
    args: Array.isArray(data.args) ? data.args.map(String) : [],
    cwd: data.cwd || rt.cwd,
    pythonPath: rt.pythonPath,
    env: data.env && typeof data.env === 'object' ? data.env : {},
  };
}

// ---- GenericAgent checkout ------------------------------------------------------------
// The backend needs GA's agentmain.py. Mirror ga_harness/launcher.resolve_ga_root so the shell
// can check *before* spawning and ask the user instead of letting the backend die with code 2.

function isGaRoot(dir) {
  return typeof dir === 'string' && dir !== '' && fs.existsSync(path.join(dir, 'agentmain.py'));
}

// ---- Bundled GenericAgent ---------------------------------------------------------------
// Packaged builds carry GA's source at <code>/genericagent, pinned by desktop/GA_REF. GA
// writes its state next to its code (mykey.py, memory/, temp/) and users or the Agent itself
// may customize/update the GA checkout in place, so the shell only seeds the writable copy
// (see bundledGaDir for where it lives) when it does not exist yet — an existing copy is
// never overwritten on launch or update.

const GA_REF_FILE = '.gah-ga-ref';
const BUNDLED = 'bundled';   // desktop.json ga_root value that selects the shipped copy
const EMPTY_MYKEY = `# GenericAgent model configuration.
# Add models in GenericAgent-Harness: Settings > Models (they are written to this file).
`;

function readGaRef(dir) {
  try { return fs.readFileSync(path.join(dir, GA_REF_FILE), 'utf8').trim() || null; } catch { return null; }
}

// Where the copy lives. Windows (per-user NSIS install, user-writable): next to the app at
// <install dir>/GenericAgent, so it is easy to find; the installer keeps that folder on
// upgrades and asks before deleting it on uninstall (resources/installer.nsh). macOS (signed
// .app bundle, replaced on update), Linux, running from source, or an install dir that is
// not writable: <userData>/GenericAgent. A copy left in <userData> by older versions is
// moved over once; if that fails the old location keeps being used, nothing is lost.
// Installs under Program Files rely on the installer creating the folder (customInstall).
function legacyGaDir(userData) { return path.join(userData, 'GenericAgent'); }

function installGaDir(resourcesPath) {
  if (process.platform !== 'win32' || !resourcesPath) return null;
  return path.join(path.dirname(resourcesPath), 'GenericAgent');
}

function dirWritable(dir) {
  const probe = path.join(dir, `.gah-write-test-${process.pid}`);
  try {
    fs.writeFileSync(probe, '');
    fs.unlinkSync(probe);
    return true;
  } catch {
    return false;
  }
}

function moveGaCopy(from, to) {
  try {
    fs.renameSync(from, to);
    return true;
  } catch (err) {
    if (err.code !== 'EXDEV') return false;   // busy/locked: keep using the old location
  }
  // Different drive: copy, then keep the old folder as a backup instead of deleting it.
  const tmp = `${to}.${process.pid}.tmp`;
  try {
    fs.cpSync(from, tmp, { recursive: true, errorOnExist: true, force: false });
    fs.renameSync(tmp, to);
  } catch {
    try { fs.rmSync(tmp, { recursive: true, force: true }); } catch { /* leave it */ }
    return false;
  }
  try { fs.renameSync(from, `${from}.moved`); } catch { /* both copies stay; the new one wins */ }
  return true;
}

// The installer pre-creates <install dir>/GenericAgent (writable for the user even under
// Program Files), so the target may already exist but be empty. Copy the old copy into it;
// a marker file makes an interrupted copy restart on the next launch.
const MIGRATING = '.gah-migrating';

function fillGaCopy(from, to) {
  const marker = path.join(to, MIGRATING);
  try {
    fs.writeFileSync(marker, '');
    fs.cpSync(from, to, { recursive: true, force: true });
    fs.unlinkSync(marker);
  } catch {
    return false;   // marker stays: retried next start, the old location is used meanwhile
  }
  try { fs.renameSync(from, `${from}.moved`); } catch { /* both copies stay; the new one wins */ }
  return true;
}

function needsFill(dir) {
  try {
    const names = fs.readdirSync(dir);
    return names.length === 0 || names.includes(MIGRATING);
  } catch {
    return false;
  }
}

function bundledGaDir(userData, resourcesPath = null) {
  const legacy = legacyGaDir(userData);
  const inst = installGaDir(resourcesPath);
  if (!inst) return legacy;
  if (fs.existsSync(inst)) {
    if (!dirWritable(inst)) return legacy;
    if (fs.existsSync(legacy) && needsFill(inst) && !fillGaCopy(legacy, inst)) return legacy;
    return inst;
  }
  if (!dirWritable(path.dirname(inst))) return legacy;
  if (fs.existsSync(legacy) && !moveGaCopy(legacy, inst)) return legacy;
  return inst;
}

function copyGaTree(src, dest, rel = '') {
  for (const ent of fs.readdirSync(path.join(src, rel), { withFileTypes: true })) {
    const r = rel ? path.join(rel, ent.name) : ent.name;
    if (ent.isDirectory()) {
      fs.mkdirSync(path.join(dest, r), { recursive: true });
      copyGaTree(src, dest, r);
      continue;
    }
    if (!ent.isFile() || r === GA_REF_FILE) continue;
    const top = r.split(path.sep)[0];
    const out = path.join(dest, r);
    if (r === 'mykey.py' || top === 'temp') continue;
    if (top === 'memory' && fs.existsSync(out)) continue;
    fs.copyFileSync(path.join(src, r), out);
  }
}

// Ensures a GA copy exists at `dest`, seeding it from the bundled `genericagent` only when
// `dest` has not been initialized yet (or an earlier initial copy was interrupted). Existing
// GA directories are never overwritten so user/Agent modifications are preserved.
function syncBundledGa(codeDir, dest, resourcesPath = null) {
  const marker = path.join(dest, MIGRATING);
  if (!isGaRoot(dest) || fs.existsSync(marker)) {
    const candidates = [path.join(codeDir, 'genericagent')];
    if (resourcesPath) candidates.push(path.join(resourcesPath, 'py', 'genericagent'));
    const src = candidates.find(isGaRoot);
    if (!src) return null;
    const ref = readGaRef(src);
    fs.mkdirSync(dest, { recursive: true });
    fs.writeFileSync(marker, '');
    copyGaTree(src, dest);
    fs.writeFileSync(path.join(dest, GA_REF_FILE), `${ref || 'unknown'}\n`, 'utf8');
    fs.rmSync(marker, { force: true });
  }
  const mykey = path.join(dest, 'mykey.py');
  if (!fs.existsSync(mykey)) fs.writeFileSync(mykey, EMPTY_MYKEY, 'utf8');
  return dest;
}

// ga-harness's own data (settings, plugins, uploads, chat history; GAH_HOME for the backend).
// Kept in a `data` folder next to the program when that folder is writable: the install or
// unpack dir on Windows, the unpacked dir or the AppImage's folder on Linux. macOS (.app
// replaced on update), running from source, or a read-only program dir: ~/.ga-harness.
// An explicit GAH_HOME (environment or desktop.json env) always wins.
const DATA_MIGRATING = '.gah-migrating';

function homeDataDir() { return path.join(os.homedir(), '.ga-harness'); }

function programDataDir(resourcesPath) {
  if (!resourcesPath || process.platform === 'darwin') return null;
  if (process.platform === 'linux' && process.env.APPIMAGE) {
    return path.join(path.dirname(process.env.APPIMAGE), 'data');
  }
  return path.join(path.dirname(resourcesPath), 'data');
}

// Logs always go to <program location>/data/logs, on every platform/version: next to the
// exe (Windows/Linux), the AppImage, or the .app bundle (macOS). Falls back to
// <userData>/logs only when that folder cannot be written (e.g. read-only install dir).
function programLogDir(resourcesPath, userData) {
  let dir = null;
  if (resourcesPath && process.platform === 'darwin') {
    dir = path.join(path.resolve(resourcesPath, '..', '..', '..'), 'data', 'logs');
  } else if (programDataDir(resourcesPath)) {
    dir = path.join(programDataDir(resourcesPath), 'logs');
  }
  if (dir) {
    try { fs.mkdirSync(dir, { recursive: true }); } catch { /* checked below */ }
    if (fs.existsSync(dir) && dirWritable(dir)) return dir;
  }
  return path.join(userData, 'logs');
}

// First start with a program data folder: copy ~/.ga-harness into it (the original stays as
// it is, so the CLI / older versions keep working). A marker makes an interrupted copy
// restart; until the copy has completed the old location keeps being used.
function fillDataDir(from, to) {
  const marker = path.join(to, DATA_MIGRATING);
  try {
    fs.writeFileSync(marker, '');
    fs.cpSync(from, to, { recursive: true, force: true });
    fs.unlinkSync(marker);
    return true;
  } catch {
    return false;
  }
}

function harnessDataDir(resourcesPath, settingsEnv = {}) {
  const explicit = settingsEnv.GAH_HOME || process.env.GAH_HOME;
  if (explicit) return { path: path.resolve(expandHome(explicit)), source: 'env' };
  const home = homeDataDir();
  const dir = programDataDir(resourcesPath);
  if (!dir) return { path: home, source: 'home' };
  try { fs.mkdirSync(dir, { recursive: true }); } catch { /* checked below */ }
  if (!fs.existsSync(dir) || !dirWritable(dir)) return { path: home, source: 'home', fallback: dir };
  if (fs.existsSync(home) && needsFill(dir) && !fillDataDir(home, dir)) {
    return { path: home, source: 'home', fallback: dir };
  }
  return { path: dir, source: 'program' };
}

function harnessConfigPath(dataDir = null) {
  return path.join(dataDir || process.env.GAH_HOME || homeDataDir(), 'config.toml');
}

// Only the top-level `ga_root = "..."` / `'...'` line is needed; not a general TOML parser.
function readHarnessGaRoot(dataDir = null) {
  let text;
  try { text = fs.readFileSync(harnessConfigPath(dataDir), 'utf8'); } catch { return null; }
  for (const line of text.split(/\r?\n/)) {
    if (/^\s*\[/.test(line)) break;                     // keys after a table header are not top-level
    let m = line.match(/^\s*ga_root\s*=\s*"((?:[^"\\]|\\.)*)"/);
    if (m) return m[1].replace(/\\(["\\])/g, '$1');
    m = line.match(/^\s*ga_root\s*=\s*'([^']*)'/);
    if (m) return m[1];
  }
  return null;
}

function expandHome(p) {
  return p && /^~(?=$|[\\/])/.test(p) ? path.join(os.homedir(), p.slice(1)) : p;
}

// Returns {value, source} in launcher order (--ga-root arg > desktop.json > $GA_ROOT >
// config.toml); value is null when nothing is configured.
function configuredGaRoot(settings, dataDir = null) {
  const i = settings.args.indexOf('--ga-root');
  if (i >= 0 && settings.args[i + 1]) return { value: path.resolve(settings.args[i + 1]), source: `${settings.file} (args)` };
  const eq = settings.args.find((a) => a.startsWith('--ga-root='));
  if (eq) return { value: path.resolve(eq.slice('--ga-root='.length)), source: `${settings.file} (args)` };
  // "bundled" pins the shipped copy even when $GA_ROOT / config.toml point elsewhere.
  if (settings.gaRoot === BUNDLED) return { value: null, source: null };
  if (settings.gaRoot) return { value: path.resolve(expandHome(settings.gaRoot)), source: settings.file };
  const env = { ...process.env, ...settings.env }.GA_ROOT;
  if (env) return { value: path.resolve(env), source: 'GA_ROOT' };
  const toml = readHarnessGaRoot(dataDir);
  if (toml) return { value: path.resolve(expandHome(toml)), source: harnessConfigPath(dataDir) };
  return { value: null, source: null };
}

// Read-modify-write desktop.json, keeping every other key. Returns the written object.
function editSettingsFile(file, mutate) {
  const data = readSettingsFile(file);
  mutate(data);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const tmp = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, `${JSON.stringify(data, null, 2)}\n`, 'utf8');
  fs.renameSync(tmp, file);
  return data;
}

// Persist the chosen folder in desktop.json ("bundled" = the shipped copy, null = automatic).
function saveGaRoot(settings, dir) {
  editSettingsFile(settings.file, (data) => { if (dir) data.ga_root = dir; else delete data.ga_root; });
  settings.gaRoot = dir || null;
}

// Same rules as ui-web's set_token: at least 16 characters, no spaces, ';', ',' or quotes.
function validToken(t) { return typeof t === 'string' && t.length >= 16 && !/[\s;,"]/.test(t); }

function readToken(file) {
  try {
    const t = fs.readFileSync(file, 'utf8').trim();
    return validToken(t) ? t : null;
  } catch {
    return null;
  }
}

// The persisted token, or a new random one saved for next time (kept in memory if unwritable).
function loadToken(file) {
  const saved = readToken(file);
  if (saved) return saved;
  const token = crypto.randomBytes(32).toString('hex');
  try {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    const tmp = `${file}.${process.pid}.tmp`;
    fs.writeFileSync(tmp, token, { encoding: 'utf8', mode: 0o600 });
    fs.renameSync(tmp, file);
  } catch { /* this session still works; the next start makes a new one */ }
  return token;
}

function hasGaRootArg(settings) {
  return settings.args.some((a) => a === '--ga-root' || a.startsWith('--ga-root='));
}

class Backend {
  // resourcesPath: process.resourcesPath when packaged, otherwise null (run from source).
  // builtinVersion: the shell (installer) version, which equals the code it shipped with.
  constructor(userData, resourcesPath = null, builtinVersion = null) {
    this.userData = userData;
    this.resourcesPath = resourcesPath;
    const rt = runtime(resourcesPath, userData, builtinVersion);
    this.code = rt.code;     // {dir, version, source: 'builtin' | 'update' | 'source'}
    this.settings = loadSettings(userData, rt);
    this.url = null;
    this.tokenFile = path.join(userData, 'backend-token');
    this.startToken = loadToken(this.tokenFile);
    this.readyFile = path.join(userData, 'run', `backend-${process.pid}.json`);
    this.progressFile = path.join(userData, 'run', `backend-${process.pid}.progress.json`);
    this.progress = null;    // last startup stage {stage, detail, ...} seen by waitReady
    this.logDir = programLogDir(resourcesPath, userData);
    this.logFile = path.join(this.logDir, 'backend.log');
    this.child = null;
    this.exited = null;      // Promise resolved with the exit code
    this.tail = [];          // last output lines for error dialogs
  }

  // The configured checkout wins; otherwise the bundled copy (synced on first use).
  gaRoot() {
    const configured = configuredGaRoot(this.settings, this.dataDir().path);
    if (configured.value) return configured;
    if (this.bundledGa === undefined) {
      try {
        this.bundledGa = syncBundledGa(this.code.dir, this.bundledDir(), this.resourcesPath);
      } catch (err) {
        this.bundledGa = null;
        this.bundledGaError = err.message;
      }
    }
    return this.bundledGa ? { value: this.bundledGa, source: 'bundled' } : configured;
  }

  setGaRoot(dir) { saveGaRoot(this.settings, dir); }

  // Re-read so a token reset inside the running backend (written to tokenFile) is picked up.
  get token() { return readToken(this.tokenFile) || this.startToken; }

  // Resolved (and, once, filled from ~/.ga-harness) on first use; see harnessDataDir.
  dataDir() {
    if (!this.dataInfo) this.dataInfo = harnessDataDir(this.resourcesPath, this.settings.env);
    return this.dataInfo;
  }

  // Resolved (and, once, migrated) on first use; see bundledGaDir.
  bundledDir() {
    if (!this.bundledDirPath) this.bundledDirPath = bundledGaDir(this.userData, this.resourcesPath);
    return this.bundledDirPath;
  }

  // For Settings > GenericAgent: what runs now, what the next start would use, and whether
  // the choice can be changed from the UI at all (an explicit --ga-root arg always wins).
  gaRootInfo() {
    const next = this.gaRoot();
    const bundledDir = this.bundledDir();
    const fallbackSrc = this.resourcesPath ? path.join(this.resourcesPath, 'py', 'genericagent') : null;
    return {
      running: this.runningGaRoot || null,
      next: { path: next.value, source: next.source },
      choice: this.settings.gaRoot === BUNDLED ? 'bundled' : this.settings.gaRoot ? 'custom' : 'auto',
      bundledDir,
      bundledAvailable: isGaRoot(bundledDir) || isGaRoot(path.join(this.code.dir, 'genericagent')) || Boolean(fallbackSrc && isGaRoot(fallbackSrc)),
      locked: hasGaRootArg(this.settings),
      settingsFile: this.settings.file,
      dataDir: this.dataDir(),
    };
  }

  // The updated code failed to start: never pick it again. Returns true when another
  // start attempt makes sense (an older update or the built-in code is left to try).
  rejectUpdatedCode() {
    if (this.code.source !== 'update') return false;
    const state = readAppState(this.userData);
    if (!state.bad.includes(this.code.version)) state.bad.push(this.code.version);
    if (state.current === this.code.version) state.current = state.previous;
    if (state.previous === this.code.version || state.previous === state.current) state.previous = null;
    writeAppState(this.userData, state);
    return true;
  }

  // A shell that crashed (or was killed) leaves its backend running: it keeps the session
  // database and its workers alive, and the next backend would fight it. Ready files are
  // named after the shell pid and hold the backend pid, so stop backends whose shell is gone.
  reapOrphans() {
    const dir = path.dirname(this.readyFile);
    let names = [];
    try { names = fs.readdirSync(dir); } catch { return; }
    for (const name of names) {
      const m = /^backend-(\d+)\.json$/.exec(name);
      if (!m || Number(m[1]) === process.pid) continue;
      const file = path.join(dir, name);
      if (pidAlive(Number(m[1]))) continue;          // another live shell instance owns it
      let pid = 0;
      try { pid = Number(JSON.parse(fs.readFileSync(file, 'utf8')).pid) || 0; } catch { /* torn */ }
      if (pid && pid !== process.pid && isPythonProcess(pid)) {
        if (process.platform === 'win32') {
          spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], { windowsHide: true });
        } else {
          try { process.kill(-pid, 'SIGKILL'); } catch { try { process.kill(pid, 'SIGKILL'); } catch { /* gone */ } }
        }
      }
      fs.rmSync(file, { force: true });
    }
  }

  start() {
    fs.mkdirSync(path.dirname(this.readyFile), { recursive: true });
    try { this.reapOrphans(); } catch { /* best effort */ }
    fs.mkdirSync(path.dirname(this.logFile), { recursive: true });
    fs.rmSync(this.readyFile, { force: true });
    fs.rmSync(this.progressFile, { force: true });
    this.progress = null;
    const log = fs.createWriteStream(this.logFile, { flags: 'a' });
    log.write(`\n=== ${new Date().toISOString()} ${this.settings.python} ${this.settings.args.join(' ')}\n`);
    const env = {
      ...process.env,
      ...this.settings.env,
      PYTHONUNBUFFERED: '1',
      PYTHONIOENCODING: 'utf-8',
      PYTHONNOUSERSITE: '1',
      GAH_WEB_PORT: '0',
      GAH_WEB_OPEN_BROWSER: '0',
      GAH_WEB_TOKEN: this.token,
      GAH_WEB_TOKEN_FILE: this.tokenFile,
      GAH_WEB_READY_FILE: this.readyFile,
      GAH_STARTUP_PROGRESS_FILE: this.progressFile,
      GAH_WEB_EXIT_ON_STDIN_EOF: '1',
      GAH_HOME: this.dataDir().path,
      GAH_LOG_DIR: this.logDir,
    };
    if (this.settings.pythonPath) {
      // launcher.maybe_reexec keeps REPO on PYTHONPATH when it hops to GA's interpreter.
      env.PYTHONPATH = [this.settings.pythonPath, process.env.PYTHONPATH].filter(Boolean).join(path.delimiter);
    }
    const args = ['-m', 'ga_harness.cli', 'run', '--ui', 'web', ...this.settings.args];
    // desktop.json ga_root wins over $GA_ROOT / config.toml; an explicit --ga-root arg wins over both.
    const ga = this.gaRoot();
    if (!hasGaRootArg(this.settings) && ga.value) args.push('--ga-root', ga.value);
    this.runningGaRoot = { path: ga.value, source: ga.source };
    this.child = spawn(this.settings.python, args, {
      cwd: this.settings.cwd,
      env,
      stdio: ['pipe', 'pipe', 'pipe'],
      windowsHide: true,
      detached: process.platform !== 'win32',   // own process group -> kill(-pid) reaches workers
    });
    const keep = (chunk) => {
      log.write(chunk);
      this.tail.push(...chunk.toString('utf8').split(/\r?\n/).filter(Boolean));
      this.tail = this.tail.slice(-40);
    };
    this.child.stdout.on('data', keep);
    this.child.stderr.on('data', keep);
    this.exited = new Promise((resolve) => {
      this.child.on('error', (err) => { keep(Buffer.from(`spawn failed: ${err.message}\n`)); resolve(-1); });
      this.child.on('exit', (code, signal) => {
        log.end(`=== backend exited code=${code} signal=${signal}\n`);
        resolve(code ?? -1);
      });
    });
  }

  // Resolves with the base URL once the ready file appears; rejects if the backend dies first.
  // A cold start (first-run .pyc compilation, antivirus scanning every new file, many plugins)
  // can take minutes, so there is no fixed deadline: the backend reports each startup stage to
  // the progress file and only `idleMs` without any change fails. `maxMs` is a hard cap so a
  // backend that keeps reporting but never listens still gives up. onProgress(info) feeds the UI.
  async waitReady({ idleMs = 120000, maxMs = 600000, onProgress } = {}) {
    const started = Date.now();
    let lastChange = started;
    let lastRaw = null;
    let dead = false;
    this.exited.then(() => { dead = true; });
    for (;;) {
      if (dead) throw new Error('backend exited before it was ready');
      try {
        const info = JSON.parse(fs.readFileSync(this.readyFile, 'utf8'));
        if (info.url) { this.url = info.url; return info.url; }
      } catch { /* not written yet */ }
      let raw = null;
      try { raw = fs.readFileSync(this.progressFile, 'utf8'); } catch { /* not written yet */ }
      if (raw && raw !== lastRaw) {
        lastRaw = raw;
        lastChange = Date.now();
        try {
          this.progress = JSON.parse(raw);
          if (onProgress) onProgress(this.progress);
        } catch { /* ignore a malformed record; the change itself still counts */ }
      }
      const now = Date.now();
      const p = this.progress;
      const stage = p ? ` (last stage: ${p.stage}${p.detail ? ` ${p.detail}` : ''})` : '';
      if (now - lastChange > idleMs) {
        throw new Error(`backend made no startup progress for ${Math.round(idleMs / 1000)}s${stage}`);
      }
      if (now - started > maxMs) {
        throw new Error(`backend not ready after ${Math.round(maxMs / 1000)}s${stage}`);
      }
      await new Promise((r) => setTimeout(r, 150));
    }
  }

  // A handoff is only safe after the backend has finished its normal shutdown.
  async stopForMigration(graceMs = 15000) {
    const child = this.child;
    if (!child?.pid || child.exitCode !== null || child.signalCode !== null) return false;
    let timer;
    try {
      child.stdin.end();
      const code = await Promise.race([
        this.exited,
        new Promise((resolve) => { timer = setTimeout(() => resolve(null), graceMs); }),
      ]);
      return code === 0;
    } finally {
      clearTimeout(timer);
    }
  }

  // Graceful first (stdin EOF -> backend aborts the run and stops), then kill the whole tree.
  async stop(graceMs = 5000) {
    const child = this.child;
    if (!child || child.exitCode !== null || child.signalCode !== null) return;
    try { child.stdin.end(); } catch { /* already closed */ }
    const done = await Promise.race([
      this.exited.then(() => true),
      new Promise((r) => setTimeout(() => r(false), graceMs)),
    ]);
    if (!done) this.killTree();
    await Promise.race([this.exited, new Promise((r) => setTimeout(r, 2000))]);
    fs.rmSync(this.readyFile, { force: true });
    fs.rmSync(this.progressFile, { force: true });
  }

  killTree() {
    const pids = new Set();
    if (this.child && this.child.pid) pids.add(this.child.pid);
    try {
      const readyPid = Number(JSON.parse(fs.readFileSync(this.readyFile, 'utf8')).pid) || 0;
      if (readyPid && readyPid !== process.pid && isPythonProcess(readyPid)) pids.add(readyPid);
    } catch { /* missing or torn */ }
    for (const pid of pids) {
      if (process.platform === 'win32') {
        spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], { windowsHide: true });
      } else {
        try { process.kill(-pid, 'SIGKILL'); } catch { try { process.kill(pid, 'SIGKILL'); } catch { /* group gone */ } }
      }
    }
  }
}

function pidAlive(pid) {
  try { process.kill(pid, 0); return true; } catch (err) { return err.code === 'EPERM'; }
}

// Guards against pid reuse: only ever kill something that is still a Python interpreter.
function isPythonProcess(pid) {
  try {
    if (process.platform === 'win32') {
      const r = spawnSync('tasklist', ['/FI', `PID eq ${pid}`, '/FO', 'CSV', '/NH'], { windowsHide: true, encoding: 'utf8' });
      return /^"python[w]?(\d+(\.\d+)*)?\.exe"/im.test(r.stdout || '');
    }
    const r = spawnSync('ps', ['-p', String(pid), '-o', 'comm='], { encoding: 'utf8' });
    return /python/i.test(r.stdout || '');
  } catch { return false; }
}

module.exports = {
  Backend, isGaRoot, editSettingsFile, readSettingsFile, syncBundledGa, bundledGaDir, harnessDataDir,
  compareVersions, parseVersion, readCodeVersion, appDir, readAppState, writeAppState,
};
