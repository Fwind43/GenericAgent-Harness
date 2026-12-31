import type { Turn } from './types';

const STANDBY = /^(?:(?:好的?|嗯|我在听|我在|在听|待命中?|继续待命|继续观察|持续观察|监听中|继续监听|等待新?的?(?:指令|输入)|standing by|standby|listening|i'm listening|continue observing|continuing to observe)[\s,，.。!！…~]*)+$/i;
/** A reply that only says the model is waiting; it carries nothing to read. */
export const isStandby = (text?: string) => STANDBY.test((text ?? '').trim());

/** The last real answer, when later turns (standby, or work in progress) would fold it away. */
export function lastAnswer(turns: Turn[], running: boolean): Turn | undefined {
  const last = turns.at(-1);
  if (!last) return undefined;
  const text = last.reply?.trim() ?? '';
  // The first streamed characters cannot tell a standby from an answer yet.
  const undecided = running && text.length < 12;
  if (text && !last.tools.length && !isStandby(text) && !undecided) return undefined;
  if (!running && !isStandby(text)) return undefined;
  return turns.slice(0, -1).findLast(turn => !turn.tools.length && !!turn.reply?.trim() && !isStandby(turn.reply));
}
