// GenericAgent-Harness desktop shell. The window only shows the ui-web page served by the
// Python backend; plugins, sessions and settings all stay in the backend (same as the browser).
'use strict';

const { app, BrowserWindow, Menu, Notification, Tray, net, clipboard, dialog, ipcMain, nativeImage, shell } = require('electron');
const path = require('node:path');
const os = require('node:os');
const fs = require('node:fs');
const { spawn } = require('node:child_process');
const { Backend, isGaRoot } = require('./backend');
const { Updater } = require('./updater');
const { t, setLanguage, initLanguage } = require('./i18n');
const autostart = require('./autostart');
const { openExternal, openExternalQuiet } = require('./external');
const { PluginWindows } = require('./plugin-windows');
const { migrationManifest, writeMigrationManifest, publishMigrationManifest } = require('./migration');

let backend = null;
let win = null;
let origin = null;
let quitting = false;
let tray = null;
// True until boot() has shown the main window (or reported a failure): the startup window
// may be the only window then, and closing it must not quit the app (issue #2).
let booting = true;
let updater = null;
let pluginWindows = null;
let exportingMigration = false;
let preparingMigration = false;
let stoppingForMigration = false;
const migrationEnabled = app.isPackaged;

function electronInstallDir() {
  return process.platform === 'darwin'
    ? path.resolve(process.resourcesPath, '..', '..') : path.dirname(process.resourcesPath);
}
// Started by the login item: stay in the tray until the user opens the window.
const startHidden = autostart.launchedHidden();
// Windows picks the matching frame from a multi-size .ico; downscaling the 512px PNG blurs it.
const ICON = path.join(__dirname, '..', 'resources', process.platform === 'win32' ? 'icon.ico' : 'icon.png');

// After the automatic switch, old shortcuts / login items still start Electron: forward them to
// the installed Tauri app. `--stay-electron` keeps Electron for recovery.
const MIGRATED_MARKER = path.join(app.getPath('userData'), 'tauri-migrated.json');
const stayElectron = process.argv.includes('--stay-electron');
// Windows shells up to 0.1.5 wrote the marker but never ran the installer. Retry those once,
// recorded separately because a retry reuses the original manifest, sourceVersion included.
const RETRY_MARKER = path.join(app.getPath('userData'), 'tauri-migration-retried.json');
function retriesBrokenHandoff() {
  if (process.platform !== 'win32' || fs.existsSync(RETRY_MARKER)) return false;
  try {
    const { id, sourceVersion } = JSON.parse(fs.readFileSync(MIGRATED_MARKER, 'utf8'));
    return !!id && /^0\.(0\.\d+|1\.[0-5])$/.test(sourceVersion) && sourceVersion !== app.getVersion();
  } catch { return false; }
}
const retryHandoff = retriesBrokenHandoff();
let migrationPaused = stayElectron || (fs.existsSync(MIGRATED_MARKER) && !retryHandoff);

function installedTauri() {
  try {
    const { id } = JSON.parse(fs.readFileSync(MIGRATED_MARKER, 'utf8'));
    if (!id) return null; // Older markers were written before installation even started.
    const receipt = path.join(os.homedir(), '.ga-harness-migration', 'tauri-ready.json');
    const ready = JSON.parse(fs.readFileSync(receipt, 'utf8'));
    if (ready.id !== id || !path.isAbsolute(ready.target)) return null;
    const stat = fs.statSync(ready.target);
    if (process.platform === 'darwin') return stat.isDirectory() && ready.target.endsWith('.app') ? ready.target : null;
    fs.accessSync(ready.target, fs.constants.X_OK);
    return stat.isFile() ? ready.target : null;
  } catch { return null; }
}
const forwardTo = migrationEnabled && !stayElectron ? installedTauri() : null;

if (forwardTo) {
  if (process.platform === 'darwin') spawn('open', [forwardTo], { detached: true, stdio: 'ignore' }).unref();
  else spawn(forwardTo, [], { detached: true, stdio: 'ignore', windowsHide: false }).unref();
  app.quit();
} else if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => showWindow());
  // macOS: clicking the Dock icon brings the hidden window back.
  app.on('activate', () => showWindow());
  app.whenReady().then(() => { ensureDockIcon(); return boot(); });
}

// macOS: some launch contexts (login / session restore) start the process as an accessory app
// (lsappinfo "UIElement"): no Dock icon, no Cmd-Tab, and the policy never recovers by itself.
// A login launch only hides the window; the app itself is always a regular one.
function ensureDockIcon() {
  if (process.platform !== 'darwin') return;
  try { app.setActivationPolicy('regular'); } catch (err) { console.error('[shell] setActivationPolicy failed:', err); }
  try {
    if (app.dock && !app.dock.isVisible()) app.dock.show().catch((err) => console.error('[shell] dock.show failed:', err));
  } catch (err) { console.error('[shell] dock.show failed:', err); }
}

function fromBackend(event) {
  // Only the backend page may use the bridge; never a navigated-away or embedded origin.
  try { return new URL(event.senderFrame.url).origin === origin; } catch { return false; }
}

function fromMain(event) {
  return win && !win.isDestroyed() && event.sender === win.webContents && fromBackend(event);
}

