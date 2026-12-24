import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { type PluginAPI, PluginSlot, Icon, T, errorText, defineReact, useHostMeta } from '@gah/sdk';

// Right-hand workbench: file tree, file viewer/editor and Git changes for the current chat's
// workspace, backed by /api/p/web-sidebar/{tree,file,search,git,diff}.
// Inspired by omdsh-dev/DSH-better-sidebar (MIT); see NOTICE.md.
type Entry = { name: string; type: 'dir' | 'file'; size: number; mtime?: number; status: string };
type Tree = { root: string; path: string; git: boolean; entries: Entry[]; truncated: boolean };
type SearchHit = { path: string; type: 'dir' | 'file' };
type SearchResult = { files: string[]; entries?: SearchHit[]; truncated: boolean };
type FileData = { path: string; abs: string; kind: 'text' | 'image' | 'video' | 'audio' | 'pdf' | 'office' | 'binary'; convert?: boolean; size: number; mtime: string; text: string; eol: string; bom: boolean; truncated: boolean };
type Saved = { path: string; size: number; mtime: string };
type GitData = { root: string; git: boolean; branch: string; files: { path: string; status: string }[] };
type DiffData = { path: string; diff: string; truncated: boolean };
type BrowsingRoot = { sid: string; root: 'auto' | 'workspace' | 'project'; project_id: string };
type View = { kind: 'file' | 'diff'; path: string; rootKey: string };
type SortMode = 'name' | 'mtime' | 'size';
type LeaveGuard = { current: (() => boolean) | null };

const K_OPEN = 'gah.web-sidebar.open', K_WIDTH = 'gah.web-sidebar.width', K_WRAP = 'gah.web-sidebar.wrap', K_SPLIT = 'gah.web-sidebar.split';
const K_SORT = 'gah.web-sidebar.sort', K_HIDDEN = 'gah.web-sidebar.hidden';
const MIN_W = 260, MAX_W = 960;
const LINE_NUM_LIMIT = 4000;
const load = (key: string) => { try { return localStorage.getItem(key); } catch { return null; } };
const store = (key: string, value: string) => { try { localStorage.setItem(key, value); } catch { /* private mode */ } };
const clampW = (w: number) => Math.round(Math.max(MIN_W, Math.min(MAX_W, Math.max(MIN_W, window.innerWidth - 320), w)));
const clampSplit = (pct: number) => Math.round(Math.max(15, Math.min(70, pct)));
const qs = (args: Record<string, string>) => Object.entries(args).filter(([, v]) => v).map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join('&');
const baseName = (path: string) => path.replace(/\/$/, '').split('/').pop() || path;
const dirName = (path: string) => { const p = path.replace(/\/$/, ''); const i = p.lastIndexOf('/'); return i < 0 ? '' : p.slice(0, i); };
const fmtSize = (n: number) => n >= 1 << 20 ? (n / (1 << 20)).toFixed(1) + ' MB' : n >= 1024 ? (n / 1024).toFixed(1) + ' KB' : n + ' B';
const fmtAge = (mtime?: number) => {
  if (!mtime) return '';
  const diff = Math.max(0, Math.floor(Date.now() / 1000 - mtime));
  if (diff < 60) return T('\u521a\u521a', 'now');
  if (diff < 3600) return Math.floor(diff / 60) + 'm';
  if (diff < 86400) return Math.floor(diff / 3600) + 'h';
  if (diff < 86400 * 30) return Math.floor(diff / 86400) + 'd';
  const d = new Date(mtime * 1000);
  return `${d.getMonth() + 1}/${d.getDate()}`;
};
const ancestors = (path: string) => {
  const parts = path.replace(/\/+$/, '').split('/').filter(Boolean);
  const out: string[] = [];
  for (let i = 0; i < parts.length - 1; i++) out.push(parts.slice(0, i + 1).join('/'));
  return out;
};
const IMG_EXT = /\.(png|jpe?g|gif|webp|bmp|ico|svg|avif)$/i;
const MEDIA_EXT = /\.(mp4|webm|mov|m4v|ogv|mkv|mp3|wav|ogg|oga|m4a|aac|flac|opus)$/i;
const CODE_EXT = /\.(js|mjs|cjs|ts|tsx|jsx|py|go|rs|java|kt|c|h|cc|cpp|hpp|cs|rb|php|sh|bat|cmd|ps1|css|scss|vue|svelte|json|jsonc|toml|ya?ml|xml|sql|swift|lua|ini|cfg|env)$/i;
const OFFICE_EXT = /\.(docx?|dot[xm]|xlsx?|xlt[xm]|pptx?|ppsx|potx|odt|ods|odp|rtf)$/i;
function fileKindOf(name: string): 'image' | 'md' | 'html' | 'code' | 'pdf' | 'office' | 'media' | 'file' {
  if (IMG_EXT.test(name)) return 'image';
  if (isMarkdown(name)) return 'md';
  if (isHtml(name)) return 'html';
  if (/\.pdf$/i.test(name)) return 'pdf';
  if (OFFICE_EXT.test(name)) return 'office';
  if (MEDIA_EXT.test(name)) return 'media';
  if (CODE_EXT.test(name)) return 'code';
  return 'file';
}
function FileGlyph({ name }: { name: string }) {
  const kind = fileKindOf(name);
  return <span className={'gah-sb-ficon k-' + kind} aria-hidden="true">{
    kind === 'image' ? <svg viewBox="0 0 16 16" fill="none"><rect x="2" y="2.5" width="12" height="11" rx="2" stroke="currentColor" strokeWidth="1.3"/><circle cx="6" cy="6.2" r="1.2" fill="currentColor"/><path d="m3 12 3.2-3.2 2.4 2.2 1.7-1.6L13 12" stroke="currentColor" strokeWidth="1.2" strokeLinejoin="round"/></svg>
    : kind === 'code' || kind === 'html' ? <svg viewBox="0 0 16 16" fill="none"><path d="M5.5 4.5 2 8l3.5 3.5M10.5 4.5 14 8l-3.5 3.5" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" strokeLinejoin="round"/></svg>
    : kind === 'media' ? <svg viewBox="0 0 16 16" fill="none"><rect x="2" y="3" width="12" height="10" rx="2" stroke="currentColor" strokeWidth="1.3"/><path d="M6.5 5.8v4.4L10.3 8z" fill="currentColor"/></svg>
    : kind === 'md' || kind === 'pdf' || kind === 'office' ? <svg viewBox="0 0 16 16" fill="none"><path d="M4 1.8h5.5L13 5.3v8.9a.6.6 0 0 1-.6.6H4a.6.6 0 0 1-.6-.6V2.4a.6.6 0 0 1 .6-.6Z" stroke="currentColor" strokeWidth="1.3"/><path d="M5.8 8.2h4.4M5.8 10.8h4.4" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round"/></svg>
    : <svg viewBox="0 0 16 16" fill="none"><path d="M4 1.8h5.5L13 5.3v8.9a.6.6 0 0 1-.6.6H4a.6.6 0 0 1-.6-.6V2.4a.6.6 0 0 1 .6-.6Z" stroke="currentColor" strokeWidth="1.3"/><path d="M9.3 1.8V5.5H13" stroke="currentColor" strokeWidth="1.2"/></svg>
  }</span>;
}
const STATUS: Record<string, string> = { M: 'm', T: 'm', A: 'a', C: 'a', R: 'r', D: 'd', U: 'c', '?': 'u' };
const statusClass = (code: string) => code ? ' st-' + (STATUS[code] || 'm') : '';
const statusTitle = (code: string) => ({
  m: T('\u5df2\u4fee\u6539', 'Modified'), a: T('\u5df2\u6dfb\u52a0', 'Added'), r: T('\u5df2\u91cd\u547d\u540d', 'Renamed'),
  d: T('\u5df2\u5220\u9664', 'Deleted'), c: T('\u51b2\u7a81', 'Conflict'), u: T('\u672a\u8ddf\u8e2a', 'Untracked'),
})[STATUS[code] || 'm'] || '';
// Desktop shells expose a native file menu (Show in folder / Open / Copy path); browsers keep their own menu.
type Desktop = { fileMenu?: (path: string) => Promise<unknown> };
type HostOutput = {
  setMarkdown?: (node: HTMLElement, text: string, streaming?: boolean, opts?: { baseDir?: string }) => void;
  copyText?: (text: string) => Promise<void>;
  copyImage?: (source: HTMLImageElement | string) => Promise<void>;
};
type HostFiles = {
  preview?: (src: string, name?: string, path?: string, kind?: 'image' | 'video') => void;
  previewDoc?: (ref: string, opts?: { source?: boolean; fullscreen?: boolean }) => void;
};
const dirOfAbs = (abs: string) => {
  const clean = abs.replace(/[\\/]+$/, '');
  const idx = Math.max(clean.lastIndexOf('/'), clean.lastIndexOf('\\'));
  if (idx < 0) return '';
  if (idx === 0) return '/';
  if (idx === 2 && /^[A-Za-z]:/.test(clean)) return clean.slice(0, 3);
  return clean.slice(0, idx);
};
const hostOutput = () => (window as unknown as { GAHOutput?: HostOutput }).GAHOutput;
const hostFiles = () => (window as unknown as { GAHFiles?: HostFiles }).GAHFiles;
const desktopApi = () => (window as unknown as { gahDesktop?: Desktop }).gahDesktop;
const absPath = (root: string | undefined, rel: string) => {
  if (!root) return '';
  const sep = root.includes('\\') ? '\\' : '/', sub = rel.replace(/\/+$/, '');
  return sub ? root.replace(/[\\/]+$/, '') + sep + sub.split('/').join(sep) : root;
};
const fileMenu = (event: { preventDefault(): void }, root: string | undefined, rel: string) => {
  const menu = desktopApi()?.fileMenu, abs = absPath(root, rel);
  if (!menu || !abs) return;
  event.preventDefault();
  menu(abs).catch(() => { /* path vanished or shell refused */ });
};
async function copyTextSafe(text: string) {
  const fn = hostOutput()?.copyText;
  if (fn) { await fn(text); return; }
  if (navigator.clipboard?.writeText) { await navigator.clipboard.writeText(text); return; }
  throw new Error('Clipboard unavailable');
}
const isMarkdown = (path: string) => /\.(md|markdown|mdx)$/i.test(path);
const isHtml = (path: string) => /\.html?$/i.test(path);

