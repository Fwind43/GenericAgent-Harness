import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { T, language } from '../i18n';
import { settings, useSettings } from '../settings';

// Built-in "Updates" settings section. Only exists inside the desktop shell, where the
// preload exposes window.gahDesktop.updates; the main-process Updater pushes its state
// (phase, download progress, log) so the user can follow a check/download/install.
const ID = 'updates';

type Preset = { label: string; value: string };
type LogLine = { t: number; level: string; msg: string };
type UpdateState = {
  shellVersion: string; codeVersion: string; codeSource: string; packaged: boolean;
  releasesPage: string; settingsFile: string; autoCheck: boolean; mirror: string; presets: Preset[];
  phase: string; kind: string | null; shellHint?: string | null; version: string | null; received: number; total: number;
  error: string | null; checkedAt: number | null; busy: boolean;
  shellUpdate?: { version: string; kind: 'shell' | 'manual'; required: boolean } | null;
  migrationEnabled?: boolean; migrationPaused?: boolean; cancellable?: boolean; log: LogLine[];
};
type UpdatesApi = {
  state(): Promise<UpdateState>;
  check(): Promise<unknown>;
  install(): Promise<unknown>;
  installShell?(): Promise<unknown>;
  prepareMigration?(): Promise<void>;
  exportMigration?(): Promise<{ saved: boolean }>;
  cancel?(): Promise<unknown>;
  restart(): Promise<unknown>;
  configure(patch: Partial<Pick<UpdateState, 'autoCheck' | 'mirror'>>): Promise<unknown>;
  onState(fn: (s: UpdateState) => void): () => void;
  onOpen(fn: (opts: { custom?: boolean }) => void): () => void;
};
type DesktopApi = { updates?: UpdatesApi; openExternal?: (url: string) => Promise<unknown> };

const desktop = (window as unknown as { gahDesktop?: DesktopApi }).gahDesktop;
const api = desktop?.updates;

const ACTIVE = new Set(['checking', 'downloading', 'verifying', 'installing']);
const mb = (n: number) => (n / 1048576).toFixed(1) + ' MB';
const clock = (t: number) => new Date(t).toLocaleTimeString();

