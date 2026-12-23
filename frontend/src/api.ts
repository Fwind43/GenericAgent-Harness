import { T } from './i18n';
import { expandRows, rowsToken } from './rows';

const serverSnapshots = new WeakSet<object>();

// Track wire objects, not a property copied by local {...state} updates. Plugins may
// use setState for local changes as well as HTTP responses; those must not be deduped.
export function markServerSnapshot<T>(value: T): T {
  if (value && typeof value === 'object' && '_snapshot_id' in value) serverSnapshots.add(value);
  return value;
}
export const isServerSnapshot = (value: object) => serverSnapshots.has(value);

// Each page tells the server which chat it shows, so several pages can show different chats.
const VIEW_KEY = 'gah.view';
let viewed = '';
try { viewed = sessionStorage.getItem(VIEW_KEY) ?? ''; } catch { /* storage unavailable */ }
const CLIENT_ID = (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function')
  ? crypto.randomUUID()
  : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
export const clientId = () => CLIENT_ID;
export const viewing = () => viewed;
export function setViewing(id: string | null | undefined) {
  if (!id || id === viewed) return;
  viewed = id;
  try { sessionStorage.setItem(VIEW_KEY, id); } catch { /* storage unavailable */ }
}
export const viewHeaders = (): Record<string, string> => (
  viewed ? { 'X-GAH-Session': viewed, 'X-GAH-Client': CLIENT_ID } : { 'X-GAH-Client': CLIENT_ID }
);
/** For replies read through expandRows; any other caller gets the whole session list. */
const requestHeaders = () => ({ ...viewHeaders(), 'X-GAH-Rows': rowsToken() });

export const REQUEST_TIMEOUT_MS = 30000;
/** Definite HTTP error returned by the server (as opposed to an ambiguous timeout or network drop). */
export class HttpError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = 'HttpError';
    this.status = status;
  }
}
// Package installs and model connectivity checks can legitimately take longer than a chat request.
const SLOW_PATHS = ['/api/plugins', '/api/models/test', '/api/models/remote'];
export interface RequestOptions { signal?: AbortSignal; timeoutMs?: number }
const isAbortSignal = (value: unknown): value is AbortSignal =>
  !!value && typeof value === 'object' && 'aborted' in value && typeof (value as AbortSignal).addEventListener === 'function';

export async function request<T>(path: string, body?: unknown, signalOrOptions?: AbortSignal | RequestOptions): Promise<T> {
  const callerSignal = isAbortSignal(signalOrOptions) ? signalOrOptions : signalOrOptions?.signal;
  const explicitTimeout = signalOrOptions && !isAbortSignal(signalOrOptions) ? signalOrOptions.timeoutMs : undefined;
  const timeoutMs = explicitTimeout !== undefined ? explicitTimeout
    : SLOW_PATHS.some(prefix => path.startsWith(prefix)) ? 0 : REQUEST_TIMEOUT_MS;
  const controller = timeoutMs > 0 ? new AbortController() : null;
  let timedOut = false;
  const onCallerAbort = () => controller?.abort(callerSignal?.reason);
  if (controller && callerSignal) {
    if (callerSignal.aborted) controller.abort(callerSignal.reason);
    else callerSignal.addEventListener('abort', onCallerAbort, { once: true });
  }
  const timer = controller ? setTimeout(() => { timedOut = true; controller.abort(); }, timeoutMs) : undefined;
  let response: Response, data: unknown;
  try {
    response = await fetch(path, {
      method: body === undefined ? 'GET' : 'POST',
      headers: body === undefined ? requestHeaders() : { 'Content-Type': 'application/json', ...requestHeaders() },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller ? controller.signal : callerSignal,
    });
    data = await response.json().catch(() => null);
  } catch (error) {
    if (timedOut) throw new Error(T('请求超时，请检查网络后重试', 'Request timed out. Check your connection and try again.'));
    throw error;
  } finally {
    if (timer !== undefined) clearTimeout(timer);
    if (controller && callerSignal) callerSignal.removeEventListener('abort', onCallerAbort);
  }
  if (!response.ok) {
    const message = data && typeof data === 'object' && 'error' in data ? String(data.error) : `HTTP ${response.status}`;
    throw new HttpError(response.status, message);
  }
  if (data === null) throw new Error('Invalid JSON response');
  // Some APIs wrap the host snapshot alongside their own result (e.g. model settings).
  if (typeof data === 'object' && 'state' in data) { expandRows(data.state); markServerSnapshot(data.state); }
  expandRows(data);
  return markServerSnapshot(data) as T;
}