function registerBridge() {
  // The page reports its UI language on every load; tray and dialogs follow it.
  ipcMain.on('gah:set-lang', (event, lang) => {
    if (fromBackend(event) && setLanguage(lang)) refreshTrayMenu();
  });
  // Desktop windows declared by web plugins: the main page forwards the declarations.
  const fromPlugin = (event) => pluginWindows && fromBackend(event) && pluginWindows.entryFor(event.sender);
  ipcMain.on('gah:plugin-windows', (event, list) => { if (fromMain(event) && pluginWindows) pluginWindows.sync(list); });
  ipcMain.on('gah:plugin-open', (event, key) => { if (fromMain(event) && pluginWindows) pluginWindows.open(String(key || '')); });
  // Plugin window pages -> shell.
  ipcMain.on('gah:plugin-layout', (event, box) => { if (fromPlugin(event)) pluginWindows.layout(event.sender, box || {}); });
  ipcMain.on('gah:plugin-drag', (event, phase, x, y) => { if (fromPlugin(event)) pluginWindows.dragEvent(event.sender, String(phase), Number(x) || 0, Number(y) || 0); });
  ipcMain.on('gah:plugin-open-main', (event) => { if (fromPlugin(event)) showWindow(); });
  // Main page or plugin pages: system notification (click brings the main window) and taskbar flash.
  ipcMain.on('gah:plugin-notify', (event, opts) => {
    if (!(fromMain(event) || fromPlugin(event)) || !Notification.isSupported() || !opts || typeof opts !== 'object') return;
    const n = new Notification({ title: String(opts.title || 'GenericAgent-Harness').slice(0, 120), body: String(opts.body || '').slice(0, 400), icon: ICON, silent: !!opts.silent });
    n.on('click', () => showWindow());
    n.show();
  });
  ipcMain.on('gah:plugin-flash', (event, on) => {
    if (!(fromMain(event) || fromPlugin(event)) || !win || win.isDestroyed()) return;
    if (on && win.isFocused()) return;
    win.flashFrame(!!on);
  });
  ipcMain.handle('gah:pick-directory', async (event, opts = {}) => {
    if (!fromBackend(event)) throw new Error('forbidden');
    const res = await dialog.showOpenDialog(win, {
      title: typeof opts.title === 'string' ? opts.title : undefined,
      defaultPath: typeof opts.defaultPath === 'string' ? opts.defaultPath : undefined,
      properties: ['openDirectory', 'createDirectory'],
    });
    return res.canceled ? null : res.filePaths[0];
  });
  ipcMain.handle('gah:open-path', async (event, target) => {
    if (!fromBackend(event) || typeof target !== 'string' || !path.isAbsolute(target)) throw new Error('forbidden');
    const err = await shell.openPath(target);
    if (err) throw new Error(err);
    return true;
  });
  ipcMain.handle('gah:open-external', async (event, url) => {
    if (!fromBackend(event)) throw new Error('forbidden');
    return openExternal(url);
  });
  ipcMain.handle('gah:autostart-get', (event) => {
    if (!fromBackend(event)) throw new Error('forbidden');
    return { supported: autostart.supported(), enabled: autostart.isEnabled() };
  });
  ipcMain.handle('gah:autostart-set', (event, on) => {
    if (!fromBackend(event) || typeof on !== 'boolean') throw new Error('forbidden');
    const enabled = autostart.setEnabled(on);
    refreshTrayMenu();
    return { supported: true, enabled };
  });
  ipcMain.handle('gah:update-status', (event) => {
    if (!fromBackend(event) || !updater) throw new Error('forbidden');
    return updater.status();
  });
  ipcMain.handle('gah:update-state', (event) => {
    if (!fromBackend(event) || !updater) throw new Error('forbidden');
    return updater.snapshot();
  });
  ipcMain.handle('gah:update-check', (event) => {
    if (!fromBackend(event) || !updater) throw new Error('forbidden');
    return updater.check({ ui: true });
  });
  ipcMain.handle('gah:update-install', (event) => {
    if (!fromBackend(event) || !updater) throw new Error('forbidden');
    return updater.install();
  });
  ipcMain.handle('gah:update-install-shell', (event) => {
    if (!fromBackend(event) || !updater) throw new Error('forbidden');
    return updater.installShell();
  });
  ipcMain.handle('gah:migration-prepare', (event) => {
    if (!fromMain(event) || event.senderFrame.parent !== null || !migrationEnabled) throw new Error('forbidden');
    return prepareMigration();
  });
  ipcMain.handle('gah:migration-export', async (event) => {
    if (!fromMain(event) || event.senderFrame.parent !== null || !migrationEnabled || !backend || quitting || preparingMigration) throw new Error('forbidden');
    if (exportingMigration) return { saved: false };
    exportingMigration = true;
    try {
      const result = await dialog.showSaveDialog(win, {
        title: t('保存 Tauri 迁移清单', 'Save Tauri migration manifest'),
        defaultPath: path.join(app.getPath('documents'), 'ga-harness-migration.json'),
        filters: [{ name: 'JSON', extensions: ['json'] }],
      });
      if (result.canceled || !result.filePath || quitting) return { saved: false };
      const manifest = await migrationManifest(backend, app.getVersion(), electronInstallDir());
      try {
        await writeMigrationManifest(result.filePath, manifest);
      } catch (err) {
        if (err.code === 'EEXIST') throw new Error(t('文件已存在，请使用另一个文件名。', 'That file already exists. Choose another name.'));
        throw err;
      }
      return { saved: true };
    } finally {
      exportingMigration = false;
    }
  });
  ipcMain.handle('gah:update-cancel', (event) => {
    if (!fromBackend(event) || !updater) throw new Error('forbidden');
    return updater.cancel();
  });
  ipcMain.handle('gah:update-restart', (event) => {
    if (!fromBackend(event) || !updater) throw new Error('forbidden');
    return updater.restart();
  });
  ipcMain.handle('gah:update-config', (event, patch = {}) => {
    if (!fromBackend(event) || !updater) throw new Error('forbidden');
    const clean = {};
    if (typeof patch.mirror === 'string') clean.mirror = patch.mirror;
    if (typeof patch.autoCheck === 'boolean') clean.autoCheck = patch.autoCheck;
    updater.setConfig(clean);
    refreshTrayMenu();
    return updater.snapshot();
  });
  // Settings > GenericAgent: inspect / change the GA checkout. Changes apply on restart.
  ipcMain.handle('gah:ga-root-info', (event) => {
    if (!fromBackend(event) || !backend) throw new Error('forbidden');
    return backend.gaRootInfo();
  });
  ipcMain.handle('gah:ga-root-choose', async (event) => {
    if (!fromBackend(event) || !backend) throw new Error('forbidden');
    if (backend.gaRootInfo().locked) throw new Error('--ga-root is set in desktop.json args');
    const res = await dialog.showOpenDialog(win, {
      title: t('选择 GenericAgent 目录（包含 agentmain.py）', 'Choose the GenericAgent folder (contains agentmain.py)'),
      defaultPath: backend.gaRoot().value || undefined,
      properties: ['openDirectory'],
    });
    if (res.canceled || !res.filePaths[0]) return { canceled: true, info: backend.gaRootInfo() };
    const dir = res.filePaths[0];
    if (!isGaRoot(dir)) return { error: t(`${dir} 中没有 agentmain.py`, `${dir} does not contain agentmain.py`), info: backend.gaRootInfo() };
    backend.setGaRoot(dir);
    return { info: backend.gaRootInfo() };
  });
  ipcMain.handle('gah:ga-root-set', (event, mode) => {
    if (!fromBackend(event) || !backend) throw new Error('forbidden');
    if (mode !== 'bundled' && mode !== 'auto') throw new Error('bad mode');
    if (backend.gaRootInfo().locked) throw new Error('--ga-root is set in desktop.json args');
    backend.setGaRoot(mode === 'bundled' ? 'bundled' : null);
    return { info: backend.gaRootInfo() };
  });
  ipcMain.handle('gah:ga-root-restart', async (event, force) => {
    if (!fromBackend(event) || !backend) throw new Error('forbidden');
    if (!force && updater && await updater.runningTasks()) return { busy: true };
    await prepareQuit();
    relaunch();
    return { ok: true };
  });
}

