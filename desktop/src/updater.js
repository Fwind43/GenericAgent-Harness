// One-click updates for the desktop shell.
//
// Every "v*" release carries:
//   update.json                      {"version", "min_shell", "shell": {"required", "recommended"},
//                                     "app": {"file", "sha256", "size"}} (shell.* keyed by platform)
//   ga-harness-app-<version>.zip     the ga_harness package (plugins, ui-web dist, ...) plus
//                                    genericagent/, the GA source pinned in desktop/GA_REF
//   installers + latest.yml / latest-linux.yml + *.blockmap (electron-updater, generic feed)
//
// Most releases only change code: when this shell is new enough (shell.required for this
// platform, or legacy min_shell, <= shell version)
// we download the small app bundle into <userData>/app/<version> and restart; backend.js
// prefers it over the code the installer shipped (and falls back if it fails to start).
// Otherwise the shell itself needs updating: Windows/Linux(AppImage) use electron-updater,
// macOS (unsigned) and the Linux tar.gz download their archive and swap the program files
// after the app exits.
//
// Downloads go to GitHub "releases/latest/download/<file>", optionally through a mirror set in
// desktop.json: {"update": {"mirror": "https://ghfast.top/", "auto_check": true}}. A mirror is a
// prefix ("https://ghfast.top/" + github URL) or a template containing "{url}".
'use strict';

const { app, dialog, net } = require('electron');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');
const {
  appDir, compareVersions, editSettingsFile, parseVersion, readAppState, readCodeVersion,
  readSettingsFile, writeAppState,
} = require('./backend');
const { t } = require('./i18n');
const { openExternalQuiet } = require('./external');

const REPO = 'Fwind43/GenericAgent-Harness';
const LATEST = `https://github.com/${REPO}/releases/latest/download`;
const RELEASES_PAGE = `https://github.com/${REPO}/releases/latest`;
const MIRROR_PRESETS = [
  { label: 'GitHub', value: '' },
  { label: 'ghfast.top', value: 'https://ghfast.top/' },
  { label: 'gh-proxy.com', value: 'https://gh-proxy.com/' },
];
const AUTO_CHECK_DELAY = 15 * 1000;
const AUTO_CHECK_EVERY = 6 * 60 * 60 * 1000;
// A download fails instead of hanging forever when the server never answers or the stream
// stops delivering data (dropped connection, dead mirror). There is no cap on the total time,
// so slow but steady links still finish.
const CONNECT_TIMEOUT = 30 * 1000;
const STALL_TIMEOUT = 60 * 1000;

function mirrored(mirror, url) {
  const m = String(mirror || '').trim();
  if (!m) return url;
  if (m.includes('{url}')) return m.replace('{url}', url);
  return `${m.replace(/\/+$/, '')}/${url}`;
}

function sha256(buf) { return crypto.createHash('sha256').update(buf).digest('hex'); }

