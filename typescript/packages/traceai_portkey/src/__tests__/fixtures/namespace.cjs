const assert = require('node:assert/strict');
const { createRequire } = require('node:module');
const { pathToFileURL } = require('node:url');
const { PortkeyInstrumentation } = require('../../../dist/src');
const { InMemorySpanExporter, SimpleSpanProcessor, BasicTracerProvider } = require('@opentelemetry/sdk-trace-base');
const exporter = new InMemorySpanExporter();
const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
// Leave the require hook off: an ES module application has no such hook.
const inst = new PortkeyInstrumentation({ instrumentationConfig: { enabled: false } });
globalThis.fetch = async () => new Response(JSON.stringify({
  id: 'synthetic', model: 'synthetic-model',
  choices: [{ message: { role: 'assistant', content: 'hello' } }],
}), { headers: { 'content-type': 'application/json' } });
(async () => {
  const sdk = await import(pathToFileURL(createRequire(process.argv[2]).resolve('portkey-ai')).href);
  const { Portkey } = sdk;
  inst.enable();
  inst.setTracerProvider(provider);
  try {
    inst.manuallyInstrument(sdk);
    inst.manuallyInstrument(sdk);
    assert.equal(sdk.Portkey, Portkey);
    const client = new Portkey({ apiKey: 'synthetic-key', baseURL: 'http://localhost:9999' });
    const call = () => client.chat.completions.create({ model: 'synthetic-model', messages: [] });
    await call();
    // The other resources live on prototypes of their own; a real client must reach each patch.
    const others = [
      [client.completions, { model: 'synthetic-model', prompt: 'hi' }],
      [client.embeddings, { model: 'synthetic-model', input: 'hi' }],
      [client.responses, { model: 'synthetic-model', input: 'hi' }],
    ].filter(([resource]) => typeof resource?.create === 'function');
    assert.ok(others.length >= 2);
    for (const [resource, params] of others) await resource.create(params);
    const count = 1 + others.length;
    assert.equal(exporter.getFinishedSpans().length, count);
    assert.equal(new Set(exporter.getFinishedSpans().map(span => span.name)).size, count);
    inst.disable();
    await call();
    assert.equal(exporter.getFinishedSpans().length, count);
    console.log('namespace tracing passed');
  } finally { inst.disable(); await provider.shutdown(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
