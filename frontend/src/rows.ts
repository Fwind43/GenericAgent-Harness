import type { Session } from './types';

/** Rows changed after revision `since`; made by ui-web/session_rows.py. */
export interface RowsPatch { since: number; rev: string; total: number; rows: [number, Session][]; gone: string[] }
interface Carrier { sessions?: Session[]; sessions_rev?: string; sessions_patch?: RowsPatch }

// The one session list this page shows. Replies and events carry it in full or as changes to a
// revision, and can arrive in any order, so only newer revisions are applied.
let epoch = '', rev = 0, rows: Session[] = [];
let changed: (rows: Session[]) => void = () => {};
let refetch: () => void = () => {};

/** Goes with every request and event stream, so they only carry newer rows. '1' asks for the full list. */
export const rowsToken = () => (epoch ? `${epoch}-${rev}` : '1');
/** `misfit` runs when a patch does not fit the list held here: loading the state again brings the full list. */
export const onRows = (change: (rows: Session[]) => void, misfit: () => void) => { changed = change; refetch = misfit; };

function same(a: Session, b: Session) {
  if (a === b) return true;
  const keys = Object.keys(b) as (keyof Session)[];
  return keys.length === Object.keys(a).length && keys.every(key => a[key] === b[key]);
}

/** Unchanged rows keep their identity, and so does an unchanged list: nothing re-renders for them. */
function commit(list: Session[]) {
  const old = new Map(rows.map(row => [row.id, row]));
  const next = list.map(row => { const prev = old.get(row.id); return prev && same(prev, row) ? prev : row; });
  if (next.length === rows.length && next.every((row, i) => row === rows[i])) return;
  rows = next;
  changed(rows);
}

function merge(patch: RowsPatch) {
  const replaced = new Set([...patch.gone, ...patch.rows.map(([, row]) => row.id)]);
  const next = rows.filter(row => !replaced.has(row.id));
  for (const [at, row] of patch.rows) next.splice(at, 0, row);
  return next;
}

/** Turn what a payload says about the session list into the list itself, in place. */
export function expandRows(data: unknown) {
  const carrier = data as Carrier | null | undefined;
  const patch = carrier?.sessions_patch, token = patch?.rev ?? carrier?.sessions_rev;
  // Other endpoints use `sessions` for lists of their own; only versioned ones are ours.
  if (!carrier || typeof token !== 'string') return;
  const cut = token.lastIndexOf('-'), from = token.slice(0, cut), to = Number(token.slice(cut + 1));
  if (from !== epoch || to > rev) {
    const next = !patch ? carrier.sessions ?? [] : from === epoch && patch.since <= rev ? merge(patch) : undefined;
    if (next && (!patch || next.length === patch.total)) { epoch = from; rev = to; commit(next); }
    else { epoch = ''; refetch(); }  // without a revision to go by, the reply carries the full list
  }
  delete carrier.sessions_patch;
  delete carrier.sessions_rev;
  carrier.sessions = rows;
}
