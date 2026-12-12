import { useLayoutEffect, useRef, useState } from 'react';
import { T } from '../i18n';
import type { Session } from '../types';
import { CHAT_VIEW } from '../views';

// A tab-local visual hint, never a HostState. Sample only the outgoing, committed
// view, not every stream update. Never clone HTML, controls or expanded tool data.
type Row = { kind: 'user' | 'assistant' | 'step'; text: string; label?: string };
type Preview = { key: string; rows: Row[]; time: number; updated?: number };
const MAX_PREVIEWS = 12;
const MAX_AGE = 5 * 60_000;

function excerpt(node: Element, limit: number) {
  // Avoid flattening an entire large Markdown reply just to keep its first lines.
  // Only filter descendants. The host already hid the outgoing view and a
  // conductor summary itself lives inside a <details>.
  const walker = document.createTreeWalker(node, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
    acceptNode(child) {
      if (child.nodeType === Node.TEXT_NODE) return NodeFilter.FILTER_ACCEPT;
      return (child as Element).matches('button, [hidden], [aria-hidden="true"], details, script, style')
        ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_SKIP;
    },
  });
  let text = '';
  for (let child = walker.nextNode(); child && text.length <= limit; child = walker.nextNode()) {
    text += child.nodeValue?.slice(0, limit + 1 - text.length) ?? '';
  }
  if (text.length > limit) return text.slice(0, limit).replace(/[\uD800-\uDBFF]$/, '') + '\u2026';
  return text.trim();
}

function readRows(view: string): Row[] {
  if (view === CHAT_VIEW) {
    const bodies = document.querySelectorAll('#thread .msg:not([hidden]) > .body:not([hidden])');
    return Array.from(bodies).slice(-5).map((body): Row => ({
      kind: body.parentElement!.classList.contains('user') ? 'user' : 'assistant',
      text: excerpt(body, 700),
    })).filter(row => row.text);
  }
  if (view === 'conductor') {
    const steps = document.querySelectorAll('#gah-view-conductor:not([hidden]) .gah-proc-run .process-log > .step > summary');
    return Array.from(steps).slice(-10).map((step): Row => ({
      kind: 'step', label: step.querySelector('.no')?.textContent ?? '',
      text: excerpt(step.querySelector('.ttl') ?? step, 180),
    })).filter(row => row.text);
  }
  return [];
}

function keyFor(session: Session | undefined, view: string) {
  return session && JSON.stringify([session.id, session.project_id ?? '', session.workspace ?? '', view]);
}

export function SessionLoading({ current, target, view, title, sessions }: {
  current?: Session; target?: Pick<Session, 'id' | 'title'>; sessions?: Session[]; view: string; title: string;
}) {
  const cache = useRef(new Map<string, Preview>());
  const committed = useRef<string | undefined>(undefined);
  const outgoing = useRef<{ id: string; key: string } | undefined>(undefined);
  const [preview, setPreview] = useState<Preview>();
  const destination = target && sessions?.find(item => item.id === target.id);
  const from = keyFor(current, view), to = keyFor(destination, view);
  const switching = !!target;
  useLayoutEffect(() => {
    const entries = cache.current;
    const now = performance.now();
    for (const [key, entry] of entries) {
      if (now - entry.time >= MAX_AGE) entries.delete(key);
    }
    if (!switching) {
      // Leaving a session can itself advance `updated`. Compare future visits
      // against the post-switch listing, not the timestamp before the click.
      const left = outgoing.current;
      if (left) {
        const entry = entries.get(left.key);
        const session = sessions?.find(item => item.id === left.id);
        if (entry && session) entry.updated = session.updated;
        else entries.delete(left.key);
        outgoing.current = undefined;
      }
      committed.current = from;
      setPreview(undefined);
      return;
    }
    // The real tree stays mounted under hidden/inert. During a sequence A → B → C,
    // B may arrive while C is pending: only A was ever visible to the user.
    if (current && from && from === committed.current) {
      const rows = readRows(view);
      entries.delete(from);
      if (rows.length) {
        entries.set(from, { key: from, rows, time: now, updated: current.updated });
        outgoing.current = { id: current.id, key: from };
      }
      if (entries.size > MAX_PREVIEWS) entries.delete(entries.keys().next().value!);
    }
    committed.current = undefined;
    const hit = to && entries.get(to);
    setPreview(hit && hit.updated === destination?.updated ? hit : undefined);
  }, [switching, from, to, view, destination?.updated, current, sessions]);

  if (!switching) return null;
  const rows = preview && preview.key === to ? preview.rows : undefined;
  return <div className="gah-session-loading">
    <div className="gah-session-loading-label" role="status">
      <span className="gah-session-spinner" aria-hidden="true" />
      <span>{rows ? T(`只读预览 · 正在同步“${title}”…`, `Read-only preview · Syncing “${title}”…`)
        : T('正在打开会话…', 'Opening chat…')}</span>
    </div>
    {rows ? <div className="gah-session-preview" inert aria-busy="true">
      {rows.map(({ kind, label, text }, index) => <div key={index} className={'preview-' + kind}>
        {kind === 'step' ? <><span>{label}</span>{text}</> : <span>{text}</span>}
      </div>)}
    </div> : <div className="gah-session-skeleton" aria-hidden="true"><i /><i /><i /><i /><i /></div>}
  </div>;
}
