import { register, ProjectType, FITracer } from '@traceai/fi-core';
import { tanStackOtelOptions } from '@traceai/fi-core/tanstack';

const provider = register({ projectName: 'captured-texts', projectType: ProjectType.OBSERVE, batch: false, setGlobalTracerProvider: false });
const app = provider.getTracer('shop'), mcp = provider.getTracer('@traceai/mcp');
const tracers = { before: app, mcp, 'mcp-fi': new FITracer({ tracer: mcp }), tanstack: tanStackOtelOptions(provider.getTracer('chat'), { captureContent: true }).tracer, after: app };
for (const [name, tracer] of Object.entries(tracers)) {
  const span = tracer.startSpan(name);
  span.setAttribute('output.value', process.env.TEXT);
  span.addEvent('message', { content: process.env.TEXT });
  span.setStatus({ code: 2, message: process.env.TEXT });
  span.end();
}
await provider.forceFlush();
await provider.shutdown();
