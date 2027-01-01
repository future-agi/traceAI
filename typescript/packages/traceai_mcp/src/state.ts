import type { MCPInstrumentation } from "./mcp";
import type { Operations } from "./operations";

export interface SharedPatch {
  target: object;
  owners: Set<MCPInstrumentation>;
  restore(): void;
}

// CJS and ESM entrypoints (and duplicate installed copies) must agree on ownership.
// Weak collections do not retain transports or patched functions on their own.
interface PatchState {
  methods: WeakMap<object, SharedPatch>;
  operations: WeakMap<object, Operations>;
  modules: Map<string, Map<object, Set<MCPInstrumentation>>>;
}
const key = Symbol.for("@traceai/mcp.transport-patches.v1");
const root = globalThis as unknown as Record<symbol, PatchState | undefined>;
const state = root[key] ?? {
  methods: new WeakMap<object, SharedPatch>(),
  operations: new WeakMap<object, Operations>(),
  modules: new Map<string, Map<object, Set<MCPInstrumentation>>>(),
};
if (!root[key]) Object.defineProperty(root, key, { value: state });
export const patchedModules = state.modules;
export const wrappedMethods = state.methods;
export const transportOperations = state.operations;
