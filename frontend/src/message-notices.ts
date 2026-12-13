import { useSyncExternalStore } from 'react';
import type { Message } from './types';

// Chat, message navigation and plugin histories need the same plain-text label.
// Keep a stable resolver until a plugin starts or stops, even for memoized rows.
type Describe = (message: Message) => { label: string; description: string } | undefined;
const listeners = new Set<() => void>();
const subscribe = (fn: () => void) => { listeners.add(fn); return () => { listeners.delete(fn); }; };
const providers = new Set<Describe>();
let resolve: Describe = () => undefined;
function publish() {
  const current = [...providers];
  resolve = message => {
    for (const describe of current) {
      try {
        const notice = describe(message);
        if (notice) return notice;
      } catch (error) { console.error('[gah message notice]', error); }
    }
  };
  listeners.forEach(fn => fn());
}

/** Return the cleanup from plugin setup. The first matching provider wins. */
export function registerMessageNotice(describe: Describe) {
  providers.add(describe);
  publish();
  return () => { if (providers.delete(describe)) publish(); };
}
export function useMessageNotice() {
  return useSyncExternalStore(subscribe, () => resolve);
}