// Tray "GenericAgent folder...": pick a checkout and offer a restart (same as Settings).
async function changeGaRootFromTray() {
  if (backend.gaRootInfo().locked) {
    await dialog.showMessageBox({ type: 'info', title: 'GenericAgent-Harness', noLink: true, buttons: [t('确定', 'OK')],
      message: t('GenericAgent 目录已由 --ga-root 固定', 'The GenericAgent folder is fixed by --ga-root'),
      detail: t(`请修改此文件中的 "args"：\n${backend.settings.file}`, `Edit "args" in:\n${backend.settings.file}`) });
    return;
  }
  const current = backend.gaRoot();
  const { response } = await dialog.showMessageBox({
    type: 'question', title: 'GenericAgent-Harness', noLink: true,
    message: t('GenericAgent 目录', 'GenericAgent folder'),
    detail: t(`当前：${current.value || '（未设置）'}\n来源：${current.source || '-'}\n\n可以使用已有的 GenericAgent 目录（包含 agentmain.py），或使用应用内置的副本。`,
      `Current: ${current.value || '(none)'}\nSource: ${current.source || '-'}\n\nUse an existing GenericAgent checkout (contains agentmain.py), or the copy shipped with the app.`),
    buttons: [t('选择目录…', 'Choose folder...'), t('使用内置副本', 'Use bundled copy'), t('取消', 'Cancel')], defaultId: 0, cancelId: 2,
  });
  if (response === 2) return;
  if (response === 0) {
    const res = await dialog.showOpenDialog({ title: t('选择 GenericAgent 目录（包含 agentmain.py）', 'Choose the GenericAgent folder (contains agentmain.py)'),
      defaultPath: current.value || undefined, properties: ['openDirectory'] });
    if (res.canceled || !res.filePaths[0]) return;
    if (!isGaRoot(res.filePaths[0])) {
      dialog.showErrorBox('GenericAgent-Harness', t(`${res.filePaths[0]} 中没有 agentmain.py。`, `${res.filePaths[0]} does not contain agentmain.py.`));
      return;
    }
    backend.setGaRoot(res.filePaths[0]);
  } else {
    backend.setGaRoot('bundled');
  }
  const busy = updater ? await updater.runningTasks() : false;
  const ask = await dialog.showMessageBox({
    type: 'question', title: 'GenericAgent-Harness', noLink: true,
    message: t('重启以使用新的 GenericAgent 目录？', 'Restart to use the new GenericAgent folder?'),
    detail: busy ? t('仍有任务在运行，重启会中断它们。', 'Tasks are still running; restarting stops them.')
      : t('更改将在重启后生效。', 'The change takes effect after a restart.'),
    buttons: [t('立即重启', 'Restart now'), t('稍后', 'Later')], defaultId: busy ? 1 : 0, cancelId: 1,
  });
  if (ask.response === 0) { await prepareQuit(); relaunch(); }
}

// Push updater progress to the page (Settings > Updates listens for it).
function sendUpdateState(snapshot) {
  if (win && !win.isDestroyed()) win.webContents.send('gah:update-state', snapshot);
}

// Tray "Check for updates": show Settings > Updates, where the progress is visible.
function openUpdateSettings() {
  showWindow();
  if (win && !win.isDestroyed()) win.webContents.send('gah:update-open');
  updater.check({ ui: true }).catch(() => {});
}

// Tray mirror dialog "Custom...": show Settings > Updates with the mirror address editor open.
function openMirrorSettings() {
  showWindow();
  if (win && !win.isDestroyed()) win.webContents.send('gah:update-open', { custom: true });
}

