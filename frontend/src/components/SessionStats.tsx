import { useEffect, useState } from 'react';
import { T } from '../i18n';
import type { HistoryStatsSummary, Message, Turn, Usage } from '../types';

const num = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) ? v : 0);

/** Reconstruct total input when a persisted record stored uncached input (< cache_read + cache_write). */
export function normalizeUsage(u: Usage): Usage {
  const inp = num(u.input), cached = num(u.cache_read) + num(u.cache_write);
  return cached > inp ? { ...u, input: inp + cached } : u;
}

/** True for historical ACP replies saved before per-turn timing & usage.total:
 *  whole-run wall time and whole-run usage were written only onto the last turn. */
export function isLegacyAcpAggregate(m: Message, turns: Turn[]): boolean {
  if (!m.model?.startsWith('acp:') || m.usage || !turns.length) return false;
  const last = turns[turns.length - 1];
  if (!last.llm && !last.usage) return false;
  return turns.slice(0, -1).every(t => !t.llm && !t.usage);
}

export function duration(seconds: number) {
  const s = Math.round(seconds);
  if (s < 60) return seconds < 10 ? `${seconds.toFixed(1)}s` : `${s}s`;
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  return h ? `${h}h${m}m${r}s` : `${m}m${r}s`;
}

/** Unix seconds, re-rendered every second while ``active``. */
export function useNow(active: boolean) {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    if (!active) return;
    setNow(Date.now() / 1000);
    const id = window.setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => window.clearInterval(id);
  }, [active]);
  return now;
}

/** True while an LLM call of a running response has started but not finished. */
const inFlight = (m: Message, t: { llm?: { seconds?: number; started?: number } }) =>
  m.status === 'running' && typeof t.llm?.started === 'number' && typeof t.llm?.seconds !== 'number';

export function tokens(n: number) {
  if (n >= 1e9) return `${(n / 1e9).toFixed(1)}B`;
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`;
  if (n >= 1e3) return `${(n / 1e3).toFixed(1)}K`;
  return String(n);
}

/** Session totals from the persisted turns; segments without data are omitted.
 *  ``now`` (Unix seconds) adds the elapsed part of an in-flight LLM call.
 *  ``history`` supplies pre-aggregated totals for ``messages[0 .. history.end - 1]``
 *  while older pages remain unloaded. */
export function sessionStats(messages: Message[], now?: number, history?: HistoryStatsSummary) {
  let runs = 0, steps = 0, llm = 0, tools = 0, ttft = 0, ttftN = 0, genOut = 0, genSec = 0;
  let input = 0, output = 0, cached = 0, usageSeen = false;
  let start = 0;
  if (history && history.end > 0 && history.end <= messages.length) {
    let hasHole = false;
    for (let i = 0; i < history.end; i++) {
      if (!messages[i]) { hasHole = true; break; }
    }
    if (hasHole) {
      start = history.end;
      runs = num(history.runs);
      steps = num(history.steps);
      llm = num(history.llm);
      tools = num(history.tools);
      ttft = num(history.ttft);
      ttftN = num(history.ttft_n);
      genOut = num(history.gen_out);
      genSec = num(history.gen_sec);
      input = num(history.input);
      output = num(history.output);
      cached = num(history.cached);
      usageSeen = !!history.usage_seen;
    }
  }
  for (let i = start; i < messages.length; i++) {
    const m = messages[i];
    if (m?.role !== 'assistant') continue;
    runs += 1;
    const turns = m.turns ?? [];
    if (m.page_stub && m.stats) {
      const s = m.stats;
      steps += num(s.steps); llm += num(s.llm); tools += num(s.tools);
      ttft += num(s.ttft); ttftN += num(s.ttft_n);
      genOut += num(s.gen_out); genSec += num(s.gen_sec);
      input += num(s.input); output += num(s.output); cached += num(s.cached);
      usageSeen ||= s.usage_seen;
      continue;
    }
    steps += turns.length;
    if (isLegacyAcpAggregate(m, turns)) {
      let mTools = 0;
      for (const t of turns) for (const tool of t.tools ?? []) mTools += num(tool.seconds);
      const last = turns[turns.length - 1];
      const sec = num(last.llm?.seconds), first = last.llm?.ttft;
      tools += mTools;
      llm += Math.max(0, sec - mTools);
      if (now != null && inFlight(m, last)) llm += Math.max(0, now - last.llm!.started!);
      if (typeof first === 'number') { ttft += first; ttftN += 1; }
      if (last.usage) {
        const u = normalizeUsage(last.usage);
        usageSeen = true;
        input += num(u.input); output += num(u.output); cached += num(u.cache_read);
      }
      continue;
    }
    let turnUsage = false;
    for (const t of turns) {
      for (const tool of t.tools ?? []) tools += num(tool.seconds);
      const sec = num(t.llm?.seconds), first = t.llm?.ttft;
      llm += sec;
      if (now != null && inFlight(m, t)) llm += Math.max(0, now - t.llm!.started!);
      if (typeof first === 'number') { ttft += first; ttftN += 1; }
      if (t.usage) {
        const u = normalizeUsage(t.usage);
        turnUsage = usageSeen = true;
        input += num(u.input); output += num(u.output); cached += num(u.cache_read);
        const gen = sec - (typeof first === 'number' ? first : 0);
        if (sec > 0 && gen > 0) { genOut += num(u.output); genSec += gen; }
      }
    }
    if (!turnUsage && m.usage) {
      const u = normalizeUsage(m.usage);
      usageSeen = true;
      input += num(u.input); output += num(u.output); cached += num(u.cache_read);
    }
  }
  const groups: string[][] = [];
  if (runs) groups.push([T(`${runs} 轮`, `${runs} runs`), T(`${steps} 步`, `${steps} steps`)]);
  const time: string[] = [];
  if (llm > 0) time.push(`LLM ${duration(llm)}`);
  if (tools > 0) time.push(T(`工具调用 ${duration(tools)}`, `Tools ${duration(tools)}`));
  if (time.length) groups.push(time);
  const model: string[] = [];
  if (ttftN) model.push(`TTFT ${(ttft / ttftN).toFixed(1)}s`);
  if (genSec > 0) model.push(`${(genOut / genSec).toFixed(1)} tok/s`);
  if (model.length) { model[0] = T('模型 ', 'Model ') + model[0]; groups.push(model); }
  if (usageSeen && input > 0) groups.push([T(`缓存命中 ${Math.round((cached / input) * 100)}%`, `Cache hit ${Math.round((cached / input) * 100)}%`)]);
  if (usageSeen) groups.push([T(`输入 ${tokens(input)}`, `In ${tokens(input)}`), T(`输出 ${tokens(output)}`, `Out ${tokens(output)}`)]);
  return groups;
}

export function SessionStats({ messages, history }: { messages: Message[]; history?: HistoryStatsSummary }) {
  const live = messages.some(m => (m?.turns ?? []).some(t => inFlight(m, t)));
  const now = useNow(live);
  const groups = sessionStats(messages, live ? now : undefined, history);
  if (!groups.length) return null;
  return (
    <div className="gah-stats" aria-label={T('会话统计', 'Session stats')}>
      {groups.map((g, i) => (
        <span key={i} className="gah-stats-group">
          {i > 0 && <span className="gah-stats-sep" aria-hidden="true">|</span>}
          <span>{g.join(' · ')}</span>
        </span>
      ))}
    </div>
  );
}
