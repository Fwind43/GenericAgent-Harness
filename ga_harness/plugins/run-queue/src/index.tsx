import { useEffect, useRef, useState } from 'react';
import { useHost, T, defineReact, promptDialog, type PluginAPI } from '@gah/sdk';

type QueuedFile = { name: string; image?: boolean };
type Item = { id: string; text: string; state: 'queued' | 'steering' | 'unused'; attachments?: QueuedFile[] };

type Outgoing = { id: string; session_id: string; text: string; state: 'sending' | 'failed' };

function QueueList({ api }: { api: PluginAPI }) {
  const [outgoing, setOutgoing] = useState<Outgoing[]>([]);
  const tails = useRef(new Map<string, Promise<void>>());
  const sequence = useRef(0);
  const dismiss = (id: string) => setOutgoing(items => items.filter(item => item.id !== id));

  // Files ride along with the queued text and are submitted with it when the item runs.
  useEffect(() => api.intercept(async (text, { attachments }) => {
    const state = api.state();
    if (!state.running || !state.session_id) return false;
    // Live can be armed while idle. run.started updates the host run_id without
    // refreshing plugin snapshot fields, so bind the two only at send time.
    const run = (state as { queue_live_enabled?: boolean }).queue_live_enabled && state.run_id;
    if (run && !attachments.length) {
      // Claim synchronously with respect to the network. Only sends to the same
      // run wait for each other; never look up a different target after a wait.
      const session_id = state.session_id;
      const id = `local-${++sequence.current}`;
      setOutgoing(items => [...items, { id, session_id, text, state: 'sending' }]);
      const previous = tails.current.get(run) || Promise.resolve();
      const next = previous.then(async () => {
        try {
          await api.post('live', { session_id, run_id: run, text });
          dismiss(id);
        } catch {
          // A lost response does not imply the worker failed to receive it.
          // Never auto-retry, restore over a newer draft, or start a new task.
          setOutgoing(items => items.map(item => item.id === id ? { ...item, state: 'failed' } : item));
        } finally {
          if (tails.current.get(run) === next) tails.current.delete(run);
        }
      });
      tails.current.set(run, next);
      return true;
    }
    await api.post('add', { session_id: state.session_id, text, attachments: attachments.length ? attachments : undefined });
    return true;
  }, { attachments: true }), [api]);

  const { state } = useHost();
  const [pending, setPending] = useState('');
  const sid = state.session_id;
  // In a conductor or swarm boss chat a sent message is simply sent: steering it into
  // the running agent is handled in the background, so only items still waiting are listed
  // (e.g. a steer the run could not take, which falls back to the queue).
  const conductor = !!sid && !!(state as unknown as { conductor?: { enabled?: string[] } }).conductor?.enabled?.includes(sid);
  const swarm = !!sid && !!(state as unknown as { swarm?: { enabled?: string[] } }).swarm?.enabled?.includes(sid);
  const queueState = state as unknown as { queue?: Item[]; queue_manager_chat?: boolean };
  const liveChat = conductor || swarm || queueState.queue_manager_chat;
  const items = [
    ...(queueState.queue || []).filter(item => !liveChat || item.state !== 'steering'),
    ...outgoing.filter(item => item.session_id === sid),
  ];
  const queued = items.filter(item => item.state === 'queued').length;
  if (!sid || !items.length) return null;
  const act = async (path: string, body: Record<string, unknown>) => {
    setPending(String(body.id || ''));
    try { await api.post(path, { session_id: sid, ...body }); }
    catch (error) { api.notice(String((error as Error)?.message || error)); }
    finally { setPending(''); }
  };
  const edit = async (item: Item) => {
    const value = await promptDialog({ title: T('\u7f16\u8f91\u6392\u961f\u6d88\u606f', 'Edit queued message'), value: item.text, multiline: true, confirm: T('\u4fdd\u5b58', 'Save') });
    if (value != null && value.trim() && value !== item.text) await act('edit', { id: item.id, text: value });
  };
  return (
    <div className="gah-queue" aria-label={T('\u6d88\u606f\u961f\u5217', 'Message queue')}>
      {queued > 0 && <div className="gah-queue-head">{T('排队中', 'Queued')} · {queued}
        <span className="gah-queue-hint">{state.running ? T('当前任务结束后依次发送', 'Sent in order after the current task') : T('任务已停止，可手动发送', 'Task stopped; send manually')}</span>
      </div>}
      {items.map(item => {
        const steering = item.state === 'steering';
        const busy = pending === item.id;
        const sending = item.state === 'sending';
        const failed = item.state === 'failed' || item.state === 'unused';
        const files = 'attachments' in item ? item.attachments || [] : [];
        // Steering only injects text into the running turn, so items with files wait for their own run.
        const steerable = !files.length;
        return (
          <div key={item.id} className={'gah-queue-item' + (steering ? ' steering' : '')}>
            <div className="gah-queue-body">
              {item.text && <div className={failed ? 'gah-queue-failed' : 'gah-queue-text'} title={item.text}>{item.text}</div>}
              {!!files.length && <div className="gah-queue-files" title={files.map(file => file.name).join('\n')}>
                {files.map((file, index) => <span key={index} className="gah-queue-file">{(file.image ? '\u{1F5BC} ' : '\u{1F4CE} ') + file.name}</span>)}
              </div>}
            </div>
            <div className="gah-queue-actions">
              {sending ? <span className="gah-queue-tag">{T('发送中…', 'Sending…')}</span>
                : failed ? <span role="alert" className="gah-queue-tag">{item.state === 'unused'
                  ? T('任务未接收，可复制重发', 'Not consumed; copy to resend')
                  : T('发送未确认，可复制原文', 'Delivery unconfirmed; copy text')}</span>
                : steering ? <span className="gah-queue-tag">{T('\u5f15\u5bfc\u4e2d\u2026', 'Steering\u2026')}</span> : <>
                {state.running
                  ? steerable && <button type="button" disabled={busy} title={T('\u5728\u5f53\u524d\u4efb\u52a1\u7684\u4e0b\u4e00\u8f6e\u6ce8\u5165\uff0c\u4e0d\u6253\u65ad\u8fd0\u884c', 'Inject at the next turn without interrupting')} onClick={() => act('steer', { id: item.id })}>{T('\u5f15\u5bfc', 'Steer')}</button>
                  : <button type="button" disabled={busy} onClick={() => act('send', { id: item.id })}>{T('\u53d1\u9001', 'Send')}</button>}
                <button type="button" disabled={busy} onClick={() => item.state === 'queued' && edit(item)}>{T('\u7f16\u8f91', 'Edit')}</button>
              </>}
              {!sending && !steering && <button type="button" className="danger" disabled={busy}
                onClick={() => item.state === 'failed' ? dismiss(item.id) : act('remove', { id: item.id })}>
                {failed ? T('关闭', 'Dismiss') : T('取消', 'Cancel')}
              </button>}
            </div>
          </div>
        );
      })}
    </div>
  );
}

function RunQueue({ api }: { api: PluginAPI }) {
  useEffect(() => api.mount('composer-top', <QueueList api={api} />), [api]);
  return null;
}

defineReact('run-queue', RunQueue);
