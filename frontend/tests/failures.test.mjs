// Run with: node --test tests/failures.test.mjs (from frontend/ after npm ci).
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { build } from 'esbuild';
import { fileURLToPath } from 'node:url';

const built = await build({
  stdin: { contents: "export * from './failures';", resolveDir: fileURLToPath(new URL('../src/', import.meta.url)) },
  bundle: true, write: false, platform: 'node', format: 'esm',
});
const { echoesError, shownTurns, isBareFailure, failureRuns } = await import(`data:text/javascript;base64,${Buffer.from(built.outputFiles[0].text).toString('base64')}`);

const ERR = '!!!Error: HTTP 502 Bad Gateway';
const failed = (extra = {}) => ({ role: 'assistant', status: 'error', error: `Worker failed: ${ERR}`, text: ERR, turns: [{ turn: 1, reply: ERR }], ...extra });
const ok = (text = 'done') => ({ role: 'assistant', status: 'done', text, turns: [{ turn: 1, reply: text }] });
const user = { role: 'user', text: 'go' };
const never = () => false;

test('a reply that only repeats the error counts as an echo', () => {
  assert.equal(echoesError(failed(), ERR), true);
  assert.equal(echoesError(failed(), `  ${ERR}\n`), true);
  assert.equal(echoesError(failed(), 'partial answer'), false);
  assert.equal(echoesError(failed(), ''), false);
  assert.equal(echoesError(failed({ error: '' }), ERR), false);
  assert.equal(echoesError(ok(ERR), ERR), false);
});

test('the echoed last turn is dropped, or kept without its reply when it has tools or thinking', () => {
  const m = failed();
  assert.deepEqual(shownTurns(m, m.turns), []);
  const first = { turn: 1, reply: 'step one' };
  assert.deepEqual(shownTurns(m, [first, { turn: 2, reply: ERR }]), [first]);
  const tools = [{ id: 't', name: 'code_run' }];
  assert.deepEqual(shownTurns(m, [{ turn: 1, reply: ERR, tools }]), [{ turn: 1, reply: '', tools }]);
  assert.deepEqual(shownTurns(m, [{ turn: 1, reply: ERR, thinking: 'hm' }]), [{ turn: 1, reply: '', thinking: 'hm' }]);
});

test('turns are untouched when the last reply is real content or the message did not fail', () => {
  const turns = [{ turn: 1, reply: 'partial answer' }];
  assert.equal(shownTurns(failed(), turns), turns);
  const fine = ok(ERR);
  assert.equal(shownTurns(fine, fine.turns), fine.turns);
  assert.deepEqual(shownTurns(failed(), []), []);
});

test('a bare failure has nothing to show but its error', () => {
  assert.equal(isBareFailure(failed()), true);
  assert.equal(isBareFailure(failed({ turns: undefined, text: '' })), true);
  assert.equal(isBareFailure(failed({ turns: [{ turn: 1, reply: 'partial answer' }], text: 'partial answer' })), false);
  assert.equal(isBareFailure(failed({ turns: [{ turn: 1, reply: ERR, tools: [{ id: 't', name: 'code_run' }] }] })), false);
  assert.equal(isBareFailure(failed({ turns: [], text: 'partial answer' })), false);
  assert.equal(isBareFailure(ok()), false);
  assert.equal(isBareFailure({ ...failed(), role: 'user' }), false);
});

test('three or more failures in a row form one run; shorter streaks do not', () => {
  const runs = failureRuns([user, failed(), failed(), ok(), failed(), failed(), failed(), failed()], never);
  assert.deepEqual([...runs.keys()], [4, 5, 6, 7]);
  assert.deepEqual(runs.get(4), { first: 4, last: 7, size: 4 });
  assert.equal(runs.get(7), runs.get(4));
  assert.equal(failureRuns([failed(), failed()], never).size, 0);
  assert.equal(failureRuns([failed(), failed()], never, 2).size, 2);
});

test('messages that render nothing do not break a run, visible ones do', () => {
  const wake = { role: 'user', text: 'wake', hiddenWake: true };
  const hidden = m => !!m.hiddenWake;
  const joined = failureRuns([failed(), wake, failed(), wake, failed()], hidden);
  assert.deepEqual([...joined.keys()], [0, 2, 4]);
  assert.deepEqual(joined.get(2), { first: 0, last: 4, size: 3 });
  assert.equal(failureRuns([failed(), user, failed(), user, failed()], hidden).size, 0);
});
