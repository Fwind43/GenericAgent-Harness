// Public module for plugin sources: `import { ... } from '@gah/sdk'`.
// Plugin bundles treat it as external and read the same values from window.GAH.
import type * as ReactNS from 'react';
import type * as ReactDOMNS from 'react-dom';
import type * as JsxRuntimeNS from 'react/jsx-runtime';
import { plugins } from './plugin-runtime';
import type { BrowserSDK, PluginSetup, ReactPlugin } from './sdk';

export { host, useHost, useHostMeta, useHostSelector } from './store';
export type { HostMeta } from './store';
export { useMessageWindow, type MessageWindowPosition } from './message-pagination';
export { useDraftSessions } from './draft-index';
export { views, useViews, CHAT_VIEW } from './views';
export { pages, usePages } from './pages';
export { T, save, saved, errorText } from './i18n';
export { Icon, Modal, PluginSlot, SettingsPanel, ViewPanel, PagePanel, PageNav, useOperation, matches, QrCode, copyText, alertDialog, confirmDialog, promptDialog } from './plugin-kit';
export type { AskOptions } from './plugin-kit';
export type * from './types';
export type { PluginAPI, SlotName, Cleanup, Interceptor, ClaimContext, InterceptOptions, PluginSetup, ReactPlugin, DomChild } from './sdk';
export { registerMessageNotice, useMessageNotice } from './message-notices';
export { ProcessLog } from './components/ChatMessage';
export { Slot, useSlotEntries } from './slots';
export type { SlotMap, SlotKind, SlotProps, SlotComponent, SlotsAPI, SlotEntry } from './slots';
export const define = (name: string, setup: PluginSetup) => plugins.sdk.define(name, setup);
export const defineReact = (name: string, component: ReactPlugin) => plugins.sdk.defineReact(name, component);

type Kit = typeof import('./gah-sdk');
export type GAHGlobal = BrowserSDK & Kit & { React: typeof ReactNS; ReactDOM: typeof ReactDOMNS; jsxRuntime: typeof JsxRuntimeNS };
declare global { interface Window { GAH: GAHGlobal } }