function Badge({ code }: { code: string }) {
  return code ? <span className={'gah-sb-badge' + statusClass(code)} title={statusTitle(code)}>{code === '?' ? 'U' : code}</span> : null;
}

function Files({ api, root, tick, active, revealDir, onOpen, onPopout, onMutated }: {
  api: PluginAPI; root: BrowsingRoot; tick: number; active: string; revealDir: { path: string; seq: number } | null;
  onOpen: (path: string) => void;
  onPopout: (abs: string, rel: string) => void;
  onMutated: (change: { kind: 'create'; path: string; type: 'file' | 'dir' } | { kind: 'rename'; from: string; to: string } | { kind: 'delete'; path: string }) => void;
}) {
  const [dirs, setDirs] = useState<Record<string, Tree>>({});
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const [selectedDir, setSelectedDir] = useState('');
  const [error, setError] = useState('');
  const [query, setQuery] = useState('');
  const [found, setFound] = useState<SearchResult | null>(null);
  const [sort, setSort] = useState<SortMode>(() => {
    const saved = load(K_SORT);
    return saved === 'mtime' || saved === 'size' ? saved : 'name';
  });
  const [showHidden, setShowHidden] = useState(() => load(K_HIDDEN) !== '0');
  const [creating, setCreating] = useState<{ parent: string; kind: 'file' | 'dir'; name: string } | null>(null);
  const [renaming, setRenaming] = useState<{ path: string; type: 'file' | 'dir'; name: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [copiedKey, setCopiedKey] = useState('');
  const copyTimer = useRef<number | null>(null);
  const live = useRef<BrowsingRoot | null>(root), opened = useRef(expanded);
  opened.current = expanded;
  useEffect(() => { live.current = root; return () => { live.current = null; }; }, [root]);
  useEffect(() => () => { if (copyTimer.current !== null) window.clearTimeout(copyTimer.current); }, []);
  useEffect(() => { store(K_SORT, sort); }, [sort]);
  useEffect(() => { store(K_HIDDEN, showHidden ? '1' : '0'); }, [showHidden]);

  const fetchDir = useCallback((path: string) => api.get<Tree>('tree?' + qs({ ...root, path })).then(tree => {
    if (live.current === root) setDirs(prev => ({ ...prev, [path]: tree }));
  }), [api, root]);

  // The parent keys the tree by browsing root; refresh only reloads expanded directories.
  useEffect(() => {
    setError('');
    fetchDir('').catch(e => { if (live.current === root) { setDirs({}); setError(errorText(e)); } });
    opened.current.forEach(path => {
      fetchDir(path).catch(() => {
        if (live.current === root) setExpanded(prev => { const next = new Set(prev); next.delete(path); return next; });
      });
    });
  }, [fetchDir, root, tick]);

  const revealAncestors = useCallback((targetPath: string, includeSelf = false) => {
    const clean = targetPath.replace(/\/+$/, '');
    if (!clean) return;
    const needed = includeSelf ? [...ancestors(clean), clean] : ancestors(clean);
    if (!needed.length) return;
    setExpanded(prev => {
      const next = new Set(prev);
      for (const dir of needed) next.add(dir);
      return next;
    });
    needed.forEach(dir => { fetchDir(dir).catch(() => {}); });
  }, [fetchDir]);

  // Auto-reveal the active file's parent folders in the tree.
  useEffect(() => { if (active) revealAncestors(active, false); }, [active, revealAncestors]);
  useEffect(() => {
    if (!revealDir?.path) return;
    const clean = revealDir.path.replace(/\/+$/, '');
    setQuery(''); setFound(null); setSelectedDir(clean);
    revealAncestors(clean, true);
  }, [revealDir, revealAncestors]);

  useEffect(() => {
    const text = query.trim();
    if (!text) { setFound(null); return; }
    let stale = false;
    const timer = window.setTimeout(() => {
      api.get<SearchResult>('search?' + qs({ ...root, q: text }))
        .then(result => { if (!stale) setFound(result); })
        .catch(e => { if (!stale) { setFound({ files: [], entries: [], truncated: false }); setError(errorText(e)); } });
    }, 220);
    return () => { stale = true; window.clearTimeout(timer); };
  }, [api, root, query, tick]);

  const flashCopy = (key: string) => {
    setCopiedKey(key);
    if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
    copyTimer.current = window.setTimeout(() => setCopiedKey(''), 1500);
  };
  const copyAbs = (key: string, abs: string) => {
    if (!abs) return;
    void copyTextSafe(abs).then(() => flashCopy(key)).catch(() => {});
  };
  const toggle = (path: string) => {
    setSelectedDir(path);
    const next = new Set(expanded);
    if (next.has(path)) next.delete(path);
    else { next.add(path); fetchDir(path).catch(e => setError(errorText(e))); }
    setExpanded(next);
  };
  const collapseAll = () => { setExpanded(new Set()); setSelectedDir(''); };
  const cycleSort = () => setSort(prev => prev === 'name' ? 'mtime' : prev === 'mtime' ? 'size' : 'name');

  const startCreate = (parent: string, kind: 'file' | 'dir') => {
    setError(''); setRenaming(null); setQuery(''); setFound(null);
    if (parent) revealAncestors(parent, true);
    setCreating({ parent, kind, name: '' });
  };
  const commitCreate = async () => {
    if (!creating || busy) return;
    const name = creating.name.trim().replace(/^\/+|\/+$/g, '');
    if (!name) { setCreating(null); return; }
    const target = creating.parent ? `${creating.parent}/${name}` : name;
    setBusy(true); setError('');
    try {
      await api.post('create', { ...root, path: target, type: creating.kind });
      const parent = creating.parent, kind = creating.kind;
      setCreating(null);
      await fetchDir(parent);
      if (parent) fetchDir('').catch(() => {});
      onMutated({ kind: 'create', path: target, type: kind });
      if (kind === 'file') onOpen(target);
      else revealAncestors(target, true);
    } catch (e) { setError(errorText(e)); }
    finally { setBusy(false); }
  };
  const startRename = (path: string, type: 'file' | 'dir') => {
    setError(''); setCreating(null);
    setRenaming({ path, type, name: baseName(path) });
  };
  const commitRename = async () => {
    if (!renaming || busy) return;
    const nextName = renaming.name.trim();
    const oldName = baseName(renaming.path);
    if (!nextName || nextName === oldName || nextName.includes('/') || nextName.includes('\\')) {
      setRenaming(null); return;
    }
    const parent = dirName(renaming.path);
    const target = parent ? `${parent}/${nextName}` : nextName;
    setBusy(true); setError('');
    try {
      await api.post('rename', { ...root, path: renaming.path, target });
      const from = renaming.path, wasDir = renaming.type === 'dir';
      setRenaming(null);
      if (wasDir) {
        setExpanded(prev => {
          const next = new Set<string>();
          prev.forEach(p => {
            if (p === from) next.add(target);
            else if (p.startsWith(from + '/')) next.add(target + p.slice(from.length));
            else next.add(p);
          });
          return next;
        });
        if (selectedDir === from) setSelectedDir(target);
      }
      await fetchDir(parent);
      if (parent) fetchDir('').catch(() => {});
      onMutated({ kind: 'rename', from, to: target });
    } catch (e) { setError(errorText(e)); }
    finally { setBusy(false); }
  };
  const removeEntry = async (path: string, type: 'file' | 'dir') => {
    if (busy) return;
    const msg = type === 'dir'
      ? T(`\u786e\u5b9a\u5220\u9664\u6587\u4ef6\u5939\u300c${path}\u300d\u53ca\u5176\u5168\u90e8\u5185\u5bb9\uff1f\u6b64\u64cd\u4f5c\u4e0d\u53ef\u64a4\u9500\u3002`, `Delete folder "${path}" and all its contents? This cannot be undone.`)
      : T(`\u786e\u5b9a\u5220\u9664\u6587\u4ef6\u300c${path}\u300d\uff1f\u6b64\u64cd\u4f5c\u4e0d\u53ef\u64a4\u9500\u3002`, `Delete file "${path}"? This cannot be undone.`);
    if (!window.confirm(msg)) return;
    setBusy(true); setError('');
    try {
      await api.post('delete', { ...root, path });
      const parent = dirName(path);
      if (type === 'dir') {
        setExpanded(prev => {
          const next = new Set<string>();
          prev.forEach(p => { if (p !== path && !p.startsWith(path + '/')) next.add(p); });
          return next;
        });
        if (selectedDir === path || selectedDir.startsWith(path + '/')) setSelectedDir(parent);
      }
      await fetchDir(parent);
      if (parent) fetchDir('').catch(() => {});
      onMutated({ kind: 'delete', path });
    } catch (e) { setError(errorText(e)); }
    finally { setBusy(false); }
  };

  const sortEntries = (list: Entry[]) => {
    const visible = showHidden ? list : list.filter(e => !e.name.startsWith('.'));
    return visible.slice().sort((a, b) => {
      if (a.type !== b.type) return a.type === 'dir' ? -1 : 1;
      if (sort === 'mtime') return (b.mtime || 0) - (a.mtime || 0) || a.name.localeCompare(b.name);
      if (sort === 'size') return (b.size || 0) - (a.size || 0) || a.name.localeCompare(b.name);
      return a.name.toLowerCase().localeCompare(b.name.toLowerCase());
    });
  };

  const renderCreateRow = (parent: string, depth: number) => {
    if (!creating || creating.parent !== parent) return null;
    return <div key="__create__" className="gah-sb-inline" style={{ paddingLeft: 8 + depth * 14 }}>
      <span className="gah-sb-twist" />
      {creating.kind === 'dir' ? <Icon name="folder-plus" /> : <FileGlyph name={creating.name || 'file.txt'} />}
      <input type="text" className="gah-sb-input" autoFocus disabled={busy} value={creating.name}
        placeholder={creating.kind === 'dir' ? T('\u65b0\u6587\u4ef6\u5939\u540d\u2026', 'New folder name…') : T('\u65b0\u6587\u4ef6\u540d\u2026', 'New file name…')}
        aria-label={creating.kind === 'dir' ? T('\u65b0\u5efa\u6587\u4ef6\u5939', 'New folder') : T('\u65b0\u5efa\u6587\u4ef6', 'New file')}
        onChange={e => setCreating({ ...creating, name: e.target.value })}
        onKeyDown={e => {
          if (e.key === 'Enter') { e.preventDefault(); void commitCreate(); }
          else if (e.key === 'Escape') { e.preventDefault(); setCreating(null); }
        }}
        onBlur={() => { if (!busy) setCreating(null); }} />
    </div>;
  };

  const rows = (path: string, depth: number): ReactNode[] => {
    const tree = dirs[path];
    if (!tree) return [<div key={path + '/…'} className="gah-sb-note" style={{ paddingLeft: 12 + depth * 14 }}>{T('\u52a0\u8f7d\u4e2d\u2026', 'Loading…')}</div>];
    const out: ReactNode[] = [];
    const createNode = renderCreateRow(path, depth);
    if (createNode) out.push(createNode);
    const items = sortEntries(tree.entries);
    for (const entry of items) {
      const full = path ? `${path}/${entry.name}` : entry.name;
      const isDir = entry.type === 'dir', isOpen = isDir && expanded.has(full);
      const isRenaming = renaming?.path === full;
      const abs = absPath(tree.root, full);
      const subMeta = !isDir ? (sort === 'mtime' ? fmtAge(entry.mtime) : sort === 'size' ? fmtSize(entry.size) : '') : (sort === 'mtime' ? fmtAge(entry.mtime) : '');
      if (isRenaming) {
        out.push(<div key={full} className="gah-sb-inline" style={{ paddingLeft: 8 + depth * 14 }}>
          <span className="gah-sb-twist">{isDir ? '\u203a' : ''}</span>
          {isDir ? <Icon name={isOpen ? 'folder-open' : 'folder'} /> : <FileGlyph name={renaming.name || entry.name} />}
          <input type="text" className="gah-sb-input" autoFocus disabled={busy} value={renaming.name}
            aria-label={T('\u91cd\u547d\u540d', 'Rename')}
            ref={el => {
              if (!el || el.dataset.sel) return;
              el.dataset.sel = '1';
              const dot = !isDir ? el.value.lastIndexOf('.') : -1;
              el.setSelectionRange(0, dot > 0 ? dot : el.value.length);
            }}
            onChange={e => setRenaming({ ...renaming, name: e.target.value })}
            onKeyDown={e => {
              if (e.key === 'Enter') { e.preventDefault(); void commitRename(); }
              else if (e.key === 'Escape') { e.preventDefault(); setRenaming(null); }
            }}
            onBlur={() => { if (!busy) setRenaming(null); }} />
        </div>);
      } else {
        out.push(<div key={full} className={'gah-sb-item' + (!isDir && full === active ? ' on' : isDir && full === selectedDir ? ' sel' : '')}>
          <button type="button" title={full}
            className={'gah-sb-row' + statusClass(entry.status) + (!isDir && full === active ? ' on' : '')}
            style={{ paddingLeft: 8 + depth * 14 }} aria-expanded={isDir ? isOpen : undefined}
            onClick={() => isDir ? toggle(full) : (setSelectedDir(dirName(full)), onOpen(full))}
            onDoubleClick={() => { if (!isDir) onPopout(abs, full); }}
            onContextMenu={event => fileMenu(event, tree.root, full)}>
            <span className={'gah-sb-twist' + (isOpen ? ' open' : '')}>{isDir ? '\u203a' : ''}</span>
            {isDir ? <Icon name={isOpen ? 'folder-open' : 'folder'} /> : <FileGlyph name={entry.name} />}
            <span className="name">{entry.name}</span>
            {subMeta ? <span className="sub">{subMeta}</span> : null}
            <Badge code={entry.status} />
          </button>
          <span className="gah-sb-acts">
            {isDir ? <>
              <button type="button" className="gah-sb-act" aria-label={T('\u65b0\u5efa\u6587\u4ef6', 'New file')} title={T('\u5728\u6b64\u76ee\u5f55\u65b0\u5efa\u6587\u4ef6', 'New file here')}
                onClick={e => { e.stopPropagation(); startCreate(full, 'file'); }}><Icon name="plus" /></button>
              <button type="button" className="gah-sb-act" aria-label={T('\u65b0\u5efa\u6587\u4ef6\u5939', 'New folder')} title={T('\u5728\u6b64\u76ee\u5f55\u65b0\u5efa\u6587\u4ef6\u5939', 'New folder here')}
                onClick={e => { e.stopPropagation(); startCreate(full, 'dir'); }}><Icon name="folder-plus" /></button>
            </> : <button type="button" className={'gah-sb-act' + (copiedKey === full ? ' on' : '')}
              aria-label={T('\u590d\u5236\u8def\u5f84', 'Copy path')} title={copiedKey === full ? T('\u5df2\u590d\u5236\u8def\u5f84', 'Path copied') : T('\u590d\u5236\u8def\u5f84', 'Copy path')}
              onClick={e => { e.stopPropagation(); copyAbs(full, abs); }}><Icon name={copiedKey === full ? 'check' : 'copy'} /></button>}
            <button type="button" className="gah-sb-act" aria-label={T('\u91cd\u547d\u540d', 'Rename')} title={T('\u91cd\u547d\u540d', 'Rename')}
              onClick={e => { e.stopPropagation(); startRename(full, entry.type); }}><Icon name="pencil" /></button>
            <button type="button" className="gah-sb-act danger" aria-label={T('\u5220\u9664', 'Delete')} title={T('\u5220\u9664', 'Delete')}
              onClick={e => { e.stopPropagation(); void removeEntry(full, entry.type); }}><Icon name="trash" /></button>
          </span>
        </div>);
      }
      if (isOpen) out.push(...rows(full, depth + 1));
    }
    if (tree.truncated) out.push(<div key={path + '/+'} className="gah-sb-note" style={{ paddingLeft: 12 + depth * 14 }}>{T('\u76ee\u5f55\u8fc7\u5927\uff0c\u4ec5\u663e\u793a\u524d 2000 \u9879', 'Large directory: first 2000 entries shown')}</div>);
    if (!items.length && !createNode) out.push(<div key={path + '/0'} className="gah-sb-note" style={{ paddingLeft: 12 + depth * 14 }}>{T('\u7a7a\u76ee\u5f55', 'Empty')}</div>);
    return out;
  };

  const tree = dirs[''];
  const hits: SearchHit[] = found ? (found.entries || found.files.map(p => ({ path: p, type: 'file' as const }))) : [];
  const sortLabel = sort === 'mtime' ? T('\u65f6\u95f4', 'Time') : sort === 'size' ? T('\u5927\u5c0f', 'Size') : T('\u540d\u79f0', 'Name');
  const sortTip = sort === 'mtime' ? T('\u6392\u5e8f\uff1a\u6700\u8fd1\u4fee\u6539\uff08\u70b9\u51fb\u5207\u6362\uff09', 'Sort: newest modified (click to cycle)')
    : sort === 'size' ? T('\u6392\u5e8f\uff1a\u6587\u4ef6\u5927\u5c0f\uff08\u70b9\u51fb\u5207\u6362\uff09', 'Sort: largest first (click to cycle)')
    : T('\u6392\u5e8f\uff1a\u540d\u79f0\uff08\u70b9\u51fb\u5207\u6362\uff09', 'Sort: name A-Z (click to cycle)');
  const targetDir = selectedDir && dirs[selectedDir] ? selectedDir : '';

  return <div className="gah-sb-pane">
    <div className="gah-sb-search">
      <input type="search" value={query} placeholder={T('\u641c\u7d22\u6587\u4ef6\u6216\u76ee\u5f55\u2026', 'Search files or folders…')}
        aria-label={T('\u641c\u7d22\u6587\u4ef6', 'Search files')}
        onChange={event => setQuery(event.target.value)}
        onKeyDown={event => { if (event.key === 'Escape' && query) { event.stopPropagation(); setQuery(''); setFound(null); } }} />
      {found ? <span className="gah-sb-hits">{hits.length}{found.truncated ? '+' : ''}</span> : null}
      {query ? <button type="button" className="gah-sb-clear" aria-label={T('\u6e05\u7a7a\u641c\u7d22', 'Clear search')}
        onClick={() => { setQuery(''); setFound(null); }}>{'\u00d7'}</button> : null}
    </div>
    <div className="gah-sb-tools">
      {tree ? <button type="button" className={'gah-sb-root-btn' + (copiedKey === '__root__' ? ' copied' : '')}
        title={copiedKey === '__root__' ? T('\u5df2\u590d\u5236\u76ee\u5f55\u8def\u5f84', 'Root path copied') : tree.root + ' \u00b7 ' + T('\u70b9\u51fb\u590d\u5236\u8def\u5f84', 'Click to copy path')}
        onClick={() => copyAbs('__root__', tree.root)}
        onContextMenu={event => fileMenu(event, tree.root, '')}>{tree.root}</button> : <span className="spacer" />}
      <button type="button" className="gah-sb-tbtn gah-sb-new-file"
        aria-label={T('\u65b0\u5efa\u6587\u4ef6', 'New file')}
        title={targetDir ? T(`\u5728 ${targetDir} \u65b0\u5efa\u6587\u4ef6`, `New file in ${targetDir}`) : T('\u65b0\u5efa\u6587\u4ef6', 'New file')}
        onClick={() => startCreate(targetDir, 'file')}><Icon name="plus" /></button>
      <button type="button" className="gah-sb-tbtn gah-sb-new-dir"
        aria-label={T('\u65b0\u5efa\u6587\u4ef6\u5939', 'New folder')}
        title={targetDir ? T(`\u5728 ${targetDir} \u65b0\u5efa\u6587\u4ef6\u5939`, `New folder in ${targetDir}`) : T('\u65b0\u5efa\u6587\u4ef6\u5939', 'New folder')}
        onClick={() => startCreate(targetDir, 'dir')}><Icon name="folder-plus" /></button>
      <button type="button" className={'gah-sb-tbtn text gah-sb-sort' + (sort !== 'name' ? ' on' : '')}
        title={sortTip} onClick={cycleSort}>{sortLabel}</button>
      <button type="button" className={'gah-sb-tbtn text gah-sb-hidden' + (showHidden ? ' on' : '')}
        aria-pressed={showHidden} title={showHidden ? T('\u5df2\u663e\u793a\u9690\u85cf\u6587\u4ef6 (.*)', 'Showing hidden files (.*)') : T('\u5df2\u9690\u85cf . \u5f00\u5934\u6587\u4ef6', 'Hidden dotfiles filtered')}
        onClick={() => setShowHidden(v => !v)}>.*</button>
      <button type="button" className="gah-sb-tbtn text gah-sb-collapse" disabled={expanded.size === 0}
        aria-label={T('\u5168\u90e8\u6536\u8d77', 'Collapse all folders')} title={T('\u5168\u90e8\u6536\u8d77', 'Collapse all folders')}
        onClick={collapseAll}>{'\u229f'}</button>
    </div>
    {error ? <div className="gah-sb-error">{error}</div> : null}
    <div className="gah-sb-list">
      {found ? <>
        {hits.map(hit => {
          const isDir = hit.type === 'dir';
          return <div key={hit.path} className={'gah-sb-item' + (!isDir && hit.path === active ? ' on' : '')}>
            <button type="button" title={hit.path} className={'gah-sb-row hit' + (!isDir && hit.path === active ? ' on' : '')}
              onClick={() => {
                if (isDir) { setQuery(''); setFound(null); setSelectedDir(hit.path); revealAncestors(hit.path, true); }
                else { onOpen(hit.path); revealAncestors(hit.path, false); }
              }}
              onDoubleClick={() => { if (!isDir && tree) onPopout(absPath(tree.root, hit.path), hit.path); }}
              onContextMenu={event => fileMenu(event, tree?.root, hit.path)}>
              {isDir ? <Icon name="folder" /> : <FileGlyph name={baseName(hit.path)} />}
              <span className="name">{baseName(hit.path)}</span><span className="dir">{dirName(hit.path)}</span>
            </button>
            {tree ? <span className="gah-sb-acts">
              <button type="button" className={'gah-sb-act' + (copiedKey === hit.path ? ' on' : '')}
                aria-label={T('\u590d\u5236\u8def\u5f84', 'Copy path')} title={T('\u590d\u5236\u8def\u5f84', 'Copy path')}
                onClick={e => { e.stopPropagation(); copyAbs(hit.path, absPath(tree.root, hit.path)); }}><Icon name={copiedKey === hit.path ? 'check' : 'copy'} /></button>
            </span> : null}
          </div>;
        })}
        {!hits.length ? <div className="gah-sb-note">{T('\u6ca1\u6709\u5339\u914d\u7684\u6587\u4ef6', 'No matching files')}</div> : null}
        {found.truncated ? <div className="gah-sb-note">{T('\u7ed3\u679c\u5df2\u622a\u65ad\uff0c\u8bf7\u7f29\u5c0f\u8303\u56f4', 'Results truncated; refine the search')}</div> : null}
      </> : error && !tree ? null : rows('', 0)}
    </div>
  </div>;
}

function Changes({ api, root, tick, active, onOpen, onOpenFile, onOpenDir }: {
  api: PluginAPI; root: BrowsingRoot; tick: number; active: string;
  onOpen: (path: string) => void; onOpenFile: (path: string) => void; onOpenDir: (path: string) => void;
}) {
  const [data, setData] = useState<GitData | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let stale = false;
    setError('');
    api.get<GitData>('git?' + qs(root)).then(result => { if (!stale) setData(result); })
      .catch(e => { if (!stale) { setData(null); setError(errorText(e)); } });
    return () => { stale = true; };
  }, [api, root, tick]);
  return <div className="gah-sb-pane">
    {data?.git ? <div className="gah-sb-root"><b>{data.branch || 'HEAD'}</b> · {T(`${data.files.length} \u5904\u53d8\u66f4`, `${data.files.length} changed`)}</div> : null}
    {error ? <div className="gah-sb-error">{error}</div> : null}
    <div className="gah-sb-list">
      {data && !data.git ? <div className="gah-sb-note">{T('\u5f53\u524d\u5de5\u4f5c\u533a\u4e0d\u662f Git \u4ed3\u5e93', 'This workspace is not a Git repository')}</div> : null}
      {data?.git && !data.files.length ? <div className="gah-sb-note">{T('\u5de5\u4f5c\u533a\u5e72\u51c0\uff0c\u6ca1\u6709\u53d8\u66f4', 'Working tree clean')}</div> : null}
      {data?.files.map(file => {
        const isDir = file.path.endsWith('/');
        return <div key={file.path} className={'gah-sb-item' + (file.path === active ? ' on' : '')}>
          <button type="button" title={file.path}
            className={'gah-sb-row hit' + statusClass(file.status) + (file.path === active ? ' on' : '')}
            onClick={() => isDir ? onOpenDir(file.path.replace(/\/+$/, '')) : onOpen(file.path)}
            onContextMenu={event => fileMenu(event, data?.root, file.path)}>
            {isDir ? <Icon name="folder" /> : <FileGlyph name={baseName(file.path)} />}
            <span className="name">{baseName(file.path) + (isDir ? '/' : '')}</span><span className="dir">{dirName(file.path)}</span><Badge code={file.status} />
          </button>
          {!isDir && file.status !== 'D' ? <span className="gah-sb-acts">
            <button type="button" className="gah-sb-act" aria-label={T('\u67e5\u770b\u6587\u4ef6', 'View file')} title={T('\u67e5\u770b / \u7f16\u8f91\u6587\u4ef6', 'View / edit file')}
              onClick={e => { e.stopPropagation(); onOpenFile(file.path); }}><Icon name="pen" /></button>
          </span> : null}
        </div>;
      })}
    </div>
  </div>;
}

