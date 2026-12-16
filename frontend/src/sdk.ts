import type { ComponentType, ReactNode } from 'react';
import type { Attachment, HostState, NoticeAction, Session } from './types';
import type { Slot, SlotsAPI } from './slots';

export type SlotName = 'sidebar' | 'sidebar-foot' | 'header' | 'toolbar' | 'composer-top' | 'composer' | 'composer-menu' | 'overlay' | 'right' | 'settings' | 'view' | 'page';
export type Cleanup = () => void;
/** What a composer send carries besides its text: already-uploaded attachments ([] for plain text). */
export interface ClaimContext { readonly attachments: readonly Attachment[] }
export type Interceptor = (text: string, context: ClaimContext) => boolean | Promise<boolean>;
/** ``attachments: true`` also offers messages with files; the interceptor must then keep them with the text. */
export interface InterceptOptions { attachments?: boolean }
export type DomChild = Node | string | number | boolean | null | undefined | DomChild[];
export interface FileRef { readonly path: string; readonly name: string; readonly ext: string; readonly kind: 'image' | 'code' | 'doc' | 'file'; readonly url: string }
/** Return true (or a promise of true) to claim the click; otherwise the next opener / default new tab runs. */
export type FileOpener = (ref: FileRef, event?: MouseEvent) => boolean | void | Promise<boolean | void>;
export interface PluginAPI {
  readonly name: string;
  readonly signal: AbortSignal;
  slot<T extends HTMLElement>(name: SlotName, node: T): T;
  mount(name: SlotName, content: ReactNode): Cleanup;
  get<T = unknown>(path?: string): Promise<T>;
  post<T = unknown>(path?: string, body?: unknown): Promise<T>;
  on<T = unknown>(kind: string, fn: (data: T) => void): Cleanup;
  onHost<T = unknown>(kind: string, fn: (data: T) => void): Cleanup;
  intercept(fn: Interceptor, options?: InterceptOptions): Cleanup;
  state(): HostState;
  setState(state: HostState, reset?: boolean): void;
  /** Show chat-navigation feedback until the returned cleanup runs; newest target wins. */
  beginSessionSwitch(target: Pick<Session, 'id' | 'title'>): Cleanup;
  notice(text?: string, action?: NoticeAction): void;
  lock(on: boolean): void;
  /** Handle clicks on local file references in rendered Markdown. Newest registration runs first. */
  openFile(fn: FileOpener): Cleanup;
  /** Same-origin read-only URL for a local file inside a workspace or the GA root. */
  fileURL(path: string, opts?: { download?: boolean; info?: boolean }): string;
  cleanup(fn: Cleanup): Cleanup;
  listen(target: EventTarget, type: string, fn: EventListener, options?: AddEventListenerOptions | boolean): Cleanup;
  every(ms: number, fn: () => void): Cleanup;
  el(tag: string, className?: string, text?: string): HTMLElement;
  h(tag: string, props?: Record<string, unknown> | null, ...children: DomChild[]): HTMLElement;
  host: { get<T = unknown>(path: string): Promise<T>; post<T = unknown>(path: string, body?: unknown, signal?: AbortSignal): Promise<T> };
  /** Typed slots rendered inside the host's React tree: replace, wrap or take over host UI, or define slots for other plugins. */
  readonly slots: SlotsAPI;
}
export type PluginSetup = (api: PluginAPI) => void | Cleanup;
/** `setup` runs synchronously before the component mounts: define slots and register slot entries there. */
export type ReactPlugin = ComponentType<{ api: PluginAPI }> & { setup?: PluginSetup };
export interface BrowserSDK {
  readonly React: typeof import('react');
  readonly useHost: typeof import('./store').useHost;
  define(name: string, setup: PluginSetup): void;
  defineReact(name: string, component: ReactPlugin): void;
  /** Outlet for a typed slot; plugins render it where their own slots should appear. */
  readonly Slot: typeof Slot;
}

export function el(tag: string, className?: string, text?: string) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}
export function h(tag: string, props: Record<string, unknown> | null = {}, ...children: DomChild[]) {
  const node = el(tag);
  for (const [key, value] of Object.entries(props ?? {})) {
    if (value == null || value === false) continue;
    if (key === 'class') node.className = String(value);
    else if (key === 'style' && typeof value === 'object') Object.assign(node.style, value);
    else if (key === 'dataset' && typeof value === 'object') Object.assign(node.dataset, value);
    else if (key.startsWith('on') && typeof value === 'function') node.addEventListener(key.slice(2), value as EventListener);
    else node.setAttribute(key, value === true ? '' : String(value));
  }
  const append = (child: DomChild) => {
    if (Array.isArray(child)) child.forEach(append);
    else if (child != null && child !== false && child !== true) node.append(child instanceof Node ? child : String(child));
  };
  children.forEach(append);
  return node;
}
