const OpenAI = require('openai');
(async () => {
  const client = new OpenAI({ apiKey: 'mock-provider-key', baseURL: process.env.MOCK_URL + '/v1', maxRetries: 0 });
  for (const content of JSON.parse(process.env.TEXTS)) for (const model of ['answer', 'refuse']) {
    const messages = [{ role: 'system', content }, { role: 'user', content: 'go' }, { role: 'assistant', content: null, tool_calls: [{ id: 'call_1', type: 'function', function: { name: 'fetch', arguments: JSON.stringify({ url: content }) } }] }, { role: 'tool', tool_call_id: 'call_1', content }];
    await client.chat.completions.create({ model, messages }).catch(error => { if (error.status !== 400) throw error; });
  }
  console.log('done');
})().catch(e => { console.error(e); process.exitCode = 1; });
