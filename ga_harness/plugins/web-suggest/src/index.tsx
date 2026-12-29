import { useEffect, useState, type KeyboardEvent } from 'react';
import { host, useHostMeta, T, defineReact, type PluginAPI } from '@gah/sdk';

type Answer = { text: string; unsupported?: boolean };
const NONE: Answer = { text: '' };

function WebSuggest({ api }: { api: PluginAPI }) {
  const { state } = useHostMeta();
  const sid = state.session_id, running = !!state.running, model = state.models?.current;
  const [answer, setAnswer] = useState<Answer>(NONE);

  useEffect(() => {
    setAnswer(NONE);
    if (!sid) return;
    let latest = 0;
    const load = () => {
      const id = ++latest;
      const settle = (value: Answer) => { if (id === latest) setAnswer(value); };
      api.post<Answer>('current', { session_id: sid }).then(settle, () => settle(NONE));
    };
    const off = api.on<{ session_id: string }>('changed', data => { if (data.session_id === sid) load(); });
    load();
    return () => { latest = -1; off(); };
  }, [api, sid, model]); // A model change makes the host drop the suggestion.

  const text = running ? '' : answer.text;
  const outdated = !running && !!answer.unsupported;
  const hint = text ? `${text}  [Tab]`
    : outdated ? T('更新 GenericAgent 后才能使用下一句建议', 'Update GenericAgent to get next-message suggestions') : '';
  useEffect(() => {
    host.emit('composer-hint', hint);
    return () => { host.emit('composer-hint', ''); };
  }, [hint]);

  useEffect(() => api.onHost<KeyboardEvent<HTMLTextAreaElement>>('composer-key', event => {
    if (!hint || !sid || event.defaultPrevented || event.currentTarget.value) return;
    if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
    if (event.shiftKey || event.ctrlKey || event.altKey || event.metaKey) return;
    if (event.key === 'Tab' && text) host.emit('draft', text);
    else if (event.key === 'Escape') {
      setAnswer(NONE);
      void api.post('dismiss', { session_id: sid }).catch(() => {});
    } else return;
    event.preventDefault(); event.stopPropagation();
  }), [api, sid, hint, text]);
  return null;
}

defineReact('web-suggest', WebSuggest);
