import type { Message, Turn } from './types';

// A failed model call is stored twice: as the last turn's reply ("!!!Error: ...") and inside
// ``message.error``. The status line already shows the latter, so the echo is not repeated.
export const echoesError = (m: Message, text?: string) =>
  m.status === 'error' && !!m.error && !!text?.trim() && m.error.includes(text.trim());

/** Turns to display: the last reply is cleared when it only repeats the error; an emptied turn is dropped. */
export function shownTurns(m: Message, turns: Turn[]): Turn[] {
  const fin = turns.at(-1);
  if (!fin || !echoesError(m, fin.reply)) return turns;
  const rest = turns.slice(0, -1);
  return fin.tools?.length || fin.thinking?.trim() ? [...rest, { ...fin, reply: '' }] : rest;
}

/** A failed reply with nothing to show but its error line. */
export const isBareFailure = (m: Message) => m.role === 'assistant' && m.status === 'error'
  && !shownTurns(m, (m.turns ?? []).filter(Boolean)).length && (!m.text?.trim() || echoesError(m, m.text));

export interface FailureRun { first: number; last: number; size: number }
/**
 * Runs of at least ``min`` bare failures that follow each other on screen (messages that render
 * nothing are skipped). Every member index maps to its run; only the last one stays expanded.
 */
export function failureRuns(messages: Message[], hidden: (m: Message) => boolean, min = 3): Map<number, FailureRun> {
  const out = new Map<number, FailureRun>();
  let run: number[] = [];
  const flush = () => {
    if (run.length >= min) { const info = { first: run[0], last: run[run.length - 1], size: run.length }; run.forEach(i => out.set(i, info)); }
    run = [];
  };
  messages.forEach((m, i) => {
    if (!m || hidden(m)) return;
    if (isBareFailure(m)) run.push(i); else flush();
  });
  flush();
  return out;
}