// Install and open the Tauri app once this process exits. The handoff manifest is already
// published, so Tauri imports on its first start. Windows: silent per-user NSIS install, then
// launch the installed exe. Linux: copy the AppImage to ~/Applications and run it. macOS: copy
// the .app out of the dmg next to this app (or ~/Applications) and open it. No user steps.
const TAURI_PRODUCT = 'GenericAgent-Harness';
const TAURI_BUNDLE_ID = 'io.github.fwind43.ga-harness.tauri-preview';
function launchTauriInstaller(file) {
  const detached = { detached: true, stdio: 'ignore' };
  if (process.platform === 'win32') {
    const q = (v) => `'${String(v).replace(/'/g, "''")}'`;
    // /R lets NSIS launch the installed binary from its actual $INSTDIR on success.
    const script = [
      `Wait-Process -Id ${process.pid} -ErrorAction SilentlyContinue`,
      `Start-Process -FilePath ${q(file)} -ArgumentList '/S','/R','/GAHHandoff' -Wait`,
    ].join('; ');
    const encoded = Buffer.from(script, 'utf16le').toString('base64');
    // A detached powershell.exe has no console and exits 0 without running the script.
    // cmd.exe survives detached and gives PowerShell a console of its own.
    spawn('cmd.exe', ['/d', '/c', 'powershell.exe', '-NoProfile', '-NonInteractive', '-WindowStyle', 'Hidden', '-EncodedCommand', encoded],
      { detached: true, stdio: 'ignore', windowsHide: true }).unref();
    return;
  }
  if (process.platform === 'linux') {
    const target = path.join(os.homedir(), 'Applications', 'GA-Harness-Tauri.AppImage');
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.copyFileSync(file, target);
    fs.chmodSync(target, 0o755);
    spawn('/bin/sh', ['-c', 'while kill -0 "$0" 2>/dev/null; do sleep 0.5; done; exec "$1"', String(process.pid), target], detached).unref();
    return;
  }
  // macOS: prefer the folder holding this app (usually /Applications); fall back to ~/Applications.
  let destDir = path.dirname(electronInstallDir());
  try { fs.accessSync(destDir, fs.constants.W_OK); } catch { destDir = path.join(os.homedir(), 'Applications'); }
  const script = `
    set -eu
    bundle_id=$4
    is_tauri() {
      [ -d "$1" ] && [ ! -L "$1" ] &&
        [ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$1/Contents/Info.plist" 2>/dev/null)" = "$bundle_id" ]
    }
    occupied() { [ -e "$1" ] || [ -L "$1" ]; }

    mkdir -p "$2"
    stage=$(mktemp -d "$2/.gah-tauri.XXXXXX")
    mnt="$stage/image"
    mounted=0
    cleanup() {
      if [ "$mounted" = 1 ]; then hdiutil detach "$mnt" -quiet || return; fi
      # Keep the previous installation available for recovery if restoring it failed.
      if [ ! -e "$stage/previous.app" ]; then rm -rf "$stage"; fi
    }
    trap cleanup EXIT
    mkdir "$mnt"
    hdiutil attach -nobrowse -readonly -mountpoint "$mnt" "$1" >/dev/null
    mounted=1
    for src in "$mnt"/*.app; do
      if is_tauri "$src"; then break; fi
    done
    is_tauri "$src" || exit 1
    ditto "$src" "$stage/incoming.app"
    hdiutil detach "$mnt" -quiet
    mounted=0

    target="$2/$3.app"
    if occupied "$target" && ! is_tauri "$target"; then target="$2/$3 (Tauri).app"; fi
    if occupied "$target"; then
      is_tauri "$target" || exit 1
      mv "$target" "$stage/previous.app"
    fi
    if ! mv "$stage/incoming.app" "$target"; then
      if ! occupied "$target" && [ -d "$stage/previous.app" ]; then mv "$stage/previous.app" "$target"; fi
      exit 1
    fi
    rm -rf "$stage/previous.app"
    while kill -0 "$0" 2>/dev/null; do sleep 0.5; done
    open "$target"
  `;
  spawn('/bin/sh', ['-c', script, String(process.pid), file, destDir, TAURI_PRODUCT, TAURI_BUNDLE_ID], detached).unref();
}

async function backendIdle() {
  const state = await net.fetch(new URL('/api/state', backend.url).href, {
    headers: { 'X-GAH-Token': backend.token }, cache: 'no-store', signal: AbortSignal.timeout(5000),
  });
  if (!state.ok) throw new Error(`Backend state unavailable (${state.status})`);
  const snapshot = await state.json();
  return snapshot.running === false && !snapshot.runs?.some(run => ['running', 'cancelling'].includes(run.status));
}

// Stop the backend, publish the handoff, install + open Tauri and quit. Only call when idle.
async function handOverToTauri(installer, manifest) {
  // Commit the attempt before touching the backend. A crash, failed install or failed import
  // must boot Electron normally until the user explicitly retries from Settings.
  try {
    // Tauri commits the exact manifest with its imported data. Reuse it on an explicit
    // retry of the same source, including its id and timestamp, rather than importing twice.
    const previous = JSON.parse(await fs.promises.readFile(MIGRATED_MARKER, 'utf8'));
    if (previous.schema === 1 && previous.source === 'gah-electron' && previous.id &&
        previous.harnessHome === manifest.harnessHome && previous.gaRoot === manifest.gaRoot &&
        previous.gaRootMode === manifest.gaRootMode) manifest = previous;
  } catch (err) { if (err.code !== 'ENOENT' && !(err instanceof SyntaxError)) throw err; }
  if (retryHandoff) await fs.promises.writeFile(RETRY_MARKER, JSON.stringify({ version: app.getVersion() }) + '\n');
  await writeMigrationManifest(MIGRATED_MARKER, manifest, { replace: true });
  migrationPaused = true;
  stoppingForMigration = true;
  if (!await backend.stopForMigration()) throw new Error(t('后端未正常退出。', 'The backend did not shut down cleanly.'));
  await publishMigrationManifest(manifest);
  if (installer) launchTauriInstaller(installer);
  quitting = true;
  app.quit();
}

// Automatic switch, triggered by the update check when the release ships a Tauri build:
// download + verify in the background, wait until no task runs, then hand over. No dialogs;
// any failure before the backend stops leaves Electron untouched and retries on the next check.
let autoMigrating = false;
async function autoMigrate(info) {
  if (!migrationEnabled || migrationPaused || autoMigrating || quitting || preparingMigration || exportingMigration || !backend?.url) return;
  autoMigrating = true;
  try {
    const installer = await updater.downloadTauri(info);
    if (!installer) return;
    while (!quitting) {
      if (!preparingMigration && !exportingMigration && await backendIdle().catch(() => false)) break;
      await new Promise(r => setTimeout(r, 15000));
    }
    if (quitting) return;
    preparingMigration = true;
    if (!await backendIdle()) return;   // a task started in between; next check retries
    const manifest = await migrationManifest(backend, app.getVersion(), electronInstallDir());
    if (Notification.isSupported()) {
      new Notification({ title: 'GenericAgent-Harness', body: t('正在切换到新版桌面端，稍后自动打开。', 'Switching to the new desktop app; it opens automatically.') }).show();
    }
    await handOverToTauri(installer, manifest);
  } catch (err) {
    console.error('[migration] automatic switch failed:', err);
    if (stoppingForMigration) { await prepareQuit(); relaunch(); }
  } finally {
    autoMigrating = false;
    preparingMigration = false;
  }
}

