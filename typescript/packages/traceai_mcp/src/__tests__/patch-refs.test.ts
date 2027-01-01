import { runInNewContext } from "node:vm";
import { setFlagsFromString } from "node:v8";
import { MCPInstrumentation } from "../mcp";

setFlagsFromString("--expose-gc");
const gc = runInNewContext("gc") as () => void;
const tick = () => new Promise<void>((resolve) => setImmediate(resolve));

// A server whose connect is not inherited from an instrumented prototype, as
// with a framework-owned server created per request.
class PerRequestServer {
  async connect(_transport: unknown) {}
}

test("per-request servers do not accumulate dead weak references", async () => {
  const instrumentation = new MCPInstrumentation();
  const rounds = 20;
  const perRound = 200;
  for (let round = 0; round < rounds; round++) {
    for (let i = 0; i < perRound; i++) {
      instrumentation.instrumentServer(new PerRequestServer() as never);
    }
    // WeakRef targets stay alive until the current job ends.
    await tick();
    gc();
  }
  const refs = (instrumentation as unknown as { patchRefs: Set<WeakRef<object>> })
    .patchRefs;
  // Without pruning this is rounds * perRound (4000).
  expect(refs.size).toBeLessThan(perRound * 3);
  instrumentation.disable();
  expect(refs.size).toBe(0);
});

test("disable still restores live per-instance server patches", () => {
  const instrumentation = new MCPInstrumentation();
  const servers = Array.from({ length: 150 }, () => new PerRequestServer());
  for (const server of servers) instrumentation.instrumentServer(server as never);
  for (const server of servers) {
    expect(Object.prototype.hasOwnProperty.call(server, "connect")).toBe(true);
  }
  instrumentation.disable();
  for (const server of servers) {
    expect(Object.prototype.hasOwnProperty.call(server, "connect")).toBe(false);
  }
});
