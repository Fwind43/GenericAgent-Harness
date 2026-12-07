// Run with: node --test tests/update-status.test.mjs (from frontend/ after npm ci).
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { build } from 'esbuild';
import { fileURLToPath } from 'node:url';

const built = await build({
  stdin: { contents: "export { installLabel, phaseText } from './components/updateStatus';", resolveDir: fileURLToPath(new URL('../src/', import.meta.url)), loader: 'ts' },
  bundle: true, write: false, platform: 'node', format: 'esm',
  plugins: [{ name: 'i18n-stub', setup(b) {
    b.onResolve({ filter: /^\.\.\/i18n$/ }, args => ({ path: args.path, namespace: 'i18n-stub' }));
    b.onLoad({ filter: /.*/, namespace: 'i18n-stub' }, () => ({ contents: 'export const T = (zh, en) => en;' }));
  } }],
});
const { installLabel, phaseText } = await import(`data:text/javascript;base64,${Buffer.from(built.outputFiles[0].text).toString('base64')}`);
const base = { phase: 'latest', kind: null, version: null, error: null, shellUpdate: null };

// Issue #11: only a desktop shell update (code up to date) rendered "Code null is available".
test('shell-only update never renders null or offers a code update', () => {
  for (const shellUpdate of [
    { version: '0.1.23', kind: 'manual', required: false },
    { version: '0.1.23', kind: 'shell', required: false },
    { version: '0.1.23', kind: 'manual', required: true },
  ]) {
    for (const phase of ['latest', 'available']) { // 'available' = state from shells before the fix
      const s = { ...base, phase, shellUpdate };
      for (const installable of [true, false]) {
        const text = phaseText(s, installable);
        assert.doesNotMatch(text, /null|undefined/, text);
        assert.doesNotMatch(text, /^Code (\S+ )?is available/, text);
        assert.match(text, /0\.1\.23/, text);
      }
      assert.equal(installLabel(s), null);
    }
  }
  assert.match(phaseText({ ...base, shellUpdate: { version: '0.1.23', kind: 'shell', required: false } }, true), /^Code is up to date/);
});

test('available states with a version keep their text and button', () => {
  assert.equal(phaseText({ ...base, phase: 'available', kind: 'app', version: '0.1.23' }, true), 'Code 0.1.23 is available');
  assert.equal(installLabel({ ...base, phase: 'available', kind: 'app', version: '0.1.23' }), 'Update code');
  assert.equal(installLabel({ ...base, phase: 'available', kind: 'code', version: '0.1.23' }), 'Update code');
  assert.equal(phaseText({ ...base, phase: 'available', kind: 'manual', version: '0.1.23' }, false), 'Desktop shell 0.1.23 is available; download the installer manually');
  assert.equal(installLabel({ ...base, phase: 'available', kind: 'manual', version: '0.1.23' }), 'Download desktop installer');
  assert.equal(phaseText({ ...base, phase: 'available', kind: 'shell', version: '0.1.23' }, true), 'Desktop shell 0.1.23 is available');
  assert.equal(installLabel({ ...base, phase: 'available', kind: 'shell', version: '0.1.23' }), 'Update desktop shell');
  assert.equal(phaseText({ ...base, phase: 'latest' }, true), 'Code and desktop shell are up to date');
  assert.equal(installLabel({ ...base, phase: 'latest' }), null);
});