// Publish the automatic handoff only after the backend exits normally.
async function prepareMigration() {
  if (!backend?.url || !updater || quitting || autoMigrating || preparingMigration || exportingMigration || updater.busy || updater.ready) {
    throw new Error(t('当前无法迁移，请等待正在进行的操作完成。', 'Wait for the current operation to finish before migrating.'));
  }
  preparingMigration = true;
  try {
    const { response } = await dialog.showMessageBox(win, {
      type: 'warning',
      message: t('退出 Electron 并准备迁移？', 'Quit Electron and prepare to migrate?'),
      detail: t('请先结束所有任务。将自动下载并安装 Tauri 版，Electron 退出后自动打开并导入数据；确认数据完整前请保留 Electron 和原目录。',
        'Finish all tasks first. The Tauri app is downloaded and installed automatically, then opens and imports your data after Electron exits. Keep the old app and folders until you verify the import.'),
      buttons: [t('取消', 'Cancel'), t('退出并准备迁移', 'Quit and prepare migration')],
      defaultId: 0, cancelId: 0, noLink: true,
    });
    if (response !== 1 || quitting) return;
    const manifest = await migrationManifest(backend, app.getVersion(), electronInstallDir());
    // Fetch and verify the installer while the backend still runs; any failure leaves Electron untouched.
    const installer = await updater.downloadTauri();
    if (!installer) {
      const { response: manual } = await dialog.showMessageBox(win, {
        type: 'question',
        message: t('此版本未提供 Tauri 自动安装包。', 'This release has no automatic Tauri installer.'),
        detail: t('仍可退出并准备迁移，之后请手动安装并打开 Tauri。', 'You can still quit and prepare migration, then install and open Tauri yourself.'),
        buttons: [t('取消', 'Cancel'), t('仍然继续', 'Continue anyway')],
        defaultId: 0, cancelId: 0, noLink: true,
      });
      if (manual !== 1 || quitting) return;
    }
    if (!await backendIdle()) {
      throw new Error(t('请确认所有任务已结束，再重试。', 'Verify that all tasks have finished and try again.'));
    }
    await handOverToTauri(installer, manifest);
  } catch (err) {
    if (!stoppingForMigration) throw err;
    await dialog.showMessageBox(win, { type: 'error', message: t('迁移准备失败，将重新打开 Electron。', 'Migration preparation failed. Electron will reopen.'), detail: err.message });
    await prepareQuit();
    relaunch();
  } finally {
    preparingMigration = false;
  }
}

async function prepareQuit() {
  quitting = true;
  if (tray) { tray.destroy(); tray = null; }
  if (backend) await backend.stop();
}

// Restart the whole app: the new Backend picks the freshly installed code.
function relaunch() {
  app.relaunch();
  app.quit();
}

function showWindow() {
  if (!win || win.isDestroyed()) return;
  ensureDockIcon();
  if (win.isMinimized()) win.restore();
  win.show();
  win.focus();
  // Brought back from the tray onto a dead page: reload instead of showing white.
  if (win.webContents.isCrashed()) win.webContents.reload();
}

// Closing the window keeps the backend (and any running task) alive in the tray; only the
// tray menu "Quit" (or app quit on macOS: Cmd+Q / Dock menu) really stops it.
function createTray() {
  try {
    let img = nativeImage.createFromPath(ICON);
    if (process.platform !== 'win32') img = img.resize({ width: process.platform === 'darwin' ? 18 : 16, height: process.platform === 'darwin' ? 18 : 16 });
    tray = new Tray(img);
  } catch (err) {
    // No tray available (e.g. some Linux desktops): fall back to quit-on-close.
    console.error('tray unavailable:', err);
    tray = null;
    return;
  }
  tray.setToolTip('GenericAgent-Harness');
  refreshTrayMenu();
  // Windows/Linux: left click toggles the window (macOS opens the menu on click by itself).
  tray.on('click', () => {
    if (!win) return;
    if (win.isVisible() && win.isFocused()) win.hide(); else showWindow();
  });
}

function refreshTrayMenu() {
  if (!tray) return;
  const items = [{ label: t('显示 GenericAgent-Harness', 'Show GenericAgent-Harness'), click: () => showWindow() }, { type: 'separator' }];
  if (updater) {
    const st = updater.status();
    items.push({
      label: t('更新', 'Updates'),
      submenu: [
        { label: t(`版本 ${st.codeVersion || '?'}（应用 ${st.shellVersion}）`, `Version ${st.codeVersion || '?'} (app ${st.shellVersion})`), enabled: false },
        { label: t('检查更新…', 'Check for updates...'), click: () => openUpdateSettings() },
        { label: t('自动检查', 'Check automatically'), type: 'checkbox', checked: st.autoCheck,
          click: (item) => { updater.setConfig({ autoCheck: item.checked }); refreshTrayMenu(); } },
        { label: t(`下载镜像：${st.mirror || 'GitHub（直连）'}…`, `Download mirror: ${st.mirror || 'GitHub (direct)'}...`),
          click: () => updater.chooseMirror().then(refreshTrayMenu) },
      ],
    }, { type: 'separator' });
  }
  const pluginItems = pluginWindows ? pluginWindows.trayItems() : [];
  if (pluginItems.length) {
    for (const it of pluginItems) items.push({ label: it.label, click: () => { pluginWindows.open(it.key); } });
    items.push({ type: 'separator' });
  }
  if (backend) items.push({ label: t('GenericAgent 目录…', 'GenericAgent folder...'), click: () => { changeGaRootFromTray().catch(() => {}); } }, { type: 'separator' });
  if (autostart.supported()) {
    items.push({ label: t('开机自启', 'Launch at login'), type: 'checkbox', checked: autostart.isEnabled(),
      click: (item) => {
        try { autostart.setEnabled(item.checked); } catch (err) { dialog.showErrorBox('GenericAgent-Harness', String(err.message || err)); }
        refreshTrayMenu();
      } }, { type: 'separator' });
  }
  items.push({ label: t('退出', 'Quit'), click: () => app.quit() });
  tray.setContextMenu(Menu.buildFromTemplate(items));
}

// Referenced local files render as same-origin `api/file?path=...` links; the path may be
// relative to the session workspace, so ask the backend (which also enforces its allowed roots)
// for the resolved absolute path. Returns null for any other link.
function fileLinkPath(linkURL) {
  try {
    const u = new URL(linkURL);
    if (u.origin !== origin || !u.pathname.endsWith('/api/file')) return null;
    return u.searchParams.get('path') || null;
  } catch { return null; }
}