// Shell updaters (Tauri and Electron) log in English; show the activity log in the UI language.
const LOG_ZH: [RegExp, (...m: string[]) => string][] = [
  [/^Checking update\.json on GitHub$/, () => '正在从 GitHub 检查 update.json'],
  [/^Checking update\.json via mirror (.+)$/, (_, m) => `正在通过镜像 ${m} 检查 update.json`],
  [/^Checking for updates \((background|manual)\) via (.+)$/, (_, k, m) => `正在${k === 'background' ? '后台' : '手动'}检查更新（${m === 'GitHub' ? 'GitHub' : '镜像 ' + m}）`],
  [/^Native update feed: (.+)$/, (_, e) => `桌面壳更新源不可用：${e}`],
  [/^Code (\S+) is already installed; restart to apply$/, (_, v) => `代码 ${v} 已安装，重启后生效`],
  [/^Code (\S+) is available \(running code (\S+), shell (\S+)\)$/, (_, v, c, s) => `代码 ${v} 可更新（当前代码 ${c}，桌面壳 ${s}）`],
  [/^Release (\S+) requires desktop shell (\S+); current shell is (\S+)$/, (_, v, m, s) => `版本 ${v} 需要桌面壳 ${m} 或更高，当前桌面壳为 ${s}`],
  [/^Code is up to date: latest release is (\S+), running code (\S+)$/, (_, v, c) => `代码已是最新：最新版本 ${v}，当前代码 ${c}`],
  [/^Up to date: latest release is (\S+), running code (\S+), shell (\S+)$/, (_, v, c, s) => `已是最新：最新版本 ${v}，当前代码 ${c}，桌面壳 ${s}`],
  [/^Desktop shell (\S+) can be updated in place \(current (\S+)\)$/, (_, v, c) => `桌面壳 ${v} 可直接更新（当前 ${c}）`],
  [/^Desktop shell (\S+) needs the desktop installer \(current (\S+)\)$/, (_, v, c) => `桌面壳 ${v} 需要下载安装包更新（当前 ${c}）`],
  [/^Desktop shell (\S+) is recommended; running (\S+)\. .*$/, (_, v, c) => `推荐升级桌面壳到 ${v}（当前 ${c}），请使用单独的桌面壳更新操作`],
  [/^Downloading code (\S+) \((.+)\)$/, (_, v, n) => `正在下载代码 ${v}（${n}）`],
  [/^Downloading installer (\S+)$/, (_, v) => `正在下载安装包 ${v}`],
  [/^Downloading (.+)$/, (_, u) => `正在下载 ${u}`],
  [/^Download cancelled$/, () => '已取消下载'],
  [/^Cancelling the download$/, () => '正在取消下载'],
  [/^Cancelled; you can switch the source and try again$/, () => '已取消，可切换下载源后重试（代码包下载会从断点继续）'],
  [/^Resuming code (\S+) at (\S+) of (\S+) MB$/, (_, v, a, b) => `从断点继续下载代码 ${v}（${a} / ${b} MB）`],
  [/^This source cannot resume; downloading from the start$/, () => '当前下载源不支持断点续传，将从头下载'],
  [/^Code (\S+) verified and installed; restart to apply$/, (_, v) => `代码 ${v} 已校验并安装，重启后生效`],
  [/^Version (\S+) installed; restart to use it$/, (_, v) => `版本 ${v} 已安装，重启后生效`],
  [/^Opening the release page to download the desktop installer$/, () => '正在打开发布页下载桌面安装包'],
  [/^Opened the release page$/, () => '已打开发布页'],
  [/^Desktop shell (\S+) downloaded and verified; installing$/, (_, v) => `桌面壳 ${v} 已下载并校验，正在安装`],
  [/^Downloaded (.+); verifying SHA-256$/, (_, n) => `已下载 ${n}，正在校验 SHA-256`],
  [/^Downloaded (.+); extracting (.+)$/, (_, n, f) => `已下载 ${n}，正在解压 ${f}`],
  [/^Checksum OK; extracting the app bundle$/, () => '校验通过，正在解压应用包'],
  [/^(?:App|Installer) (\S+) downloaded; restart to install it$/, (_, v) => `${v} 已下载，重启后安装`],
  [/^Restarting to apply (\S+)$/, (_, v) => `正在重启以应用 ${v}`],
  [/^Postponed (\S+)$/, (_, v) => `已推迟 ${v}`],
  [/^Version (\S+) ships the Tauri app; switching automatically$/, (_, v) => `版本 ${v} 为 Tauri 版，正在自动切换`],
  [/^Tauri installer saved to (.+)$/, (_, f) => `Tauri 安装包已保存到 ${f}`],
  [/^Tauri installer unavailable: (.+)$/, (_, e) => `Tauri 安装包不可用：${e}`],
  [/^Looking up the installer for this platform$/, () => '正在查找本平台的安装包'],
  [/^Running from source: .*$/, () => '源码运行：更新仅适用于打包版本'],
  [/^Settings saved: mirror (.+), auto check (on|off)$/, (_, m, a) => `设置已保存：镜像 ${m === 'GitHub (direct)' ? 'GitHub（直连）' : m}，自动检查${a === 'on' ? '开启' : '关闭'}`],
  [/^Update failed: (.+)$/s, (_, e) => `更新失败：${e}`],
  [/^Install failed: (.+)$/s, (_, e) => `安装失败：${e}`],
];
const logText = (msg: string) => {
  if (language !== 'zh') return msg;
  for (const [re, f] of LOG_ZH) { const m = re.exec(msg); if (m) return f(...m); }
  return msg;
};

function phaseText(s: UpdateState) {
  switch (s.phase) {
    case 'checking': return T('正在检查更新…', 'Checking for updates…');
    case 'latest': return api?.installShell
      ? T('代码和桌面壳均已是最新版本', 'Code and desktop shell are up to date')
      : T('代码已是最新版本；桌面壳请查看下载页', 'Code is up to date; check the download page for desktop shell updates');
    case 'available': return s.kind === 'manual'
      ? T(`桌面壳 ${s.version} 可用，需要手动下载安装包`, `Desktop shell ${s.version} is available; download the installer manually`)
      : s.kind === 'shell'
        ? T(`桌面壳 ${s.version} 可更新`, `Desktop shell ${s.version} is available`)
        : T(`代码 ${s.version} 可更新`, `Code ${s.version} is available`);
    case 'downloading': return T('正在下载…', 'Downloading…');
    case 'verifying': return T('正在校验文件…', 'Verifying…');
    case 'installing': return T('正在安装…', 'Installing…');
    case 'ready': return T(`${s.version} 已就绪，重启后生效`, `${s.version} is ready; restart to apply`);
    case 'error': return T('更新失败：', 'Update failed: ') + (s.error || '');
    case 'source': return T('源码运行，不支持自动更新（请用 git pull）', 'Running from source; use git pull to update');
    default: return T('尚未检查', 'Not checked yet');
  }
}