function Markdown({ text, baseDir }: { text: string; baseDir?: string }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const node = ref.current;
    if (!node) return;
    const output = hostOutput();
    if (output?.setMarkdown) output.setMarkdown(node, text, false, baseDir ? { baseDir } : undefined);
    else node.textContent = text;
  }, [text, baseDir]);
  return <div ref={ref} className="gah-sb-md md" />;
}

const OOXML = /\.(docx|docm|dotx|dotm|xlsx|xlsm|xltx|xltm|pptx|pptm|ppsx|potx)$/i;
// Opaque-origin sandbox: page scripts run but cannot reach the host page or its API.
const PAGE_SANDBOX = 'allow-scripts allow-forms allow-modals allow-popups allow-downloads';

// HTML preview served from /api/site/<cap>/ so relative scripts, styles and images resolve;
// falls back to srcdoc (no relative resources) when the host cannot serve sites.
function HtmlPreview({ api, root, data, reloadKey, onSiteUrl }: {
  api: PluginAPI; root: BrowsingRoot; data: FileData; reloadKey: number; onSiteUrl?: (url: string) => void;
}) {
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let stale = false;
    setUrl(null); setFailed(false); onSiteUrl?.('');
    api.get<{ url: string }>('site?' + qs({ ...root, path: data.path }))
      .then(result => { if (!stale) { setUrl(result.url); onSiteUrl?.(result.url); } })
      .catch(() => { if (!stale) { setFailed(true); onSiteUrl?.(''); } });
    return () => { stale = true; };
  }, [api, root, data.path, data.mtime, onSiteUrl]);
  if (failed) return <iframe key={reloadKey} className="gah-sb-frame" sandbox={PAGE_SANDBOX} srcDoc={data.text} title={baseName(data.path)} />;
  if (!url) return <div className="gah-sb-note">{T('\u52a0\u8f7d\u4e2d\u2026', 'Loading…')}</div>;
  const src = reloadKey ? url + (url.includes('?') ? '&' : '?') + '_r=' + reloadKey : url;
  return <iframe key={data.mtime + ':' + reloadKey} className="gah-sb-frame" sandbox={PAGE_SANDBOX} src={src} title={baseName(data.path)} />;
}