async function resolveFileLink(linkURL) {
  const u = new URL(linkURL);
  u.searchParams.delete('download');
  u.searchParams.set('info', '1');
  const res = await win.webContents.session.fetch(u.toString(), { credentials: 'include' });
  const body = await res.json().catch(() => ({}));
  if (!res.ok || typeof body.path !== 'string' || !path.isAbsolute(body.path)) {
    throw new Error(body.error || `HTTP ${res.status}`);
  }
  return body.path;
}

function fileLinkAction(linkURL, fn) {
  return () => {
    resolveFileLink(linkURL).then(fn).catch((err) => {
      dialog.showErrorBox('GenericAgent-Harness', t(`无法定位文件：${err.message || err}`, `Cannot locate file: ${err.message || err}`));
    });
  };
}

function showContextMenu(params) {
  if (!win || win.isDestroyed()) return;
  const { editFlags = {}, isEditable, selectionText, linkURL, mediaType, srcURL } = params;
  const hasText = Boolean(selectionText && selectionText.trim());
  const items = [];
  const sep = () => { if (items.length && items[items.length - 1].type !== 'separator') items.push({ type: 'separator' }); };
  if (isEditable) {
    items.push(
      { role: 'undo', label: t('撤销', 'Undo'), enabled: editFlags.canUndo },
      { role: 'redo', label: t('重做', 'Redo'), enabled: editFlags.canRedo },
      { type: 'separator' },
      { role: 'cut', label: t('剪切', 'Cut'), enabled: editFlags.canCut },
      { role: 'copy', label: t('复制', 'Copy'), enabled: editFlags.canCopy },
      { role: 'paste', label: t('粘贴', 'Paste'), enabled: editFlags.canPaste },
      { type: 'separator' },
      { role: 'selectAll', label: t('全选', 'Select all'), enabled: editFlags.canSelectAll },
    );
  } else if (hasText) {
    items.push({ role: 'copy', label: t('复制', 'Copy') });
  }
  const filePath = linkURL ? fileLinkPath(linkURL) : null;
  if (filePath) {
    sep();
    items.push(
      { label: t('在文件夹中显示', 'Show in folder'), click: fileLinkAction(linkURL, (p) => shell.showItemInFolder(p)) },
      { label: t('复制文件路径', 'Copy file path'), click: fileLinkAction(linkURL, (p) => clipboard.writeText(p)) },
    );
  } else if (linkURL && /^https?:\/\//i.test(linkURL)) {
    sep();
    items.push(
      { label: t('在浏览器中打开链接', 'Open link in browser'), click: () => openExternalQuiet(linkURL) },
      { label: t('复制链接地址', 'Copy link address'), click: () => clipboard.writeText(linkURL) },
    );
  }
  if (mediaType === 'image' && srcURL) {
    sep();
    items.push(
      { label: t('复制图片', 'Copy image'), click: () => win && win.webContents.copyImageAt(params.x, params.y) },
      { label: t('复制图片地址', 'Copy image address'), click: () => clipboard.writeText(srcURL) },
    );
  }
  if (!isEditable) {
    sep();
    items.push({ role: 'selectAll', label: t('全选', 'Select all') });
  }
  if (items.length && items[items.length - 1].type === 'separator') items.pop();
  if (items.length) Menu.buildFromTemplate(items).popup({ window: win });
}

function createWindow(url) {
  win = new BrowserWindow({
    width: 1280,
    height: 860,
    minWidth: 720,
    minHeight: 480,
    title: 'GenericAgent-Harness',
    icon: ICON,
    show: false,
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      webSecurity: true,
    },
  });
  // Refresh the main page without restarting the backend or its running tasks.
  // Handle this in the shell even when the page is unresponsive or has failed to load.
  win.webContents.on('before-input-event', (event, input) => {
    if (input.key !== 'F5' || input.control || input.alt || input.meta || input.shift) return;
    event.preventDefault();
    if (input.type === 'keyDown' && !input.isAutoRepeat) win.webContents.reload();
  });
  // Login launch with a tray: keep the window hidden (the tray icon brings it back).
  // Also repair direct show paths (ready-to-show / restored windows), not only showWindow().
  win.on('show', ensureDockIcon);
  win.once('ready-to-show', () => { if (!(startHidden && tray)) win.show(); });
  // Stay on the backend origin; everything else opens in the system browser.
  // Same-origin popups (e.g. referenced files via api/file) need the session cookie, which the
  // system browser does not have, so they open in an in-app child window instead.
  const sameOrigin = (target) => { try { return new URL(target).origin === origin; } catch { return false; } };
  win.webContents.setWindowOpenHandler(({ url: target }) => {
    if (sameOrigin(target)) {
      return { action: 'allow', overrideBrowserWindowOptions: {
        width: 1000, height: 760, icon: ICON, autoHideMenuBar: true,
        webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true, webSecurity: true },
      } };
    }
    openExternalQuiet(target);
    return { action: 'deny' };
  });
  win.webContents.on('did-create-window', (child) => {
    child.webContents.setWindowOpenHandler(({ url: target }) => {
      openExternalQuiet(target);
      return { action: 'deny' };
    });
    child.webContents.on('will-navigate', (event, target) => {
      if (!sameOrigin(target)) { event.preventDefault(); openExternalQuiet(target); }
    });
    child.webContents.on('context-menu', (_event, params) => showContextMenu(params));
  });
  win.webContents.on('will-navigate', (event, target) => {
    let same = false;
    try { same = new URL(target).origin === origin; } catch { /* invalid */ }
    if (!same) {
      event.preventDefault();
      openExternalQuiet(target);
    }
  });
  // Electron has no built-in context menu: offer copy/paste like a browser would.
  win.webContents.on('context-menu', (_event, params) => showContextMenu(params));
  win.on('close', (event) => {
    if (quitting || !tray) return;   // real quit, or no tray to come back from
    event.preventDefault();
    win.hide();
  });
  win.on('closed', () => { win = null; });
  // Plugin windows learn whether the main window is in front (e.g. an island collapses then).
  const mainState = () => { if (pluginWindows && win) pluginWindows.sendState({ mainFocused: win.isVisible() && win.isFocused() }); };
  for (const ev of ['focus', 'blur', 'show', 'hide', 'minimize', 'restore']) win.on(ev, mainState);
  win.on('focus', () => { if (win) win.flashFrame(false); });
  // Open plugin windows once the main page has set the session cookie they authenticate with.
  win.webContents.once('did-finish-load', () => { if (pluginWindows) pluginWindows.setOrigin(origin); });
  win.webContents.on('did-finish-load', mainState);
  // A blank window must heal itself: reload after a renderer crash and retry a failed
  // load with backoff, instead of leaving a white page until the app is restarted.
  const page = `${url}?gah_token=${backend.token}`;
  let crashes = [];
  let loadRetry = 0;
  let retryTimer = null;
  const reloadSoon = (delay) => {
    clearTimeout(retryTimer);
    retryTimer = setTimeout(() => {
      if (win && !win.isDestroyed() && !quitting) win.loadURL(page).catch(() => { /* did-fail-load retries */ });
    }, delay);
  };
  win.webContents.on('render-process-gone', (_event, details) => {
    if (quitting || details.reason === 'clean-exit') return;
    const now = Date.now();
    crashes = crashes.filter((at) => now - at < 60000);
    crashes.push(now);
    console.error(`[shell] renderer gone (${details.reason}, exit ${details.exitCode})`);
    if (crashes.length <= 3) reloadSoon(500);
    else dialog.showErrorBox('GenericAgent-Harness', t('页面反复崩溃，请按 F5 重新加载或重启应用。',
      'The page keeps crashing. Press F5 to reload or restart the app.'));
  });
  win.webContents.on('did-fail-load', (_event, code, desc, failedUrl, isMainFrame) => {
    if (!isMainFrame || code === -3 || quitting) return;   // -3 = aborted (navigation replaced)
    console.error(`[shell] load failed (${code} ${desc}) ${failedUrl}`);
    loadRetry += 1;
    reloadSoon(Math.min(10000, 500 * 2 ** Math.min(loadRetry, 5)));
  });
  win.webContents.on('did-finish-load', () => { loadRetry = 0; });
  win.on('unresponsive', () => console.error('[shell] page unresponsive (F5 reloads it)'));
  win.on('closed', () => clearTimeout(retryTimer));
  win.loadURL(page).catch(() => { /* did-fail-load retries */ });
}

