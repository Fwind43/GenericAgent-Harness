import type { Attachment } from '../types';
import { viewHeaders } from '../api';
import { useState, type SyntheticEvent } from 'react';
import { T } from '../i18n';
import { Lightbox, plainClick } from './Lightbox';
import type { LightboxImage } from './Lightbox';

export const MAX_FILE = 50 << 20;
export const MAX_FILES = 20;
export interface Pending { key: string; name: string; size: number; image: boolean; preview?: string; file?: Attachment; error?: string }

export function size(n: number) {
  return n < 1024 ? `${n} B` : n < 1 << 20 ? `${(n / 1024).toFixed(1)} KB` : `${(n / (1 << 20)).toFixed(1)} MB`;
}

/** Raw-body upload; the server returns the descriptor a run later references. */
export async function upload(file: File): Promise<Attachment> {
  const response = await fetch('/api/upload', {
    method: 'POST', body: file,
    headers: { 'Content-Type': file.type || 'application/octet-stream', 'X-File-Name': encodeURIComponent(file.name || 'file'), ...viewHeaders() },
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || !data.file) throw new Error(data.error || `HTTP ${response.status}`);
  return data.file as Attachment;
}

const VISION = new Set(['image/png', 'image/jpeg', 'image/gif', 'image/webp']);
export function pendingOf(file: File): Pending {
  const image = VISION.has(file.type);
  return { key: Math.random().toString(36).slice(2), name: file.name || 'file', size: file.size, image,
    preview: image ? URL.createObjectURL(file) : undefined,
    error: file.size > MAX_FILE ? T('超过 50 MB', 'Over 50 MB') : file.size ? undefined : T('空文件', 'Empty file') };
}

export function PendingStrip({ items, onRemove }: { items: Pending[]; onRemove: (key: string) => void }) {
  const [open, setOpen] = useState<number | null>(null);
  if (!items.length) return null;
  const images = items.filter(p => p.preview);
  const shown: LightboxImage[] = images.map(p => ({ url: p.preview!, name: p.name, download: false }));
  return <div className="gah-attach-strip">{items.map(p => <div key={p.key}
      className={'gah-attach' + (p.image ? ' image' : '') + (p.error ? ' error' : !p.file ? ' uploading' : '')}
      title={p.error ? `${p.name} · ${p.error}` : `${p.name} · ${size(p.size)}`}>
    {p.preview
      ? <button type="button" className="gah-attach-open" aria-label={T('预览 ', 'Preview ') + p.name}
          onClick={() => setOpen(images.indexOf(p))}><img src={p.preview} alt="" /></button>
      : <span className="gah-attach-ico">📄</span>}
    {!p.image && <span className="gah-attach-name">{p.name}<small>{p.error || (p.file ? size(p.size) : T('上传中…', 'Uploading…'))}</small></span>}
    <button type="button" className="gah-attach-x" aria-label={T('移除附件', 'Remove attachment')} onClick={() => onRemove(p.key)}>×</button>
  </div>)}
    {open !== null && shown.length > 0 && <Lightbox images={shown} start={open} onClose={() => setOpen(null)} />}
  </div>;
}

// Keep the thumbnail's space through the initial scroll-to-bottom, even on a cache hit.
function revealThumbnail({ currentTarget }: SyntheticEvent<HTMLImageElement>) {
  requestAnimationFrame(() => { currentTarget.dataset.ready = ''; });
}

export function MessageAttachments({ items }: { items?: Attachment[] }) {
  const [open, setOpen] = useState<number | null>(null);
  if (!items?.length) return null;
  const images = items.filter(a => a.image);
  // href stays so middle-click, ctrl/cmd-click and "open link in new tab" keep working;
  // a plain click previews in this window (#16). Omitting target="_blank" keeps older Tauri
  // shells whose capture-phase bridge intercepts _blank clicks from also opening a window (#26).
  return <div className="gah-msg-attach">{items.map((a, i) => a.image
    ? <a key={i} href={a.url} className="gah-msg-img" title={a.name}
        onClick={event => { if (!plainClick(event)) return; event.preventDefault(); setOpen(images.indexOf(a)); }}>
        <img key={a.url} src={a.url} alt={a.name} loading="lazy" decoding="async"
          onLoad={revealThumbnail} onError={revealThumbnail} /></a>
    : <a key={i} href={a.url} download={a.name} className="gah-msg-file" title={a.name}><span>📄</span><span className="gah-attach-name">{a.name}<small>{size(a.size)}</small></span></a>)}
    {open !== null && <Lightbox images={images.map(a => ({ url: a.url, name: a.name }))} start={open} onClose={() => setOpen(null)} />}
  </div>;
}
