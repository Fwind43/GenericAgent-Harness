import { useState } from 'react';
import { type PluginAPI, useHostMeta, T, SettingsPanel, useOperation, defineReact } from '@gah/sdk';

// GenericAgent updater panel backed by main.py.
type Commit = { sha: string; date: string; title: string };
type Check = { latest: string; behind: number; ahead: number; commits: Commit[] };
type Result = { files: number; kept: string[]; backup?: string | null; deps_changed: string[] };
type Blocked = { code: string; files: string[]; detail: string };
type Status = {
  root: string; kind: 'git' | 'bundle'; current: string; check: Check | null;
  result: Result | null; restart_required: boolean; blocked?: Blocked;
  git: boolean; git_installable: boolean; source: 'github' | 'gh-proxy' | 'custom'; mirror: string;
};

const reason = (b: Blocked) => ({
  busy: T('有任务正在运行，尚未更新。更新不会停止任务，但它之后可能读到新版文件。',
    'A task is running, so nothing was updated yet. Updating will not stop it, but it may then read files from the new version.'),
  changed: T('更新期间这些文件被改动，未更新任何文件，请重试：', 'These files changed during the update, so nothing was updated. Try again:'),
  no_git: T('找不到 git，请先安装。', 'git was not found. Install it first.'),
  conflict: T('这些本地文件与上游冲突，未做任何改动：', 'These local files conflict with upstream; nothing was changed:'),
  syntax: T('合并后这些文件有语法错误：', 'These files would have syntax errors after merging:'),
  diverged: T('本地有上游没有的提交，无法快进更新。', 'This copy has commits that upstream lacks, so it cannot fast-forward.'),
  merging: T('GenericAgent 目录里有未完成的合并或变基，请先处理。', 'Finish the merge or rebase in progress in the GenericAgent folder first.'),
  no_base: T('无法确定当前版本，不能安全更新。', 'The current version is unknown, so it cannot be updated safely.'),
} as Record<string, string>)[b.code] || b.detail || b.code;

function Files({ names }: { names: string[] }) {
  return names.length ? <ul className="gu-files">{names.map(n => <li key={n}><code>{n}</code></li>)}</ul> : null;
}