// Ask for a GenericAgent checkout until the user picks a valid one (saved to desktop.json)
// or gives up. `reason` explains why we are asking. Returns true when a folder was saved.
async function pickGaRoot(reason, defaultPath) {
  for (;;) {
    const { response } = await dialog.showMessageBox({
      type: 'warning',
      title: 'GenericAgent-Harness',
      message: t('需要 GenericAgent 目录', 'GenericAgent folder needed'),
      detail: t(`${reason}\n\nGenericAgent-Harness 运行在 GenericAgent 目录（包含 agentmain.py 的文件夹）之上。请选择它以继续，选择会保存在：\n${backend.settings.file}`,
        `${reason}\n\nGenericAgent-Harness runs on top of a GenericAgent checkout (the folder that contains agentmain.py). Choose it to continue; the choice is saved in:\n${backend.settings.file}`),
      buttons: [t('选择目录…', 'Choose folder...'), t('退出', 'Quit')],
      defaultId: 0,
      cancelId: 1,
      noLink: true,
    });
    if (response !== 0) return false;
    const res = await dialog.showOpenDialog({
      title: t('选择 GenericAgent 目录（包含 agentmain.py）', 'Choose the GenericAgent folder (contains agentmain.py)'),
      defaultPath: defaultPath || undefined,
      properties: ['openDirectory'],
    });
    if (res.canceled || !res.filePaths[0]) continue;
    const dir = res.filePaths[0];
    if (!isGaRoot(dir)) {
      reason = t(`${dir} 中没有 agentmain.py。`, `${dir} does not contain agentmain.py.`);
      defaultPath = dir;
      continue;
    }
    backend.setGaRoot(dir);
    return true;
  }
}

// Make sure a usable GA folder is configured before the backend starts.
async function ensureGaRoot() {
  const { value, source } = backend.gaRoot();
  if (isGaRoot(value)) return true;
  const cfg = path.join(backend.dataDir().path, 'config.toml');
  const reason = value
    ? t(`配置的 GenericAgent 目录不可用：\n${value}\n（来自 ${source}；未找到 agentmain.py）`,
      `The configured GenericAgent folder is not usable:\n${value}\n(from ${source}; agentmain.py not found)`)
    : t(`尚未配置 GenericAgent 目录（没有 GA_ROOT，${cfg} 中也没有 ga_root）${
      backend.bundledGaError ? `，且内置副本无法准备：\n${backend.bundledGaError}` : '。'}`,
    `No GenericAgent folder is configured (no GA_ROOT, no ga_root in ${cfg})${
      backend.bundledGaError ? `, and the bundled copy could not be prepared:\n${backend.bundledGaError}` : '.'}`);
  return pickGaRoot(reason, value);
}

// ---- Startup window --------------------------------------------------------------------
// A cold start can take minutes (first-run .pyc compilation, antivirus scanning). Fast starts
// never see this window: it only appears after STARTUP_SPLASH_DELAY_MS, and never on a
// tray-hidden login launch. It shows the backend's latest startup stage.
const STARTUP_SPLASH_DELAY_MS = 1500;

function stageText(info) {
  const stages = {
    imports: t('加载核心模块', 'Loading core modules'),
    launcher: t('准备 Python 运行环境', 'Preparing the Python runtime'),
    discover: t('扫描插件', 'Scanning plugins'),
    plugins: t('加载插件', 'Loading plugins'),
    frontend: t('启动 Web 服务', 'Starting the web server'),
    ready: t('即将完成', 'Almost ready'),
  };
  if (!info) return t('正在启动后端…', 'Starting the backend...');
  const label = stages[info.stage] || info.stage;
  return info.detail && info.stage === 'plugins' ? `${label} ${info.detail}` : label;
}

