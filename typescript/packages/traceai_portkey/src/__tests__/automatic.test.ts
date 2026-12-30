import { execFileSync } from 'node:child_process';
import { mkdtempSync, mkdirSync, symlinkSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve, dirname } from 'node:path';

// Jest virtualizes require() and cannot exercise require-in-the-middle. Use the
// built public entry in a fresh process, with real SDK versions under their true name.
const sdks = ['portkey-floor', 'portkey-v1', 'portkey-v2', 'portkey-ai'];
function run(alias: string, name: string): string {
  const temp = mkdtempSync(join(tmpdir(), 'traceai-portkey-'));
  try {
    mkdirSync(join(temp, 'node_modules'));
    symlinkSync(dirname(require.resolve(`${alias}/package.json`)), join(temp, 'node_modules/portkey-ai'), 'dir');
    const fixture = resolve(__dirname, 'fixtures', name);
    return execFileSync(process.execPath, [fixture, join(temp, 'app.cjs')], { encoding: 'utf8' }).trim();
  } finally { rmSync(temp, { recursive: true, force: true }); }
}
it.each(sdks)('auto-instruments %s through the public entry and preserves subclass construction', alias => {
  expect(run(alias, 'automatic.cjs')).toBe('automatic tracing passed');
});
// Jest cannot create a real module namespace object either.
it.each(sdks)('instruments the ES module namespace of %s', alias => {
  expect(run(alias, 'namespace.cjs')).toBe('namespace tracing passed');
});