type OfficeData = { kind: 'html'; html: string } | { kind: 'pdf'; abs: string };

// Office documents: OOXML is rendered to static HTML by the backend (no scripts allowed in the
// frame); with LibreOffice installed any supported format can also be converted to PDF.
function OfficeView({ api, root, data, pdf }: { api: PluginAPI; root: BrowsingRoot; data: FileData; pdf: boolean }) {
  const [out, setOut] = useState<OfficeData | null>(null);
  const [error, setError] = useState('');
  const native = OOXML.test(data.path);
  const wantPdf = pdf || !native;
  useEffect(() => {
    let stale = false;
    setOut(null); setError('');
    if (wantPdf && !data.convert) return;
    api.get<OfficeData>('office?' + qs({ ...root, path: data.path, mode: wantPdf ? 'pdf' : 'html' }))
      .then(result => { if (!stale) setOut(result); })
      .catch(e => { if (!stale) setError(errorText(e)); });
    return () => { stale = true; };
  }, [api, root, data.path, data.mtime, data.convert, wantPdf]);
  if (wantPdf && !data.convert) return <div className="gah-sb-note">{T('\u9884\u89c8\u6b64\u683c\u5f0f\u9700\u8981\u5b89\u88c5 LibreOffice', 'Previewing this format requires LibreOffice')}</div>;
  if (error) return <div className="gah-sb-error">{error}</div>;
  if (!out) return <div className="gah-sb-note">{wantPdf ? T('\u6b63\u5728\u8f6c\u6362\u4e3a PDF\u2026', 'Converting to PDF…') : T('\u52a0\u8f7d\u4e2d\u2026', 'Loading…')}</div>;
  return out.kind === 'pdf'
    ? <iframe key={out.abs} className="gah-sb-frame" src={api.fileURL(out.abs)} title={baseName(data.path)} />
    : <iframe className="gah-sb-frame" sandbox="" srcDoc={out.html} title={baseName(data.path)} />;
}