function startupSplash() {
  let splash = null;
  let text = stageText(null);
  const started = Date.now();
  const render = () => {
    if (!splash || splash.isDestroyed()) return;
    const secs = Math.round((Date.now() - started) / 1000);
    const hint = secs >= 20 ? t('首次启动或杀毒软件扫描时可能需要几分钟', 'The first start or an antivirus scan can take a few minutes') : '';
    splash.webContents.executeJavaScript(
      `document.getElementById('s').textContent=${JSON.stringify(text)};`
      + `document.getElementById('h').textContent=${JSON.stringify(hint)};`
      + `document.getElementById('t').textContent=${JSON.stringify(`${secs}s`)};`,
    ).catch(() => {});
  };
  const timer = setTimeout(() => {
    if (startHidden) return;   // login launch: stay quiet; the tray appears once ready
    splash = new BrowserWindow({
      width: 420, height: 160, frame: false, resizable: false, show: false, center: true,
      title: 'GenericAgent-Harness', icon: ICON, skipTaskbar: false,
      webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true },
    });
    const html = `<!doctype html><meta charset="utf-8"><body style="margin:0;font:14px system-ui,sans-serif;
      display:flex;flex-direction:column;justify-content:center;height:100vh;padding:0 24px;box-sizing:border-box;
      background:#1e1e22;color:#ddd;-webkit-app-region:drag;user-select:none">
      <div style="font-weight:600;font-size:15px;margin-bottom:10px">GenericAgent-Harness</div>
      <div><span id="s"></span> <span id="t" style="color:#888"></span></div>
      <div id="h" style="color:#888;font-size:12px;margin-top:8px"></div></body>`;
    splash.loadURL(`data:text/html;charset=utf-8,${encodeURIComponent(html)}`);
    splash.once('ready-to-show', () => { if (splash && !splash.isDestroyed()) { render(); splash.show(); } });
  }, STARTUP_SPLASH_DELAY_MS);
  const tick = setInterval(render, 1000);
  return {
    update(info) { text = stageText(info); render(); },
    close() {
      clearTimeout(timer);
      clearInterval(tick);
      if (splash && !splash.isDestroyed()) splash.destroy();
      splash = null;
    },
  };
}

async function boot() {
  let splash = null;
  try {
    backend = new Backend(app.getPath('userData'), app.isPackaged ? process.resourcesPath : null, app.getVersion());
    initLanguage(backend.settings.file);
    if (!(await ensureGaRoot())) {
      app.exit(1);
      return;
    }
    backend.start();
    splash = startupSplash();
    const url = await backend.waitReady({ onProgress: (info) => splash.update(info) });
    origin = new URL(url).origin;
    updater = new Updater({ migrationEnabled, isMigrationPaused: () => migrationPaused, autoMigrate: migrationEnabled ? autoMigrate : null, isPreparingMigration: () => preparingMigration, getBackend: () => backend, getWindow: () => win, relaunch, prepareQuit, onState: sendUpdateState, openSettings: openMirrorSettings });
    pluginWindows = new PluginWindows({ dataDir: app.getPath('userData'), preload: path.join(__dirname, 'preload.js'), icon: ICON, onChange: () => refreshTrayMenu() });
    registerBridge();
    createTray();
    createWindow(url);
    // Close the startup window only once the main window exists, so there is never a moment
    // with no window (window-all-closed would quit the app before the tray exists).
    splash.close();
    booting = false;
    updater.schedule();
    backend.exited.then((code) => {
      if (quitting || stoppingForMigration) return;
      dialog.showErrorBox('GenericAgent-Harness', t(`后端已停止（代码 ${code}）。\n\n${backend.tail.slice(-15).join('\n')}\n\n日志：${backend.logFile}`,
        `The backend stopped (code ${code}).\n\n${backend.tail.slice(-15).join('\n')}\n\nLog: ${backend.logFile}`));
      app.quit();
    });
  } catch (err) {
    if (splash) splash.close();   // booting stays true: the error dialogs below decide the exit
    const tail = backend ? backend.tail.slice(-15).join('\n') : '';
    const where = backend ? t(`\n\n日志：${backend.logFile}\n设置：${backend.settings.file}`, `\n\nLog: ${backend.logFile}\nSettings: ${backend.settings.file}`) : '';
    if (backend) await backend.stop(1000);
    // Downloaded code that does not start: blacklist it and fall back to the previous/built-in code.
    if (backend && backend.code.source === 'update' && backend.rejectUpdatedCode()) {
      await dialog.showMessageBox({
        type: 'warning', title: 'GenericAgent-Harness',
        message: t(`更新后的版本 ${backend.code.version} 启动失败`, `Updated version ${backend.code.version} failed to start`),
        detail: t(`将回退到上一个版本。\n\n${err.message}\n\n${tail}${where}`, `Falling back to the previous version.\n\n${err.message}\n\n${tail}${where}`),
        buttons: [t('确定', 'OK')], noLink: true,
      });
      app.relaunch();
      app.exit(1);
      return;
    }
    // A wrong-but-plausible GA folder only shows up once the backend runs: let the user re-pick.
    const { response } = await dialog.showMessageBox({
      type: 'error',
      title: 'GenericAgent-Harness',
      message: t('GenericAgent-Harness 启动失败', 'GenericAgent-Harness failed to start'),
      detail: `${err.message}\n\n${tail}${where}`,
      buttons: backend ? [t('退出', 'Quit'), t('选择 GenericAgent 目录…', 'Choose GenericAgent folder...')] : [t('退出', 'Quit')],
      defaultId: 0,
      cancelId: 0,
      noLink: true,
    });
    if (response === 1 && await pickGaRoot(t('请选择另一个 GenericAgent 目录。', 'Choose a different GenericAgent folder.'), backend.gaRoot().value)) {
      app.relaunch();
    }
    app.exit(1);
  }
}

// Windows logoff/shutdown: let the hidden window close instead of blocking the session end.
app.on('session-end', () => { quitting = true; });

// With a tray the window is only hidden, so this fires only without one (or during quit).
app.on('window-all-closed', () => { if (!tray && !booting) app.quit(); });

app.on('before-quit', (event) => {
  if (preparingMigration && !quitting) { event.preventDefault(); return; }
  if (quitting || !backend) return;
  quitting = true;
  event.preventDefault();
  if (tray) { tray.destroy(); tray = null; }
  if (pluginWindows) pluginWindows.closeAll();
  backend.stop().finally(() => app.exit(0));
});