export function GaUpdatePanel({ api }: { api: PluginAPI }) {
  const { changing } = useHostMeta();
  const { working, run } = useOperation(api, true);
  const [data, setData] = useState<Status | null>(null);
  const [error, setError] = useState('');
  const [draft, setDraft] = useState<string | null>(null); // custom mirror being edited
  const busy = working || changing;
  const unsaved = draft !== null && !(data?.source === 'custom' && draft === data.mirror);
  const load = () => run(async () => { setError(''); setDraft(null); setData(await api.get<Status>('')); }, setError, true);
  const act = (action: 'check' | 'update' | 'install_git' | 'set_source', source?: string, mirror?: string, force?: boolean) =>
    run(async () => { setError(''); setData(await api.post<Status>('', { action, source, mirror, force })); setDraft(null); }, setError, true);
  const check = data?.check, result = data?.result, blocked = data?.blocked;
  const state = !check ? T('尚未检查更新', 'Not checked yet')
    : check.behind ? T(`有 ${check.behind} 个新提交`, `${check.behind} new commits`)
    : T('已是最新', 'Up to date');
  return <SettingsPanel api={api} label={T('GenericAgent 更新', 'GenericAgent update')} icon="download" order={61} className="gu-dialog" onOpen={load}>
    <div className="dialog-head gu-head"><div>
      <h2>{T('GenericAgent 更新', 'GenericAgent update')}</h2>
      <p>{T('未提交的本地修改会合并保留并备份；有冲突时不改动任何文件。',
        'Uncommitted local edits are merged and backed up. A conflict changes nothing.')}</p>
    </div></div>
    <div className="gu-body">
      <div className="gu-row"><b>{state}</b><span className="gu-spacer" />
        <button type="button" className="btn" disabled={busy || unsaved} onClick={() => void act('check')}>{T('检查更新', 'Check')}</button>
        {!!check?.behind && <button type="button" className="btn primary" disabled={busy || unsaved} onClick={() => void act('update')}>{T('更新', 'Update')}</button>}
      </div>
      {data && <dl className="gu-meta">
        <dt>{T('目录', 'Folder')}</dt><dd>{data.root}</dd>
        <dt>{T('当前版本', 'Current')}</dt><dd>{data.current.slice(0, 8) || T('未知', 'Unknown')}</dd>
      </dl>}
      {data && <label className="gu-source"><span>{T('下载源', 'Download from')}</span>
        <select value={draft !== null ? 'custom' : data.source} disabled={busy} onChange={e => {
          if (e.target.value === 'custom') return setDraft(data.mirror);
          setDraft(null);
          void act('set_source', e.target.value);
        }}>
          <option value="github">{T('GitHub（官方）', 'GitHub (official)')}</option>
          <option value="gh-proxy">{T('gh-proxy.com（国内加速）', 'gh-proxy.com (faster in China)')}</option>
          <option value="custom">{T('自定义', 'Custom')}</option>
        </select>
        {(draft !== null || data.source !== 'github') && <small>{T('第三方代理，更新内容会经过它，请确认信任后使用。', 'A third-party proxy: updates pass through it, so use it only if you trust it.')}</small>}
      </label>}
      {data && (draft !== null || data.source === 'custom') && <form className="gu-mirror" onSubmit={e => { e.preventDefault(); void act('set_source', 'custom', draft ?? data.mirror); }}>
        <input type="text" value={draft ?? data.mirror} disabled={busy} spellCheck={false} placeholder="https://mirror.example.com/"
          aria-label={T('镜像地址', 'Mirror address')} onChange={e => setDraft(e.target.value)} />
        <button type="submit" className="btn" disabled={busy || !unsaved || !draft?.trim()}>{T('保存', 'Save')}</button>
        <small>{T('GitHub 地址会拼在镜像地址后面；包含 {url} 时替换为原始 GitHub 地址。',
          'The GitHub URL is appended to the mirror; if it contains {url}, that placeholder is replaced instead.')}</small>
      </form>}
      {data && !data.git && <div className="gu-row gu-git"><span>{data.git_installable
        ? T('未检测到 Git。可安装便携版（下载约 50 MB），只供 GA Harness 使用，不改系统设置。',
          'Git was not found. You can install a portable copy (about 50 MB) for GA Harness only; system settings stay unchanged.')
        : T('未检测到 Git，请用系统的包管理器安装。', 'Git was not found. Install it with your system package manager.')}</span>
        {data.git_installable && <button type="button" className="btn" disabled={busy} onClick={() => void act('install_git')}>{T('安装 Git', 'Install Git')}</button>}
      </div>}
      {error && <p className="gu-error">{error}</p>}
      {blocked && <div className="gu-error"><p>{reason(blocked)}</p><Files names={blocked.files} />
        {blocked.code === 'busy' && <button type="button" className="btn" disabled={busy || unsaved} onClick={() => void act('update', undefined, undefined, true)}>{T('仍然更新', 'Update anyway')}</button>}
      </div>}
      {data?.restart_required && <p className="gu-note">{T('更新已写入，重启 GA Harness 后生效。如有任务在运行，请等它结束再重启。', 'Update installed. Restart GA Harness to use it, after any running task finishes.')}</p>}
      {result && <div className="gu-result">
        <p>{T(`更新了 ${result.files} 个文件。`, `${result.files} files changed upstream.`)}</p>
        {result.kept.length > 0 && <><p>{T('保留了本地修改：', 'Local edits kept:')}</p><Files names={result.kept} /></>}
        {result.backup && <p>{T('备份：', 'Backup: ')}<code>{result.backup}</code></p>}
        {result.deps_changed.length > 0 && <><p>{T('依赖文件有变化，可能需要重新安装依赖：', 'Dependency files changed; you may need to reinstall dependencies:')}</p><Files names={result.deps_changed} /></>}
      </div>}
      {!!check?.commits.length && <ul className="gu-commits">{check.commits.map(c =>
        <li key={c.sha}><code>{c.sha.slice(0, 8)}</code><span>{c.title}</span><time>{c.date.slice(0, 10)}</time></li>)}</ul>}
    </div>
  </SettingsPanel>;
}

defineReact('web-ga-update', GaUpdatePanel);