function CodeView({ text, wrap }: { text: string; wrap: boolean }) {
  const lines = useMemo(() => {
    const normalized = text.endsWith('\n') ? text.slice(0, -1) : text;
    return normalized ? normalized.split('\n') : [''];
  }, [text]);
  if (lines.length > LINE_NUM_LIMIT) {
    return <pre className={'gah-sb-code' + (wrap ? ' gah-sb-wrap' : '')}>{text}</pre>;
  }
  return <div className={'gah-sb-code-scroll' + (wrap ? ' gah-sb-wrap' : '')}>
    <table className="gah-sb-code-tbl"><tbody>
      {lines.map((line, i) => <tr key={i}><td className="ln" data-n={i + 1} /><td className="tx">{line || '\n'}</td></tr>)}
    </tbody></table>
  </div>;
}

function FileView({ api, root, path, tick, leaveGuard, expanded, onToggleExpand, onClose }: {
  api: PluginAPI; root: BrowsingRoot; path: string; tick: number; leaveGuard: LeaveGuard;
  expanded: boolean; onToggleExpand: () => void; onClose: () => void;
}) {
  const [data, setData] = useState<FileData | null>(null);
  const [error, setError] = useState('');
  const [draft, setDraft] = useState<string | null>(null);   // non-null while editing
  const [saving, setSaving] = useState(false);
  const [raw, setRaw] = useState(false);
  const [asPdf, setAsPdf] = useState(false);
  const [wrap, setWrap] = useState(() => load(K_WRAP) !== '0');
  const [imgDims, setImgDims] = useState<{ w: number; h: number } | null>(null);
  const [copied, setCopied] = useState<'' | 'content' | 'image' | 'path'>('');
  const [htmlSiteUrl, setHtmlSiteUrl] = useState('');
  const [htmlReload, setHtmlReload] = useState(0);
  const imgRef = useRef<HTMLImageElement>(null);
  const copyTimer = useRef<number | null>(null);
  const editing = useRef(false);
  editing.current = draft !== null;
  const dirty = draft !== null && data !== null && draft !== data.text;
  const canLeave = useCallback(() => !saving && (!dirty || window.confirm(T('\u653e\u5f03\u672a\u4fdd\u5b58\u7684\u4fee\u6539\uff1f', 'Discard unsaved changes?'))), [dirty, saving]);

  useEffect(() => {
    leaveGuard.current = canLeave;
    return () => { if (leaveGuard.current === canLeave) leaveGuard.current = null; };
  }, [leaveGuard, canLeave]);
  useEffect(() => () => { if (copyTimer.current !== null) window.clearTimeout(copyTimer.current); }, []);
  useEffect(() => { store(K_WRAP, wrap ? '1' : '0'); }, [wrap]);
  useEffect(() => { setData(null); setDraft(null); setRaw(false); setAsPdf(false); setImgDims(null); setCopied(''); setHtmlSiteUrl(''); setHtmlReload(0); }, [root, path]);
  useEffect(() => {
    if (editing.current) return;   // never replace text under the user's cursor
    let stale = false;
    setError('');
    api.get<FileData>('file?' + qs({ ...root, path })).then(result => { if (!stale && !editing.current) setData(result); })
      .catch(e => { if (!stale) setError(errorText(e)); });
    return () => { stale = true; };
  }, [api, root, path, tick]);

  const flashCopied = (kind: 'content' | 'image' | 'path') => {
    setCopied(kind);
    if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
    copyTimer.current = window.setTimeout(() => setCopied(''), 1800);
  };
  const copyFileContent = async () => {
    if (!data || data.kind !== 'text') return;
    try { await copyTextSafe(data.text); flashCopied('content'); } catch { /* clipboard denied */ }
  };
  const copyImageFile = async () => {
    const fn = hostOutput()?.copyImage;
    if (!fn || !data || data.kind !== 'image') return;
    try {
      await fn(imgRef.current && imgRef.current.complete && imgRef.current.naturalWidth ? imgRef.current : api.fileURL(data.abs));
      flashCopied('image');
    } catch { /* clipboard denied */ }
  };
  const copyFilePath = async () => {
    if (!data?.abs) return;
    try { await copyTextSafe(data.abs); flashCopied('path'); } catch { /* clipboard denied */ }
  };
  const openLightbox = () => {
    if (!data || data.kind !== 'image') return;
    hostFiles()?.preview?.(api.fileURL(data.abs), baseName(path), data.abs, 'image');
  };
  const openDocPopout = () => {
    if (!data || !(isHtml(path) || isMarkdown(path))) return;
    hostFiles()?.previewDoc?.(data.abs, { source: raw });
  };
  const openDesktopMenu = () => {
    const menu = desktopApi()?.fileMenu;
    if (!menu || !data?.abs) return;
    menu(data.abs).catch(() => { /* path vanished or shell refused */ });
  };

  const save = () => {
    if (!data || draft === null || saving) return;
    setSaving(true); setError('');
    api.post<Saved>('file', { ...root, path, text: draft, mtime: data.mtime, eol: data.eol, bom: data.bom })
      .then(result => { setData({ ...data, text: draft, mtime: result.mtime, size: result.size }); setDraft(null); })
      .catch(e => setError(errorText(e)))
      .finally(() => setSaving(false));
  };
  const leave = (then: () => void) => { if (canLeave()) then(); };
  const markdown = isMarkdown(path) && !raw;
  const html = isHtml(path) && !raw;
  const media = data ? api.fileURL(data.abs) : '';
  const downloadHref = data ? api.fileURL(data.abs, { download: true }) : '';
  const editable = data?.kind === 'text' && !data.truncated;
  const hasDesktopMenu = Boolean(desktopApi()?.fileMenu);
  const lineCount = useMemo(() => {
    if (!data || data.kind !== 'text') return 0;
    const body = data.text.endsWith('\n') ? data.text.slice(0, -1) : data.text;
    return body ? body.split('\n').length : 0;
  }, [data]);
  const metaText = data
    ? data.kind === 'image' && imgDims ? `${imgDims.w}\u00d7${imgDims.h} \u00b7 ${fmtSize(data.size)}`
    : data.kind === 'text' && lineCount ? `${T(`${lineCount} \u884c`, `${lineCount} lines`)} \u00b7 ${fmtSize(data.size)}`
    : fmtSize(data.size)
    : '';

  return <div className="gah-sb-view">
    <div className="gah-sb-vhead">
      <button type="button" className={'gah-sb-vname' + (copied === 'path' ? ' copied' : '')}
        title={copied === 'path' ? T('\u5df2\u590d\u5236\u8def\u5f84', 'Path copied') : (data?.abs || path) + ' \u00b7 ' + T('\u70b9\u51fb\u590d\u5236\u8def\u5f84', 'Click to copy path')}
        onClick={() => { void copyFilePath(); }}>{baseName(path)}{dirty ? ' \u25cf' : ''}</button>
      {metaText ? <span className="meta">{metaText}</span> : null}
      <span className="spacer" />
      {data?.kind === 'text' && (draft !== null || !(markdown || html)) ? <button type="button" className={'gah-sb-btn' + (wrap ? ' on' : '')}
        aria-pressed={wrap} title={T('\u81ea\u52a8\u6362\u884c', 'Word wrap')} onClick={() => setWrap(value => !value)}>{T('\u81ea\u52a8\u6362\u884c', 'Word wrap')}</button> : null}
      {draft === null && data?.kind === 'text' && (isMarkdown(path) || isHtml(path)) ? <>
        <button type="button" className="gah-sb-btn" onClick={() => setRaw(!raw)}>{raw ? T('\u9884\u89c8', 'Preview') : T('\u6e90\u7801', 'Source')}</button>
        <button type="button" className="gah-sb-btn gah-sb-popout"
          title={T('\u5728\u5927\u7a97\u53e3\u5f39\u7a97\u4e2d\u9605\u8bfb / \u9884\u89c8', 'Open in spacious modal viewer')}
          onClick={openDocPopout}>{T('\u5927\u7a97\u9884\u89c8', 'Pop out')}</button>
      </> : null}
      {draft === null && data?.kind === 'text' && html ? <>
        <button type="button" className="gah-icon-btn gah-sb-html-reload"
          aria-label={T('\u5237\u65b0\u9884\u89c8', 'Reload preview')} title={T('\u5237\u65b0\u9884\u89c8', 'Reload preview')}
          onClick={() => setHtmlReload(n => n + 1)}><Icon name="refresh" /></button>
        {htmlSiteUrl ? <a className="gah-icon-btn gah-sb-html-open" href={htmlSiteUrl} target="_blank" rel="noopener noreferrer"
          aria-label={T('\u5728\u65b0\u7a97\u53e3\u6253\u5f00\u6e32\u67d3\u9875', 'Open rendered page in new window')}
          title={T('\u5728\u65b0\u7a97\u53e3\u6253\u5f00\u6e32\u67d3\u9875', 'Open rendered page in new window')}><Icon name="external" /></a> : null}
      </> : null}
      {data?.kind === 'office' && data.convert && OOXML.test(path) ? <button type="button" className={'gah-sb-btn' + (asPdf ? ' on' : '')} aria-pressed={asPdf}
        title={T('\u7528 LibreOffice \u8f6c\u6362\uff0c\u7248\u5f0f\u66f4\u51c6\u786e', 'Convert with LibreOffice for accurate layout')} onClick={() => setAsPdf(value => !value)}>PDF</button> : null}
      {draft === null && data?.kind === 'text' ? <button type="button" className={'gah-icon-btn' + (copied === 'content' ? ' on' : '')}
        aria-label={T('\u590d\u5236\u5185\u5bb9', 'Copy content')} title={copied === 'content' ? T('\u5df2\u590d\u5236', 'Copied') : T('\u590d\u5236\u5185\u5bb9', 'Copy content')}
        onClick={() => { void copyFileContent(); }}><Icon name={copied === 'content' ? 'check' : 'copy'} /></button> : null}
      {data?.kind === 'image' ? <>
        <button type="button" className={'gah-icon-btn gah-sb-copy-img' + (copied === 'image' ? ' on' : '')}
          aria-label={T('\u590d\u5236\u56fe\u7247', 'Copy image')} title={copied === 'image' ? T('\u5df2\u590d\u5236\u56fe\u7247', 'Image copied') : T('\u590d\u5236\u56fe\u7247', 'Copy image')}
          onClick={() => { void copyImageFile(); }}><Icon name={copied === 'image' ? 'check' : 'copy'} /></button>
        <button type="button" className="gah-icon-btn gah-sb-zoom-img"
          aria-label={T('\u5927\u56fe\u9884\u89c8', 'Preview full size')} title={T('\u5927\u56fe\u9884\u89c8', 'Preview full size')}
          onClick={openLightbox}><Icon name="external" /></button>
      </> : null}
      {data && draft === null ? <a className="gah-icon-btn gah-sb-download" href={downloadHref} download={baseName(path)}
        aria-label={T('\u4e0b\u8f7d', 'Download')} title={T('\u4e0b\u8f7d', 'Download')}><Icon name="download" /></a> : null}
      {data && draft === null && hasDesktopMenu ? <button type="button" className="gah-icon-btn gah-sb-fmenu"
        aria-label={T('\u6587\u4ef6\u64cd\u4f5c', 'File actions')} title={T('\u5728\u6587\u4ef6\u5939\u4e2d\u663e\u793a / \u6253\u5f00 / \u590d\u5236\u8def\u5f84', 'Show in folder / Open / Copy path')}
        onClick={openDesktopMenu}><Icon name="folder-open" /></button> : null}
      {draft === null && editable ? <button type="button" className="gah-sb-btn" onClick={() => setDraft(data!.text)}>{T('\u7f16\u8f91', 'Edit')}</button> : null}
      {draft !== null ? <>
        <button type="button" className="gah-sb-btn" disabled={saving} onClick={() => leave(() => setDraft(null))}>{T('\u53d6\u6d88', 'Cancel')}</button>
        <button type="button" className="gah-sb-btn primary" disabled={saving || !dirty} onClick={save}>{saving ? T('\u4fdd\u5b58\u4e2d\u2026', 'Saving…') : T('\u4fdd\u5b58', 'Save')}</button>
      </> : null}
      <button type="button" className={'gah-icon-btn gah-sb-expand' + (expanded ? ' on' : '')}
        aria-pressed={expanded} aria-label={expanded ? T('\u6062\u590d\u5206\u680f', 'Restore split view') : T('\u5168\u9ad8\u67e5\u770b', 'Expand viewer')}
        title={expanded ? T('\u6062\u590d\u5206\u680f', 'Restore split view') : T('\u5168\u9ad8\u67e5\u770b', 'Expand viewer')}
        onClick={onToggleExpand}><Icon name={expanded ? 'minimize' : 'maximize'} /></button>
      <button type="button" className="gah-icon-btn" aria-label={T('\u5173\u95ed\u6587\u4ef6', 'Close file')} title={T('\u5173\u95ed\u6587\u4ef6', 'Close file')} onClick={() => leave(onClose)}><Icon name="x" /></button>
    </div>
    {error ? <div className="gah-sb-error">{error}</div> : null}
    {!data ? (error ? null : <div className="gah-sb-note">{T('\u52a0\u8f7d\u4e2d\u2026', 'Loading…')}</div>)
      : data.kind === 'image' ? <div className="gah-sb-image"><img ref={imgRef} key={data.mtime} src={media} alt={baseName(path)}
          title={T('\u70b9\u51fb\u5927\u56fe\u9884\u89c8\uff0c\u53f3\u952e\u53ef\u590d\u5236\u56fe\u7247', 'Click for full-size preview; right-click to copy image')}
          onClick={openLightbox}
          onLoad={event => { const el = event.currentTarget; if (el.naturalWidth) setImgDims({ w: el.naturalWidth, h: el.naturalHeight }); }} /></div>
      : data.kind === 'video' ? <div className="gah-sb-media"><video key={data.mtime} src={media} controls preload="metadata" /></div>
      : data.kind === 'audio' ? <div className="gah-sb-media"><audio key={data.mtime} src={media} controls preload="metadata" /></div>
      : data.kind === 'pdf' ? <iframe key={data.mtime} className="gah-sb-frame" src={media} title={baseName(path)} />
      : data.kind === 'office' ? <OfficeView api={api} root={root} data={data} pdf={asPdf} />
      : data.kind === 'binary' ? <div className="gah-sb-note">{T('\u4e8c\u8fdb\u5236\u6216\u975e UTF-8 \u6587\u4ef6\uff0c\u65e0\u6cd5\u9884\u89c8', 'Binary or non-UTF-8 file; no preview')}</div>
      : draft !== null ? <textarea className={"gah-sb-edit" + (wrap ? " gah-sb-wrap" : "")} wrap={wrap ? "soft" : "off"} value={draft} spellCheck={false} autoFocus disabled={saving}
          aria-label={T('\u7f16\u8f91\u6587\u4ef6', 'Edit file')} onChange={event => setDraft(event.target.value)}
          onKeyDown={event => {
            if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') { event.preventDefault(); save(); }
            if (event.key === 'Tab' && !event.shiftKey) {
              event.preventDefault();
              const area = event.currentTarget, at = area.selectionStart;
              area.setRangeText('  ', at, area.selectionEnd, 'end');
              setDraft(area.value);
            }
          }} />
      : <>
        {data.truncated ? <div className="gah-sb-note">{T('\u6587\u4ef6\u8d85\u8fc7 1 MB\uff0c\u4ec5\u663e\u793a\u5f00\u5934\u4e14\u4e0d\u53ef\u7f16\u8f91', 'File exceeds 1 MB: showing the beginning, read-only')}</div> : null}
        {markdown ? <Markdown text={data.text} baseDir={dirOfAbs(data.abs)} />
          : html ? <HtmlPreview api={api} root={root} data={data} reloadKey={htmlReload} onSiteUrl={setHtmlSiteUrl} />
          : <CodeView text={data.text} wrap={wrap} />}
      </>}
  </div>;
}