async function fetchOk(url, timeoutMs) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await net.fetch(url, { signal: ctrl.signal, cache: 'no-store' });
    if (!res.ok) throw new Error(`HTTP ${res.status} for ${url}`);
    return res;
  } catch (err) {
    if (err.name === 'AbortError') throw new Error(`timed out: ${url}`);
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

// Thrown when the user cancels; the update stays available so it can simply be started again.
class Cancelled extends Error {
  constructor() { super('cancelled'); this.cancelled = true; }
}

// Resolves/rejects with `promise`, or rejects with Cancelled as soon as `signal` aborts.
function unlessAborted(promise, signal) {
  if (!signal) return promise;
  if (signal.aborted) return Promise.reject(new Cancelled());
  return new Promise((resolve, reject) => {
    const onAbort = () => reject(new Cancelled());
    signal.addEventListener('abort', onAbort, { once: true });
    promise.then(resolve, reject).finally(() => signal.removeEventListener('abort', onAbort));
  });
}

function run(cmd, args) {
  return new Promise((resolve, reject) => {
    const child = spawn(cmd, args, { windowsHide: true, stdio: ['ignore', 'ignore', 'pipe'] });
    let err = '';
    child.stderr.on('data', (d) => { err += d; });
    child.on('error', reject);
    child.on('exit', (code) => (code === 0 ? resolve() : reject(new Error(`${path.basename(cmd)} exited ${code}: ${err.slice(-400)}`))));
  });
}


const LOG_MAX = 200;
const EMIT_EVERY = 120;   // ms between progress pushes to the renderer

// phase: idle | checking | latest | available | downloading | verifying | installing | ready | error | source
// kind:  code (app bundle) | shell (new desktop app: electron-updater, or archive swap on macOS /
//        Linux tar.gz) | manual (open the release page)
class Updater {
  // opts: { getBackend: () => Backend, getWindow: () => BrowserWindow|null,
  //         relaunch: () => void (restart the whole app), prepareQuit: async () => void,
  //         onState?: (snapshot) => void (pushes progress to the settings page),
  //         openSettings?: ({custom}) => void (shows Settings > Updates; custom opens the mirror editor) }
  constructor(opts) {
    this.opts = opts;
    this.busy = false;
    this.timer = null;
    this.shellUpdater = undefined;   // lazily loaded electron-updater autoUpdater (or null)
    this.dismissed = null;           // version the user postponed during this session
    this.pending = null;             // { info, kind } found by the last check
    this.ready = null;               // { version, kind, restart } once installed / downloaded
    this.op = null;                  // AbortController of the running install, for cancel()
    this.st = { phase: 'idle', kind: null, shellHint: null, shellUpdate: null, version: null, received: 0, total: 0, error: null, checkedAt: null };
    this.log = [];
    this.lastEmit = 0;
  }

  get backend() { return this.opts.getBackend(); }
  get settingsFile() { return this.backend.settings.file; }

  config() {
    const u = readSettingsFile(this.settingsFile).update;
    const data = u && typeof u === 'object' ? u : {};
    return {
      mirror: typeof data.mirror === 'string' ? data.mirror : '',
      autoCheck: data.auto_check !== false,
    };
  }

  setConfig(patch) {
    editSettingsFile(this.settingsFile, (data) => {
      const u = data.update && typeof data.update === 'object' ? data.update : {};
      if (typeof patch.mirror === 'string') u.mirror = patch.mirror.trim();
      if (typeof patch.autoCheck === 'boolean') u.auto_check = patch.autoCheck;
      data.update = u;
    });
    this.schedule();
    const cfg = this.config();
    this.note(`Settings saved: mirror ${cfg.mirror || 'GitHub (direct)'}, auto check ${cfg.autoCheck ? 'on' : 'off'}`);
    this.emit(true);
    return cfg;
  }

  url(file) { return mirrored(this.config().mirror, `${LATEST}/${file}`); }

  // Public status for menus.
  status() {
    const code = this.backend.code;
    return {
      shellVersion: app.getVersion(),
      codeVersion: code.version,
      codeSource: code.source,
      packaged: app.isPackaged,
      migrationEnabled: !!this.opts.migrationEnabled,
      migrationPaused: !!this.opts.isMigrationPaused?.(),
      releasesPage: RELEASES_PAGE,
      settingsFile: this.settingsFile,
      ...this.config(),
      presets: MIRROR_PRESETS,
    };
  }

  // Full state for the settings page: versions, config, current phase/progress and the log.
  snapshot() {
    return { ...this.status(), ...this.st, busy: this.busy, cancellable: this.cancellable(), log: this.log.slice() };
  }

  note(msg, level = 'info') {
    this.log.push({ t: Date.now(), level, msg: String(msg) });
    if (this.log.length > LOG_MAX) this.log.splice(0, this.log.length - LOG_MAX);
  }

  set(patch, msg, level) {
    Object.assign(this.st, patch);
    if (msg) this.note(msg, level);
    this.emit(true);
  }

  emit(force = false) {
    const now = Date.now();
    if (!force && now - this.lastEmit < EMIT_EVERY) return;
    this.lastEmit = now;
    try { this.opts.onState?.(this.snapshot()); } catch { /* window gone */ }
  }

  schedule() {
    clearInterval(this.timer);
    this.timer = null;
    if (!app.isPackaged || !this.config().autoCheck) return;
    setTimeout(() => this.check({ silent: true }).catch(() => {}), AUTO_CHECK_DELAY).unref?.();
    this.timer = setInterval(() => this.check({ silent: true }).catch(() => {}), AUTO_CHECK_EVERY);
    this.timer.unref?.();
  }

  async fetchInfo() {
    const res = await fetchOk(this.url('update.json'), 20000);
    const info = await res.json();
    if (!parseVersion(info.version) || !info.app || !info.app.file || !/^[0-9a-f]{64}$/i.test(info.app.sha256 || '')) {
      throw new Error('update.json is malformed');
    }
    if (!/^[\w.-]+$/.test(info.app.file)) throw new Error('update.json names an unsafe file');
    return info;
  }

  async message(opts) {
    const win = this.opts.getWindow();
    return win ? dialog.showMessageBox(win, opts) : dialog.showMessageBox(opts);
  }

  // silent: background check, only speaks up when something new is available.
  // ui: called from the settings page, which shows state itself, so no dialogs at all.
  async check({ silent = false, ui = false } = {}) {
    if (this.opts.isPreparingMigration?.() || this.busy || this.ready) return this.snapshot();
    this.busy = true;
    try {
      await this.checkInner(silent, ui);
    } catch (err) {
      if (err.cancelled) { this.afterCancel(); return this.snapshot(); }
      this.set({ phase: 'error', error: err.message }, `Update failed: ${err.message}`, 'error');
      if (!silent && !ui) {
        await this.message({
          type: 'error', title: 'GenericAgent-Harness', message: t('更新失败', 'Update failed'),
          detail: t(`${err.message}\n\n镜像：${this.config().mirror || '（无，直连 GitHub）'}\n可在 设置 > 更新 中修改。`,
            `${err.message}\n\nMirror: ${this.config().mirror || '(none, direct GitHub)'}\nChange it in Settings > Updates.`),
        });
      }
    } finally {
      this.busy = false;
      this.emit(true);
    }
    return this.snapshot();
  }

  async checkInner(silent, ui) {
    const dialogs = !silent && !ui;
    if (!app.isPackaged) {
      this.set({ phase: 'source' }, 'Running from source: updates apply to packaged builds only.');
      if (dialogs) await this.message({ type: 'info', title: 'GenericAgent-Harness', message: t('正在从源码运行', 'Running from source'), detail: t('更新只适用于安装包版本；源码请使用 git pull。', 'Updates apply to packaged builds only; use git pull here.') });
      return;
    }
    if (this.ready) {   // already installed, only a restart is missing
      this.set({ phase: 'ready', version: this.ready.version, kind: this.ready.kind });
      if (dialogs) await this.offerRestart();
      return;
    }
    this.pending = null;
    this.set({ phase: 'checking', error: null, shellHint: null, shellUpdate: null }, `Checking for updates (${silent ? 'background' : 'manual'}) via ${this.config().mirror || 'GitHub'}`);
    const info = await this.fetchInfo();
    // Transition builds: a release that ships a Tauri build replaces this app silently; the
    // caller downloads it, waits until no task runs, then hands over (no dialogs, no clicks).
    if (this.opts.autoMigrate && !this.opts.isMigrationPaused?.() && this.tauriEntry(info)) {
      this.st.checkedAt = Date.now();
      this.set({ phase: 'idle', version: info.version, kind: null }, `Version ${info.version} ships the Tauri app; switching automatically`);
      setTimeout(() => { this.opts.autoMigrate(info); }, 0);
      return;
    }
    const current = this.backend.code.version;
    const { required, recommended } = shellNeeds(info);
    const shellOk = compareVersions(required, app.getVersion()) <= 0;
    const codeAvailable = compareVersions(info.version, current) > 0;
    // Check the shell independently, even after the code package has already been updated.
    const shellUpdate = compareVersions(recommended, app.getVersion()) > 0
      ? { version: info.version, kind: this.shellInstallKind(), required: !shellOk } : null;
    const shellHint = shellOk && shellUpdate ? recommended : null;
    this.st.checkedAt = Date.now();
    if (!codeAvailable && !shellUpdate) {
      this.set({ phase: 'latest', version: info.version, kind: null, shellHint: null, shellUpdate: null }, `Up to date: latest release is ${info.version}, running code ${current}, shell ${app.getVersion()}`);
      if (dialogs) await this.message({ type: 'info', title: 'GenericAgent-Harness', message: t('已是最新版本', 'You are up to date'), detail: t(`代码 ${current}，桌面壳 ${app.getVersion()}`, `Code ${current}, desktop shell ${app.getVersion()}`) });
      return;
    }
    const kind = codeAvailable && shellOk ? 'code' : shellUpdate.kind;
    this.pending = { info, kind, required, shellHint, shellUpdate };
    const what = kind === 'code' ? `code update, ${mb(info.app.size)}` : `${shellOk ? 'recommended' : 'required'} desktop shell update (${kind})`;
    this.set({ phase: 'available', version: info.version, kind, shellHint, shellUpdate, received: 0, total: kind === 'code' ? info.app.size || 0 : 0 },
      `Version ${info.version} is available (${what})`);
    if (shellHint) this.note(`Desktop shell ${recommended} is recommended; running ${app.getVersion()}. Use the separate shell update action.`);
    if (ui || (silent && this.dismissed === info.version)) return;
    await this.offer(info, kind);
  }

  // Dialog flow (tray menu / background check). The settings page calls install() directly.
  async offer(info, kind) {
    const { required, recommended } = shellNeeds(info);
    const hint = compareVersions(recommended, app.getVersion()) > 0
      ? t(`\n\n可选：桌面应用 ${recommended} 带有外壳修复，可稍后到发布页下载安装包；不装也能正常使用。`,
        `\n\nOptional: desktop app ${recommended} has shell fixes; get the installer from the release page whenever convenient.`)
      : '';
    const detail = kind === 'code'
      ? t(`当前版本：${this.backend.code.version}\n\n这是代码更新（${mb(info.app.size)}），桌面应用本身保持不变。`,
        `Current: ${this.backend.code.version}\n\nThis is a code update (${mb(info.app.size)}); the desktop app itself stays as is.`) + hint
      : t(`当前应用：${app.getVersion()}；版本 ${info.version} 需要更新的桌面应用（${required} 或更高）。`,
        `Current app: ${app.getVersion()}; version ${info.version} needs a newer desktop app (${required} or later).`);
    const later = t('稍后', 'Later');
    const buttons = kind === 'manual' ? [t('打开发布页', 'Open release page'), later]
      : [kind === 'code' ? t('更新', 'Update') : t('下载', 'Download'), t('更新说明', 'Release notes'), later];
    const { response } = await this.message({
      type: 'info', title: 'GenericAgent-Harness', message: t(`版本 ${info.version} 可用`, `Version ${info.version} is available`),
      detail: t(`${detail}\n\n进度显示在 设置 > 更新 中。`, `${detail}\n\nProgress is shown in Settings > Updates.`),
      buttons, defaultId: 0, cancelId: buttons.length - 1, noLink: true,
    });
    if (kind === 'manual') {
      if (response === 0) openExternalQuiet(RELEASES_PAGE);
      else this.dismissed = info.version;
      return;
    }
    if (response === 1) openExternalQuiet(RELEASES_PAGE);
    if (response !== 0) { this.dismissed = info.version; this.note(`Postponed ${info.version}`); this.emit(true); return; }
    await this.installInner(this.pending);
    await this.offerRestart();
  }

  // Settings page: the optional shell update is a separate, explicit user action.
  shellInstallKind() {
    return process.platform === 'darwin' || this.linuxTarball() || this.loadShellUpdater() ? 'shell' : 'manual';
  }

  async installShell() {
    return this.install({ shell: true });
  }

  // Download + install what the last check found, reporting progress.
  async install({ shell = false } = {}) {
    if (this.opts.isPreparingMigration?.() || this.busy || this.ready) return this.snapshot();
    let p = this.pending;
    if (!p) throw new Error('no update available; check first');
    if (shell) {
      if (!p.shellUpdate) throw new Error('no desktop shell update available; check first');
      p = { ...p, kind: p.shellUpdate.kind };
    }
    if (p.kind === 'manual') { openExternalQuiet(RELEASES_PAGE); this.note('Opened the release page'); this.emit(true); return this.snapshot(); }
    this.busy = true;
    try {
      await this.installInner(p);
    } catch (err) {
      if (err.cancelled) this.afterCancel();
      else this.set({ phase: 'error', error: err.message }, `Install failed: ${err.message}`, 'error');
    } finally {
      this.busy = false;
      this.emit(true);
    }
    return this.snapshot();
  }

  async installInner(p) {
    this.op = new AbortController();
    this.set({ kind: p.kind, version: p.info.version, error: null, received: 0, total: p.kind === 'code' ? p.info.app.size || 0 : 0 });
    try {
      if (p.kind === 'code') await this.installCode(p.info);
      else if (process.platform === 'darwin') await this.downloadMacShell(p.info);
      else if (this.linuxTarball()) await this.downloadLinuxShell(p.info);
      else await this.downloadShell(p.info);
    } finally {
      this.op = null;
    }
    this.pending = null;
  }

  // Only the network part can be cancelled; once the file is in, verifying and extracting
  // are short and are left to finish so no half-installed version is left behind.
  cancellable() {
    return Boolean(this.op && !this.op.signal.aborted && (this.st.phase === 'checking' || this.st.phase === 'downloading'));
  }

  cancel() {
    if (!this.cancellable()) return this.snapshot();
    this.note('Cancelling the download');
    this.op.abort();
    this.emit(true);
    return this.snapshot();
  }

  // Back to "available" with the same update, so the user can start it again (or pick
  // another mirror first).
  afterCancel() {
    const p = this.pending;
    if (!p) { this.set({ phase: 'idle', error: null, received: 0, total: 0 }, 'Download cancelled'); return; }
    this.set({ phase: 'available', version: p.info.version, kind: p.kind, error: null, received: 0,
      total: p.kind === 'code' ? p.info.app.size || 0 : 0 }, 'Download cancelled');
  }

  async restart() {
    if (!this.ready) throw new Error('nothing to restart for');
    this.note(`Restarting to apply ${this.ready.version}`);
    this.emit(true);
    await this.ready.restart();
    return true;
  }

  // ---- Electron -> Tauri handoff ------------------------------------------------------------

  // Downloads and verifies this platform's Tauri installer listed under update.json "tauriMigrationV2"
  // ({ [platform]: { file, sha256, size } }). Returns the saved path, or null when the
  // release carries no installer for this platform (the caller falls back to a manual install).
  tauriEntry(info) {
    // V3 carries Windows: shells up to 0.1.5 read only V2 and cannot start the installer there,
    // so they must take the shell update first.
    const table = { ...info?.tauriMigrationV2, ...info?.tauriMigrationV3 };
    return table[`${process.platform}-${process.arch}`] || table[process.platform] || null;
  }

  async downloadTauri(known = null) {
    if (this.busy || this.ready) throw new Error('An update is already in progress');
    this.busy = true;
    this.op = new AbortController();
    try {
      const info = known || await this.fetchInfo();
      const entry = this.tauriEntry(info);
      if (!entry) return null;
      if (typeof entry.file !== 'string' || !/^[\w.-]+$/.test(entry.file) || typeof entry.sha256 !== 'string') {
        throw new Error('update.json names an invalid Tauri installer');
      }
      const buf = await this.download(this.url(entry.file), entry.size);
      this.set({ phase: 'verifying' }, `Downloaded ${mb(buf.length)}; verifying SHA-256`);
      const digest = sha256(buf);
      if (digest !== entry.sha256.toLowerCase()) throw new Error(`checksum mismatch for ${entry.file} (got ${digest})`);
      const dir = path.join(this.backend.userData, 'tauri-installer');
      fs.rmSync(dir, { recursive: true, force: true });
      fs.mkdirSync(dir, { recursive: true });
      const file = path.join(dir, entry.file);
      fs.writeFileSync(file, buf);
      if (process.platform !== 'win32') fs.chmodSync(file, 0o755);
      this.set({ phase: 'idle', received: 0, total: 0, error: null }, `Tauri installer saved to ${file}`);
      return file;
    } catch (err) {
      this.set({ phase: 'idle', received: 0, total: 0 }, `Tauri installer unavailable: ${err.message}`, 'warn');
      throw err;
    } finally {
      this.op = null;
      this.busy = false;
    }
  }

  // ---- code-only update -------------------------------------------------------------------

  // Fails after CONNECT_TIMEOUT without a response or STALL_TIMEOUT without any data, and
  // stops at once when the user cancels (this.op).
  async download(url, expectedSize) {
    this.set({ phase: 'downloading', received: 0, total: expectedSize || 0 }, `Downloading ${url}`);
    const user = this.op && this.op.signal;
    if (user && user.aborted) throw new Cancelled();
    const ctrl = new AbortController();
    let why = null;              // 'cancel' or the timeout message
    let timer = null;
    const stop = (reason) => { if (!why) { why = reason; ctrl.abort(); } };
    const arm = (ms, msg) => { clearTimeout(timer); timer = setTimeout(() => stop(msg), ms); };
    const onCancel = () => stop('cancel');
    user?.addEventListener('abort', onCancel, { once: true });
    const stalled = `download stalled: no data for ${STALL_TIMEOUT / 1000}s (${url})`;
    arm(CONNECT_TIMEOUT, `no response within ${CONNECT_TIMEOUT / 1000}s: ${url}`);
    try {
      const res = await net.fetch(url, { signal: ctrl.signal, cache: 'no-store' });
      if (!res.ok) throw new Error(`HTTP ${res.status} for ${url}`);
      const total = Number(res.headers.get('content-length')) || expectedSize || 0;
      this.st.total = total;
      arm(STALL_TIMEOUT, stalled);
      const chunks = [];
      let got = 0;
      if (res.body && res.body.getReader) {
        const reader = res.body.getReader();
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          arm(STALL_TIMEOUT, stalled);
          chunks.push(Buffer.from(value));
          got += value.length;
          this.st.received = got;
          this.emit();
        }
      } else {
        chunks.push(Buffer.from(await res.arrayBuffer()));
        got = chunks[0].length;
      }
      if (why) throw new Error(why);
      this.st.received = got;
      return Buffer.concat(chunks, got);
    } catch (err) {
      if (why === 'cancel') throw new Cancelled();
      if (why) throw new Error(why);
      throw err;
    } finally {
      clearTimeout(timer);
      user?.removeEventListener('abort', onCancel);
    }
  }

  async installCode(info) {
    const root = appDir(this.backend.userData);
    fs.mkdirSync(root, { recursive: true });
    const buf = await this.download(this.url(info.app.file), info.app.size);
    this.set({ phase: 'verifying' }, `Downloaded ${mb(buf.length)}; verifying SHA-256`);
    const digest = sha256(buf);
    if (digest !== info.app.sha256.toLowerCase()) throw new Error(`checksum mismatch for ${info.app.file} (got ${digest})`);

    this.set({ phase: 'installing' }, 'Checksum OK; extracting the app bundle');
    const zip = path.join(root, `${info.version}.zip`);
    const tmp = path.join(root, `.${info.version}.tmp`);
    const dest = path.join(root, info.version);
    fs.writeFileSync(zip, buf);
    fs.rmSync(tmp, { recursive: true, force: true });
    try {
      // The bundled CPython is always there; Node has no unzip of its own.
      await run(this.backend.settings.python, ['-m', 'zipfile', '-e', zip, tmp]);
      const got = readCodeVersion(tmp);
      if (got !== info.version) throw new Error(`bundle contains version ${got || '?'}, expected ${info.version}`);
      fs.rmSync(dest, { recursive: true, force: true });
      fs.renameSync(tmp, dest);
    } finally {
      fs.rmSync(tmp, { recursive: true, force: true });
      fs.rmSync(zip, { force: true });
    }

    const state = readAppState(this.backend.userData);
    const code = this.backend.code;
    writeAppState(this.backend.userData, {
      current: info.version,
      previous: code.source === 'update' && code.version !== info.version ? code.version : null,
      bad: state.bad.filter((v) => v !== info.version),
    });
    this.prune(root, info.version, code.source === 'update' ? code.version : null);
    this.ready = { version: info.version, kind: 'code', restart: () => this.opts.relaunch() };
    this.set({ phase: 'ready', version: info.version, kind: 'code' }, `Version ${info.version} installed; restart to use it`);
  }

  // Keep only the new version and the one running now (the rollback target).
  prune(root, ...keep) {
    for (const name of fs.readdirSync(root)) {
      if (!parseVersion(name) || keep.includes(name)) continue;
      try { fs.rmSync(path.join(root, name), { recursive: true, force: true }); } catch { /* in use */ }
    }
  }

  async runningTasks() {
    const b = this.backend;
    if (!b.url) return false;
    try {
      const res = await net.fetch(new URL('/api/state', b.url).href, { headers: { 'X-GAH-Token': b.token }, cache: 'no-store' });
      if (!res.ok) return false;
      return Boolean((await res.json()).running);
    } catch { return false; }
  }

  async offerRestart() {
    if (!this.ready) return;
    const { version } = this.ready;
    const running = await this.runningTasks();
    const { response } = await this.message({
      type: running ? 'warning' : 'info', title: 'GenericAgent-Harness', message: t(`版本 ${version} 已就绪`, `Version ${version} is ready`),
      detail: running
        ? t('仍有任务在运行，立即重启会中断它。也可以稍后在 设置 > 更新 中重启，或下次启动时自动生效。',
          'A task is still running. Restarting now stops it. You can also restart later from Settings > Updates or simply on next launch.')
        : t('重启 GenericAgent-Harness 以使用新版本。', 'Restart GenericAgent-Harness to use it.'),
      buttons: [t('立即重启', 'Restart now'), t('稍后', 'Later')], defaultId: running ? 1 : 0, cancelId: 1, noLink: true,
    });
    if (response === 0) { await this.restart(); return; }
    this.dismissed = version;
  }

  // ---- macOS app update (no electron-updater: builds are ad-hoc signed, both arches share
  // one release, and Squirrel.Mac refuses unsigned updates) -----------------------------------

  macBundle() {
    const bundle = path.resolve(process.execPath, '..', '..', '..');
    if (!bundle.endsWith('.app')) throw new Error(`not running from an .app bundle (${bundle})`);
    if (bundle.includes('/AppTranslocation/')) {
      throw new Error(t('应用在只读的隔离位置运行，请先把它拖到“应用程序”文件夹再更新',
        'the app runs from a translocated read-only location; move it to Applications first'));
    }
    try { fs.accessSync(path.dirname(bundle), fs.constants.W_OK); } catch {
      throw new Error(`no write access to ${path.dirname(bundle)}`);
    }
    return bundle;
  }

  async downloadMacShell(info) {
    const bundle = this.macBundle();
    const version = info.version;
    const file = `GenericAgent-Harness-${version}-mac-${process.arch}.zip`;
    const work = path.join(this.backend.userData, 'shell-update');
    fs.rmSync(work, { recursive: true, force: true });
    fs.mkdirSync(work, { recursive: true });
    const buf = await this.download(this.url(file), 0);
    this.set({ phase: 'installing' }, `Downloaded ${mb(buf.length)}; extracting ${file}`);
    const zip = path.join(work, file);
    const out = path.join(work, 'app');
    fs.writeFileSync(zip, buf);
    await run('/usr/bin/ditto', ['-x', '-k', zip, out]);
    fs.rmSync(zip, { force: true });
    const name = fs.readdirSync(out).find((n) => n.endsWith('.app'));
    if (!name || !fs.existsSync(path.join(out, name, 'Contents', 'Info.plist'))) throw new Error(`${file} contains no app bundle`);
    const fresh = path.join(out, name);
    await run('/usr/bin/xattr', ['-dr', 'com.apple.quarantine', fresh]).catch(() => {});
    // Swap the bundle after this process exits, then start the new one; roll back on failure.
    const script = path.join(work, 'swap.sh');
    fs.writeFileSync(script, [
      '#!/bin/sh',
      'pid="$1"; old="$2"; new="$3"; work="$4"',
      'while kill -0 "$pid" 2>/dev/null; do sleep 0.3; done',
      'rm -rf "$old.old"',
      'if mv "$old" "$old.old" && mv "$new" "$old"; then',
      '  rm -rf "$old.old" "$work"',
      'else',
      '  [ -d "$old" ] || mv "$old.old" "$old"',
      'fi',
      'open "$old"',
      '',
    ].join('\n'), { mode: 0o755 });
    this.ready = {
      version, kind: 'shell',
      restart: async () => {
        await this.opts.prepareQuit();
        spawn('/bin/sh', [script, String(process.pid), bundle, fresh, work], { detached: true, stdio: 'ignore' }).unref();
        app.exit(0);
      },
    };
    this.set({ phase: 'ready', version, kind: 'shell' }, `App ${version} downloaded; restart to install it`);
  }

  // ---- Linux tar.gz update (electron-updater only handles the AppImage) --------------------

  // The unpacked tar.gz folder when this app runs from one and can replace its own files,
  // else null (AppImage, from source, or a read-only location such as a system install).
  linuxTarball() {
    if (process.platform !== 'linux' || process.env.APPIMAGE || !app.isPackaged) return null;
    const dir = path.dirname(process.execPath);
    if (!fs.existsSync(path.join(dir, 'resources'))) return null;
    try { fs.accessSync(dir, fs.constants.W_OK); } catch { return null; }
    return dir;
  }

  async downloadLinuxShell(info) {
    const dir = this.linuxTarball();
    if (!dir) throw new Error('not running from a writable tar.gz folder');
    const exe = path.basename(process.execPath);
    const version = info.version;
    const file = `GenericAgent-Harness-${version}-linux-${process.arch}.tar.gz`;
    // Inside the program folder, so the swap is a rename on the same filesystem.
    const work = path.join(dir, '.gah-shell-update');
    fs.rmSync(work, { recursive: true, force: true });
    fs.mkdirSync(work, { recursive: true });
    const buf = await this.download(this.url(file), 0);
    this.set({ phase: 'installing' }, `Downloaded ${mb(buf.length)}; extracting ${file}`);
    const archive = path.join(work, file);
    const out = path.join(work, 'new');
    fs.mkdirSync(out);
    fs.writeFileSync(archive, buf);
    await run('tar', ['-xzf', archive, '-C', out]);
    fs.rmSync(archive, { force: true });
    // electron-builder puts the files in one top-level folder; accept a flat archive too.
    const hasApp = (d) => fs.existsSync(path.join(d, exe)) && fs.existsSync(path.join(d, 'resources'));
    let fresh = out;
    if (!hasApp(fresh)) {
      const subs = fs.readdirSync(out, { withFileTypes: true }).filter((e) => e.isDirectory());
      fresh = subs.length === 1 ? path.join(out, subs[0].name) : null;
      if (!fresh || !hasApp(fresh)) throw new Error(`${file} contains no ${exe}`);
    }
    // After this process exits, replace each top-level entry the archive ships (data/ and
    // anything else the user added stay as they are), roll back on failure, start the app.
    // A setuid-root chrome-sandbox (set up by hand with sudo) is kept: the new one could not
    // get that bit back without root.
    const script = path.join(work, 'swap.sh');
    fs.writeFileSync(script, [
      '#!/bin/sh',
      'pid="$1"; dir="$2"; new="$3"; work="$4"; exe="$5"',
      'exec >>"$dir/.gah-shell-update.log" 2>&1',
      'echo "$(date) update from $new"',
      'while kill -0 "$pid" 2>/dev/null; do sleep 0.3; done',
      'old="$work/old"; rm -rf "$old"; mkdir -p "$old" || exit 1',
      'moved=""; ok=1',
      'for src in "$new"/* "$new"/.[!.]*; do',
      '  [ -e "$src" ] || [ -L "$src" ] || continue',
      '  name=$(basename "$src")',
      '  case "$name" in data|.gah-shell-update|.gah-shell-update.log) continue;; esac',
      '  if [ "$name" = chrome-sandbox ] && [ -u "$dir/chrome-sandbox" ]; then echo "keeping setuid chrome-sandbox"; continue; fi',
      '  if [ -e "$dir/$name" ] || [ -L "$dir/$name" ]; then mv "$dir/$name" "$old/$name" || { ok=0; break; }; fi',
      '  moved="$moved $name"',
      '  mv "$src" "$dir/$name" || { ok=0; break; }',
      'done',
      'if [ "$ok" = 1 ]; then',
      '  echo "replaced:$moved"',
      'else',
      '  echo "update failed, restoring the previous files"',
      '  for name in $moved; do',
      '    rm -rf "$dir/$name"',
      '    if [ -e "$old/$name" ] || [ -L "$old/$name" ]; then mv "$old/$name" "$dir/$name"; fi',
      '  done',
      'fi',
      'cd "$dir" && rm -rf "$work"',
      'nohup "$dir/$exe" >/dev/null 2>&1 &',
      '',
    ].join('\n'), { mode: 0o755 });
    this.ready = {
      version, kind: 'shell',
      restart: async () => {
        await this.opts.prepareQuit();
        spawn('/bin/sh', [script, String(process.pid), dir, fresh, work, exe], { detached: true, stdio: 'ignore' }).unref();
        app.exit(0);
      },
    };
    this.set({ phase: 'ready', version, kind: 'shell' }, `App ${version} downloaded; restart to install it`);
  }

  // ---- shell (installer) update -----------------------------------------------------------

  loadShellUpdater() {
    if (this.shellUpdater !== undefined) return this.shellUpdater;
    this.shellUpdater = null;
    const supported = process.platform === 'win32' || (process.platform === 'linux' && process.env.APPIMAGE);
    if (!supported) return null;
    try {
      const { autoUpdater } = require('electron-updater');
      autoUpdater.autoDownload = false;
      autoUpdater.autoInstallOnAppQuit = false;
      autoUpdater.allowPrerelease = Boolean(parseVersion(app.getVersion())?.pre);
      this.shellUpdater = autoUpdater;
    } catch (err) {
      console.error('electron-updater unavailable:', err);
    }
    return this.shellUpdater;
  }

  async downloadShell(info) {
    const updater = this.loadShellUpdater();
    if (!updater) throw new Error('installer updates are not supported on this platform');
    // Generic feed = the same latest/download URL, so the mirror applies to the installer too.
    updater.setFeedURL({ provider: 'generic', url: this.url('').replace(/\/$/, '') });
    const user = this.op && this.op.signal;
    this.set({ phase: 'checking' }, 'Looking up the installer for this platform');
    const result = await unlessAborted(updater.checkForUpdates(), user);
    if (!result || !result.updateInfo || compareVersions(result.updateInfo.version, app.getVersion()) <= 0) {
      throw new Error('the release has no installer update for this platform');
    }
    const version = result.updateInfo.version;
    this.set({ phase: 'downloading', received: 0, total: 0 }, `Downloading installer ${version}`);
    // electron-updater has no stall timeout of its own: cancel its token when progress stops
    // for STALL_TIMEOUT, or when the user cancels.
    const { CancellationToken } = require('electron-updater');
    const token = CancellationToken ? new CancellationToken() : null;
    let why = null;
    let timer = null;
    const stop = (reason) => { if (!why) { why = reason; try { token?.cancel(); } catch { /* already done */ } } };
    const arm = () => {
      clearTimeout(timer);
      timer = setTimeout(() => stop(`installer download stalled: no data for ${STALL_TIMEOUT / 1000}s`), STALL_TIMEOUT);
    };
    const onCancel = () => stop('cancel');
    const onProgress = (p) => { arm(); this.st.received = p.transferred || 0; this.st.total = p.total || 0; this.emit(); };
    updater.on('download-progress', onProgress);
    user?.addEventListener('abort', onCancel, { once: true });
    arm();
    try {
      // The race also unblocks the UI if the token is unavailable or ignored.
      await new Promise((resolve, reject) => {
        const giveUp = () => reject(why === 'cancel' ? new Cancelled() : new Error(why));
        const poll = setInterval(() => { if (why) { clearInterval(poll); giveUp(); } }, 250);
        updater.downloadUpdate(token || undefined).then(
          (v) => { clearInterval(poll); if (why) giveUp(); else resolve(v); },
          (err) => { clearInterval(poll); if (why) giveUp(); else reject(err); });
      });
    } finally {
      clearTimeout(timer);
      user?.removeEventListener('abort', onCancel);
      updater.removeListener('download-progress', onProgress);
    }
    this.ready = {
      version, kind: 'shell',
      restart: async () => { await this.opts.prepareQuit(); updater.quitAndInstall(false, true); },
    };
    this.set({ phase: 'ready', version, kind: 'shell' }, `Installer ${version} downloaded; restart to install it`);
  }

  // ---- mirror menu -----------------------------------------------------------------------

  async chooseMirror() {
    const current = this.config().mirror;
    const presets = MIRROR_PRESETS.map((p) => `${p.value === current ? '\u2713 ' : ''}${p.label}`);
    const custom = MIRROR_PRESETS.some((p) => p.value === current) ? t('自定义…', 'Custom...') : `\u2713 ${t('自定义', 'Custom')}: ${current}`;
    const { response } = await this.message({
      type: 'question', title: 'GenericAgent-Harness', message: t('更新下载镜像', 'Download mirror for updates'),
      detail: t(`更新文件来自 GitHub Releases。镜像是一个 URL 前缀（或含 {url} 的模板）。\n\n可在 设置 > 更新 中填写自定义镜像，或在以下文件中设置 "update": {"mirror": "..."}：\n${this.settingsFile}`, `Update files come from GitHub releases. A mirror is a URL prefix (or a template with {url}).\n\nA custom mirror can be entered in Settings > Updates, or set "update": {"mirror": "..."} in:\n${this.settingsFile}`),
      buttons: [...presets, custom, t('取消', 'Cancel')], cancelId: presets.length + 1, noLink: true,
    });
    if (response < presets.length) this.setConfig({ mirror: MIRROR_PRESETS[response].value });
    else if (response === presets.length) this.opts.openSettings?.({ custom: true });
    return this.config();
  }
}

// Shell versions this platform needs for `info`. Releases before the per-platform "shell"
// field only carry the global min_shell.
function shellNeeds(info) {
  const s = info && typeof info.shell === 'object' && info.shell ? info.shell : {};
  const pick = (table) => (table && typeof table[process.platform] === 'string' ? table[process.platform] : null);
  const required = pick(s.required) || info.min_shell || '0.0.0';
  const rec = pick(s.recommended);
  return { required, recommended: rec && compareVersions(rec, required) > 0 ? rec : required };
}

function mb(bytes) { return bytes ? `${(bytes / 1048576).toFixed(1)} MB` : 'size unknown'; }

module.exports = { Updater, mirrored, MIRROR_PRESETS };