export function UpdateSettings() {
  const { open, active } = useSettings();
  const visible = open && active === ID;
  const [state, setState] = useState<UpdateState | null>(null);
  const [failure, setFailure] = useState('');
  const [migrationSaved, setMigrationSaved] = useState(false);
  const [exportingMigration, setExportingMigration] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState('');
  const [mirrorError, setMirrorError] = useState('');
  const logRef = useRef<HTMLDivElement>(null);
  const stateRef = useRef(state);
  stateRef.current = state;

  useLayoutEffect(() => api ? settings.register({ id: ID, label: T('更新', 'Updates'), icon: 'refresh', order: -90 }) : undefined, []);
  useEffect(() => {
    if (!api) return;
    let alive = true;
    api.state().then(s => { if (alive) setState(s); }).catch(() => {});
    const offState = api.onState(s => setState(s));
    const offOpen = api.onOpen(opts => {
      settings.show(); settings.select(ID);
      if (!opts?.custom) return;
      // Tray "Custom..." asks for the mirror address editor.
      const cur = stateRef.current;
      setDraft(cur && !cur.presets.some(p => p.value === cur.mirror) ? cur.mirror : '');
      setMirrorError(''); setEditing(true);
    });
    return () => { alive = false; offState(); offOpen(); };
  }, []);
  useEffect(() => {
    if (state && !editing && !state.presets.some(p => p.value === state.mirror)) setDraft(state.mirror);
  }, [state?.mirror, editing]);
  useEffect(() => {
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [state?.log.length, visible]);

  if (!api) return null;
  const run = (p: Promise<unknown>) => { setFailure(''); p.catch((e: Error) => setFailure(e?.message || String(e))); };
  const s = state;
  const working = !!s && (s.busy || ACTIVE.has(s.phase));
  const staged = s?.phase === 'ready';
  const openReleases = () => {
    if (s && desktop?.openExternal) run(desktop.openExternal(s.releasesPage));
  };
  const pct = s && s.total > 0 ? Math.min(100, Math.round(s.received / s.total * 100)) : null;
  const isPreset = !!s && s.presets.some(p => p.value === s.mirror);
  const custom = !!s && (editing || !isPreset);
  const saveMirror = () => {
    const v = draft.trim();
    if (!/^https?:\/\/[^\s/]+/i.test(v)) { setMirrorError(T('请输入以 http:// 或 https:// 开头的地址', 'Enter an address starting with http:// or https://')); return; }
    setMirrorError('');
    run(api.configure({ mirror: v }).then(() => api.state()).then(n => { setState(n); setEditing(false); }));
  };

  return <section id={'gah-settings-panel-' + ID} role="tabpanel" aria-labelledby={'gah-settings-tab-' + ID}
    className="gah-settings-panel gah-update-settings" hidden={!visible}>
    {visible && <>
      <div className="dialog-head"><h2>{T('更新', 'Updates')}</h2></div>
      <div className="dialog-content">
        {!s ? <div className="gah-update-status">{T('加载中…', 'Loading…')}</div> : <>
          <div className="gah-setting-row">
            <div className="gah-setting-text"><strong>{T('当前版本', 'Current version')}</strong>
              <span>{T('应用', 'App')} {s.codeVersion}{s.codeSource === 'update' ? T('（已在线更新）', ' (updated)') : ''} · {T('外壳', 'Shell')} {s.shellVersion}</span>
              <span>{T('此处仅更新 Harness 应用与外壳，不会覆盖你的 GenericAgent 源码目录；更新 GA 源码请在对话中发送 /update。',
                'This only updates the Harness app and shell without overwriting your GenericAgent folder; send /update in chat to update GenericAgent source.')}</span></div>
            <button type="button" className="gah-update-btn" disabled={working || staged} onClick={() => run(api.check())}>
              {s.phase === 'checking' ? T('检查中…', 'Checking…') : T('检查更新', 'Check now')}</button>
          </div>

          <div className={'gah-update-card phase-' + s.phase} aria-live="polite">
            <div className="gah-update-status">
              <span className={'gah-update-dot' + (working ? ' busy' : '')} />
              <span className="gah-update-phase">{phaseText(s)}</span>
              {s.checkedAt && !working && <span className="gah-update-time">{T('上次检查', 'Last checked')} {clock(s.checkedAt)}</span>}
            </div>
            {(s.phase === 'downloading' || s.phase === 'verifying' || s.phase === 'installing') && <div className="gah-update-progress">
              <div className={'gah-update-bar' + (pct === null || s.phase !== 'downloading' ? ' indeterminate' : '')}
                role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct ?? undefined}>
                <i style={pct !== null && s.phase === 'downloading' ? { width: pct + '%' } : undefined} /></div>
              {s.phase === 'downloading' && <span>{mb(s.received)}{s.total ? ' / ' + mb(s.total) : ''}{pct !== null ? ` · ${pct}%` : ''}</span>}
            </div>}
            <div className="gah-update-actions">
              {s.phase === 'available' && <button type="button" className="gah-update-btn primary" disabled={working} onClick={() => run(api.install())}>
                {s.kind === 'manual' ? T('下载桌面安装包', 'Download desktop installer') : s.kind === 'shell' ? T('更新桌面壳', 'Update desktop shell') : T('更新代码', 'Update code')}</button>}
              {s.cancellable && api.cancel && <button type="button" className="gah-update-btn" onClick={() => run(api.cancel!())}>{s.phase === 'checking' ? T('取消检查', 'Cancel check') : T('取消下载', 'Cancel download')}</button>}
              {s.phase === 'ready' && <button type="button" className="gah-update-btn primary" onClick={() => run(api.restart())}>{T('立即重启', 'Restart now')}</button>}
              {s.phase === 'error' && <button type="button" className="gah-update-btn" disabled={working} onClick={() => run(api.check())}>{T('重试', 'Retry')}</button>}
              <button type="button" className="gah-update-link" onClick={openReleases}>{T('查看发布说明', 'Release notes')}</button>
            </div>
            {staged && <span className="gah-update-hint">{T('请先重启应用，再检查或安装其他更新。', 'Restart the app before checking for or installing another update.')}</span>}
            {failure && <div className="gah-update-error">{failure}</div>}
          </div>

          <div className="gah-setting-row">
            <div className="gah-setting-text"><strong>{T('桌面壳更新', 'Desktop shell update')}</strong>
              <span>{T('当前桌面壳', 'Current shell')} {s.shellVersion}
                {(s.shellUpdate?.version || s.shellHint) && <> · {s.shellUpdate?.required ? T('需要升级至', 'Requires') : T('推荐升级至', 'Recommended')} {s.shellUpdate?.version || s.shellHint}</>}</span>
              <span>{T('仅更新代码不会升级桌面壳；新壳功能需要下载安装完整桌面应用。', 'Code-only updates do not upgrade the shell; new shell features require the full desktop app.')}</span>
              {!api.installShell && <span>{T('当前壳不支持独立在线升级，请下载桌面安装包手动更新。', 'This shell cannot update itself independently; download the desktop installer to update manually.')}</span>}
            </div>
            <div className="gah-update-actions">
              {api.installShell && s.shellUpdate && <button type="button" className="gah-update-btn" disabled={working || staged || !s.packaged}
                onClick={() => run(api.installShell!())}>
                {s.shellUpdate.kind === 'manual' ? T('下载桌面安装包', 'Download desktop installer') : T('更新桌面壳', 'Update desktop shell')}</button>}
              {(!api.installShell || !s.shellUpdate || s.shellUpdate.kind !== 'manual') && <button type="button" className="gah-update-btn" disabled={working || staged} onClick={openReleases}>
                {T('下载桌面安装包', 'Download desktop installer')}</button>}
            </div>
          </div>

          {api.prepareMigration && s.migrationEnabled && <div className="gah-setting-row">
            <div className="gah-setting-text"><strong>{T('准备迁移到 Tauri', 'Prepare to migrate to Tauri')}</strong>
              <span>{T('导出当前数据目录和 GenericAgent 目录的位置。请保留旧安装和原目录，直到在 Tauri 中完成导入。',
                'Export the locations of the current data and GenericAgent folders. Keep the old installation and folders until import finishes in Tauri.')}</span>
              {s.migrationPaused && <span role="status">{T('自动迁移已暂停。可以继续使用 Electron，或在准备好后手动重试。', 'Automatic migration is paused. Keep using Electron or retry when ready.')}</span>}
              {migrationSaved && <span role="status">{T('迁移清单已保存。', 'Migration manifest saved.')}</span>}</div>
            {api.exportMigration && <button type="button" className="gah-update-btn" disabled={working || staged || exportingMigration} onClick={() => {
              setMigrationSaved(false);
              setExportingMigration(true);
              run(api.exportMigration!().then(result => setMigrationSaved(result.saved)).finally(() => setExportingMigration(false)));
            }}>{T('仅导出清单', 'Export manifest only')}</button>}
            <button type="button" className="gah-update-btn" disabled={working || staged || exportingMigration} onClick={() => {
              setExportingMigration(true);
              run(api.prepareMigration!().finally(() => setExportingMigration(false)));
            }}>{s.migrationPaused ? T('重试迁移…', 'Retry migration…') : T('退出并准备迁移…', 'Quit and prepare migration…')}</button>
          </div>}

          <div className="gah-setting-row">
            <div className="gah-setting-text"><strong>{T('自动检查', 'Check automatically')}</strong>
              <span>{T('启动后与每 6 小时在后台检查一次', 'In the background at startup and every 6 hours')}</span></div>
            <label className="gah-switch"><input type="checkbox" checked={!!s.autoCheck}
              onChange={e => run(api.configure({ autoCheck: e.target.checked }).then(() => api.state()).then(setState))} /><span /></label>
          </div>
          <div className="gah-setting-row">
            <div className="gah-setting-text"><strong>{T('下载源', 'Download mirror')}</strong>
              <span>{T('GitHub 访问慢时可换镜像', 'Use a mirror if GitHub is slow')}</span></div>
            <select className="gah-update-select" value={custom ? '__custom' : s.mirror} disabled={working}
              onChange={e => {
                if (e.target.value === '__custom') { setDraft(isPreset ? '' : s.mirror); setEditing(true); return; }
                setEditing(false); setMirrorError('');
                run(api.configure({ mirror: e.target.value }).then(() => api.state()).then(setState));
              }}>
              {s.presets.map(p => <option key={p.value} value={p.value}>{p.label}</option>)}
              <option value="__custom">{isPreset ? T('自定义…', 'Custom…') : T('自定义：', 'Custom: ') + s.mirror}</option>
            </select>
          </div>
          {custom && <div className="gah-setting-row gah-update-mirror">
            <div className="gah-update-mirror-edit">
              <input className="gah-update-input" type="url" spellCheck={false} disabled={working} value={draft}
                placeholder={T('https://mirror.example.com/ 或 https://mirror.example.com/{url}', 'https://mirror.example.com/ or https://mirror.example.com/{url}')}
                onChange={e => { setDraft(e.target.value); setMirrorError(''); }}
                onKeyDown={e => { if (e.key === 'Enter') saveMirror(); else if (e.key === 'Escape' && !isPreset) { setDraft(s.mirror); setMirrorError(''); } }} />
              <button type="button" className="gah-update-btn primary" disabled={working || draft.trim() === s.mirror} onClick={saveMirror}>{T('保存', 'Save')}</button>
              {isPreset && <button type="button" className="gah-update-btn" onClick={() => { setEditing(false); setMirrorError(''); }}>{T('取消', 'Cancel')}</button>}
            </div>
            <span className="gah-update-hint">{T('下载地址会拼在镜像地址后面；包含 {url} 时替换为原始 GitHub 地址。',
              'The GitHub URL is appended to the mirror; if it contains {url}, that placeholder is replaced instead.')}</span>
            {mirrorError && <div className="gah-update-error">{mirrorError}</div>}
          </div>}

          <div className="gah-update-log-head"><strong>{T('更新日志', 'Activity')}</strong><span>{s.log.length}</span></div>
          <div className="gah-update-log" ref={logRef}>
            {s.log.length ? s.log.map((l, i) => <div key={i} className={'gah-update-line ' + l.level}>
              <time>{clock(l.t)}</time><span>{logText(l.msg)}</span></div>) : <div className="gah-update-empty">{T('暂无记录', 'Nothing yet')}</div>}
          </div>
        </>}
      </div>
    </>}
  </section>;
}