function DiffView({ api, root, path, tick, expanded, onToggleExpand, onOpenFile, onClose }: {
  api: PluginAPI; root: BrowsingRoot; path: string; tick: number; expanded: boolean;
  onToggleExpand: () => void; onOpenFile: (path: string) => void; onClose: () => void;
}) {
  const [data, setData] = useState<DiffData | null>(null);
  const [error, setError] = useState('');
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    let stale = false;
    setError(''); setCopied(false);
    api.get<DiffData>('diff?' + qs({ ...root, path })).then(result => { if (!stale) setData(result); })
      .catch(e => { if (!stale) { setData(null); setError(errorText(e)); } });
    return () => { stale = true; };
  }, [api, root, path, tick]);
  const kind = (line: string) => line.startsWith('@@') ? ' hunk' : /^(diff |index |--- |\+\+\+ |new file|deleted file|similarity|rename )/.test(line) ? ' meta'
    : line.startsWith('+') ? ' add' : line.startsWith('-') ? ' del' : '';
  return <div className="gah-sb-view">
    <div className="gah-sb-vhead">
      <span className="name" title={path}>{baseName(path)}</span><span className="meta">diff</span><span className="spacer" />
      <button type="button" className="gah-sb-btn gah-sb-diff-open" onClick={() => onOpenFile(path)}>{T('\u67e5\u770b\u6587\u4ef6', 'View file')}</button>
      {data?.diff ? <button type="button" className={'gah-icon-btn' + (copied ? ' on' : '')}
        aria-label={T('\u590d\u5236\u5dee\u5f02', 'Copy diff')} title={copied ? T('\u5df2\u590d\u5236', 'Copied') : T('\u590d\u5236\u5dee\u5f02', 'Copy diff')}
        onClick={() => { void copyTextSafe(data.diff).then(() => { setCopied(true); window.setTimeout(() => setCopied(false), 1600); }).catch(() => {}); }}><Icon name={copied ? 'check' : 'copy'} /></button> : null}
      <button type="button" className={'gah-icon-btn gah-sb-expand' + (expanded ? ' on' : '')}
        aria-pressed={expanded} aria-label={expanded ? T('\u6062\u590d\u5206\u680f', 'Restore split view') : T('\u5168\u9ad8\u67e5\u770b', 'Expand viewer')}
        title={expanded ? T('\u6062\u590d\u5206\u680f', 'Restore split view') : T('\u5168\u9ad8\u67e5\u770b', 'Expand viewer')}
        onClick={onToggleExpand}><Icon name={expanded ? 'minimize' : 'maximize'} /></button>
      <button type="button" className="gah-icon-btn" aria-label={T('\u5173\u95ed', 'Close')} title={T('\u5173\u95ed', 'Close')} onClick={onClose}><Icon name="x" /></button>
    </div>
    {error ? <div className="gah-sb-error">{error}</div> : null}
    {!data ? (error ? null : <div className="gah-sb-note">{T('\u52a0\u8f7d\u4e2d\u2026', 'Loading…')}</div>)
      : !data.diff ? <div className="gah-sb-note">{T('\u6ca1\u6709\u6587\u672c\u5dee\u5f02', 'No textual changes')}</div>
      : <pre className="gah-sb-diff">{data.diff.replace(/\n$/, '').split('\n').map((line, i) => <span key={i} className={'l' + kind(line)}>{line || ' '}{'\n'}</span>)}
        {data.truncated ? <span className="l meta">{T('\u2026 diff \u8fc7\u957f\uff0c\u5df2\u622a\u65ad', '… diff truncated')}</span> : null}</pre>}
  </div>;
}

function Sidebar({ api }: { api: PluginAPI }) {
  const { state } = useHostMeta();
  const sid = state.session_id || '';
  const scope = state.scope;
  const running = !!state.running;
  const [open, setOpen] = useState(() => load(K_OPEN) === '1');
  const [tab, setTab] = useState<'files' | 'git'>('files');
  const [width, setWidth] = useState(() => clampW(Number(load(K_WIDTH)) || 400));
  const [split, setSplit] = useState(() => clampSplit(Number(load(K_SPLIT)) || 34));
  const [expanded, setExpanded] = useState(false);
  const [view, setView] = useState<View | null>(null);
  const [revealDir, setRevealDir] = useState<{ path: string; seq: number } | null>(null);
  const [selection, setSelection] = useState<BrowsingRoot | null>(null);
  const [tick, setTick] = useState(0);
  const bodyRef = useRef<HTMLDivElement>(null);
  const wasRunning = useRef(running);
  const leaveGuard = useRef<(() => boolean) | null>(null);
  // Never render the previous chat's browser state while waiting for effects.
  const root = useMemo<BrowsingRoot>(() => selection?.sid === sid ? selection : { sid, root: 'auto', project_id: '' }, [selection, sid]);
  const project = root.project_id ? scope?.projects.find(p => p.id === root.project_id) : scope?.project;
  const projectId = root.project_id || project?.id || '';
  const rootKey = JSON.stringify([root, scope?.workspace, scope?.default_workspace, project?.id, project?.name, project?.workspace]);
  const activeView = view?.rootKey === rootKey ? view : null;
  const canLeave = useCallback(() => leaveGuard.current?.() ?? true, []);
  const selectRoot = useCallback((mode: BrowsingRoot['root'], projectId = '') => {
    if (!canLeave()) return;
    setSelection({ sid, root: mode, project_id: mode === 'project' ? projectId : '' });
    setView(null); setTab('files'); setOpen(true);
  }, [sid, canLeave]);
  const selectTab = (next: 'files' | 'git') => {
    if (next === tab || !canLeave()) return;
    setView(null); setTab(next);
  };
  const openView = (kind: View['kind'], path: string) => {
    if (activeView?.kind === kind && activeView.path === path) return;
    if (canLeave()) setView({ kind, path, rootKey });
  };
  const toggleOpen = () => {
    if (open && !canLeave()) return;
    if (open) setView(null);
    setOpen(!open);
  };

  // Clicking a code/PDF/Office reference in a chat message opens it here when it lies under
  // the current browsing root; HTML/Markdown open in the spacious in-window document viewer
  // (which can jump back here via gah:sidebar-open-file), while media/outside/modified clicks
  // keep the host's default.
  const nav = useRef({ root, rootKey, canLeave, activeView });
  nav.current = { root, rootKey, canLeave, activeView };
  const openLocalInSidebar = useCallback(async (rawPath: string) => {
    const start = nav.current;
    if (!start.root.sid || !rawPath) return false;
    let abs = '', base = '';
    try {
      const [info, tree] = await Promise.all([
        api.host.get<{ path: string }>(api.fileURL(rawPath, { info: true })),
        api.get<Tree>('tree?' + qs({ ...start.root, path: '' })),
      ]);
      abs = info.path; base = tree.root;
    } catch { return false; }
    const now = nav.current;
    if (now.rootKey !== start.rootKey) return false;
    const norm = (p: string) => p.replace(/\\/g, '/').replace(/\/+$/, '');
    const fold = (p: string) => /^[A-Za-z]:/.test(p) ? p.toLowerCase() : p;   // Windows paths are case-insensitive
    abs = norm(abs); base = norm(base);
    if (!abs || !base || !fold(abs).startsWith(fold(base) + '/')) return false;
    const rel = abs.slice(base.length + 1);
    const same = now.activeView?.kind === 'file' && now.activeView.path === rel;
    if (!same && !now.canLeave()) return true;   // the user chose to keep unsaved edits
    if (!same) setView({ kind: 'file', path: rel, rootKey: now.rootKey });
    setTab('files'); setOpen(true);
    return true;
  }, [api]);
  useEffect(() => api.openFile(async (ref, event) => {
    if (event && (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button === 1)) return false;
    if (ref.kind !== 'code' && ref.kind !== 'doc') return false;
    if (isHtml(ref.path) || isMarkdown(ref.path)) return false;
    return openLocalInSidebar(ref.path);
  }), [api, openLocalInSidebar]);
  useEffect(() => {
    const onOpenFile = (event: Event) => {
      const detail = (event as CustomEvent<{ path?: unknown; done?: (ok: boolean) => void }>).detail;
      if (typeof detail?.path === 'string' && detail.path) {
        void openLocalInSidebar(detail.path).then(ok => detail.done?.(ok));
      }
    };
    window.addEventListener('gah:sidebar-open-file', onOpenFile);
    return () => window.removeEventListener('gah:sidebar-open-file', onOpenFile);
  }, [openLocalInSidebar]);

  useEffect(() => { store(K_OPEN, open ? '1' : '0'); }, [open]);
  useEffect(() => { setSelection(null); }, [sid]);
  useEffect(() => { setView(null); }, [rootKey]);
  useEffect(() => {
    const openProject = (event: Event) => {
      const pid = (event as CustomEvent<{ project_id?: unknown }>).detail?.project_id;
      if (typeof pid === 'string' && pid) selectRoot('project', pid);
    };
    window.addEventListener('gah:sidebar-open-project', openProject);
    return () => window.removeEventListener('gah:sidebar-open-project', openProject);
  }, [selectRoot]);
  // The agent edits files while it runs: refresh once each run ends.
  useEffect(() => { if (wasRunning.current && !running) setTick(t => t + 1); wasRunning.current = running; }, [running]);
  useEffect(() => {
    if (!open) return;
    const fit = () => setWidth(w => clampW(w));
    window.addEventListener('resize', fit);
    return () => window.removeEventListener('resize', fit);
  }, [open]);

  const drag = (event: React.PointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    const handle = event.currentTarget;
    handle.setPointerCapture(event.pointerId);
    let last = width;
    const move = (e: PointerEvent) => { last = clampW(window.innerWidth - e.clientX); setWidth(last); };
    const up = () => {
      handle.removeEventListener('pointermove', move); handle.removeEventListener('pointerup', up); handle.removeEventListener('pointercancel', up);
      store(K_WIDTH, String(last));
    };
    handle.addEventListener('pointermove', move); handle.addEventListener('pointerup', up); handle.addEventListener('pointercancel', up);
  };

  const dragSplit = (event: React.PointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    const handle = event.currentTarget, box = bodyRef.current?.getBoundingClientRect();
    if (!box || box.height <= 0) return;
    handle.setPointerCapture(event.pointerId);
    let last = split;
    const move = (e: PointerEvent) => { last = clampSplit(((e.clientY - box.top) / box.height) * 100); setSplit(last); };
    const up = () => {
      handle.removeEventListener('pointermove', move); handle.removeEventListener('pointerup', up); handle.removeEventListener('pointercancel', up);
      store(K_SPLIT, String(last));
    };
    handle.addEventListener('pointermove', move); handle.addEventListener('pointerup', up); handle.addEventListener('pointercancel', up);
  };
  const closeView = () => { setView(null); setExpanded(false); };
  const popoutFile = (abs: string, rel: string) => {
    if (!abs) return;
    if (isHtml(rel) || isMarkdown(rel)) hostFiles()?.previewDoc?.(abs);
    else if (IMG_EXT.test(rel)) hostFiles()?.preview?.(api.fileURL(abs), baseName(rel), abs, 'image');
  };
  const handleMutated = (change: { kind: 'create'; path: string; type: 'file' | 'dir' } | { kind: 'rename'; from: string; to: string } | { kind: 'delete'; path: string }) => {
    if (change.kind === 'rename') {
      setView(prev => {
        if (!prev) return prev;
        if (prev.path === change.from) return { ...prev, path: change.to };
        if (prev.path.startsWith(change.from + '/')) return { ...prev, path: change.to + prev.path.slice(change.from.length) };
        return prev;
      });
    } else if (change.kind === 'delete') {
      setView(prev => (prev && (prev.path === change.path || prev.path.startsWith(change.path + '/')) ? null : prev));
    }
  };
  const openDirInFiles = (dirPath: string) => {
    if (!canLeave()) return;
    setTab('files');
    setRevealDir({ path: dirPath, seq: Date.now() });
  };
  const openFileFromChanges = (filePath: string) => {
    if (!canLeave()) return;
    setTab('files');
    setView({ kind: 'file', path: filePath, rootKey });
  };

  const label = T('\u5de5\u4f5c\u53f0', 'Workbench');
  return <>
    <PluginSlot api={api} name="header">
      <button type="button" className={'gah-icon-btn gah-sb-toggle' + (open ? ' on' : '')} aria-pressed={open} aria-label={label}
        title={T('\u6587\u4ef6\u4e0e Git \u5de5\u4f5c\u53f0', 'Files & Git workbench')} onClick={toggleOpen}><Icon name={open ? 'folder-open' : 'folder'} /></button>
    </PluginSlot>
    {open ? <PluginSlot api={api} name="right">
      <aside className="gah-sb" style={{ width }} aria-label={label}>
        <div className="gah-sb-resize" role="separator" aria-orientation="vertical" onPointerDown={drag} />
        <div className="gah-sb-head">
          <div className="gah-sb-tabs" role="tablist">
            <button type="button" role="tab" aria-selected={tab === 'files'} className={tab === 'files' ? 'on' : ''} onClick={() => selectTab('files')}>{T('\u6587\u4ef6', 'Files')}</button>
            <button type="button" role="tab" aria-selected={tab === 'git'} className={tab === 'git' ? 'on' : ''} onClick={() => selectTab('git')}>{T('\u53d8\u66f4', 'Changes')}</button>
          </div>
          <span className="spacer" />
          <button type="button" className="gah-icon-btn" aria-label={T('\u5237\u65b0', 'Refresh')} title={T('\u5237\u65b0', 'Refresh')} onClick={() => setTick(t => t + 1)}><Icon name="refresh" /></button>
          <button type="button" className="gah-icon-btn" aria-label={T('\u5173\u95ed\u5de5\u4f5c\u53f0', 'Close workbench')} title={T('\u5173\u95ed\u5de5\u4f5c\u53f0', 'Close workbench')} onClick={toggleOpen}><Icon name="x" /></button>
        </div>
        {projectId ? <div className="gah-sb-roots" role="group" aria-label={T('\u6d4f\u89c8\u76ee\u5f55', 'Browsing directory')}>
          <button type="button" aria-pressed={root.root === 'auto'} onClick={() => selectRoot('auto')}
            title={T('\u672a\u8bbe\u7f6e\u5de5\u4f5c\u76ee\u5f55\u65f6\u4f7f\u7528\u9879\u76ee\u76ee\u5f55', 'Use the project directory when no workspace is set')}>{T('\u81ea\u52a8', 'Auto')}</button>
          <button type="button" aria-pressed={root.root === 'workspace'} onClick={() => selectRoot('workspace')}>{T('\u5de5\u4f5c\u76ee\u5f55', 'Workspace')}</button>
          <button type="button" aria-pressed={root.root === 'project'} disabled={!projectId} title={project?.name}
            onClick={() => selectRoot('project', projectId)}>{T('\u9879\u76ee\u76ee\u5f55', 'Project directory')}</button>
        </div> : null}
        <div ref={bodyRef} className={'gah-sb-body' + (activeView ? ' viewing' : '') + (activeView && expanded ? ' full' : '')}
          style={activeView && !expanded ? { ['--sb-split' as string]: `${split}%` } : undefined}>
          {tab === 'files'
            ? <Files key={rootKey} api={api} root={root} tick={tick} active={activeView?.kind === 'file' ? activeView.path : ''} revealDir={revealDir}
                onOpen={path => openView('file', path)} onPopout={popoutFile} onMutated={handleMutated} />
            : <Changes key={rootKey} api={api} root={root} tick={tick} active={activeView?.kind === 'diff' ? activeView.path : ''}
                onOpen={path => openView('diff', path)} onOpenFile={openFileFromChanges} onOpenDir={openDirInFiles} />}
          {activeView && !expanded ? <div className="gah-sb-split" role="separator" aria-orientation="horizontal" onPointerDown={dragSplit} /> : null}
          {activeView?.kind === 'file' ? <FileView key={rootKey + '\n' + activeView.path} api={api} root={root} path={activeView.path} tick={tick} leaveGuard={leaveGuard}
            expanded={expanded} onToggleExpand={() => setExpanded(v => !v)} onClose={closeView} /> : null}
          {activeView?.kind === 'diff' ? <DiffView key={rootKey + '\n' + activeView.path} api={api} root={root} path={activeView.path} tick={tick}
            expanded={expanded} onToggleExpand={() => setExpanded(v => !v)} onOpenFile={openFileFromChanges} onClose={closeView} /> : null}
        </div>
      </aside>
    </PluginSlot> : null}
  </>;
}

defineReact('web-sidebar', Sidebar);
