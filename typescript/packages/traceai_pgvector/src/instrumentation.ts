import {
  InstrumentationBase,
  InstrumentationConfig,
  InstrumentationNodeModuleDefinition,
} from "@opentelemetry/instrumentation";
import { context, trace, SpanKind, SpanStatusCode } from "@opentelemetry/api";
import { FITracer, generateTraceConfig, TraceConfigOptions } from "@traceai/fi-core";
import { isVectorOnlyQuery, queryAttributes } from "./queryAttributes";

const VERSION = "0.2.0"; // x-release-please-version

type QueryFunction = (this: any, ...args: any[]) => any;
type QueryPrototype = { query: QueryFunction };
type Patch = { original: QueryFunction; wrapper: QueryFunction };
const owners = new WeakMap<QueryPrototype, PgVectorInstrumentation>();
const patched = new Set<QueryPrototype>();

function canAssign(object: object, key: string): boolean {
  for (let target: object | null = object; target; target = Object.getPrototypeOf(target)) {
    const descriptor = Object.getOwnPropertyDescriptor(target, key);
    if (descriptor) {
      if (!("value" in descriptor)) return typeof descriptor.set === "function";
      return !!descriptor.writable && (target === object || Object.isExtensible(object));
    }
  }
  return Object.isExtensible(object);
}

export function isPatched(): boolean {
  return patched.size > 0;
}

export interface PgVectorInstrumentationConfig extends InstrumentationConfig {
  /** Capture SQL (up to 1000 characters). Off by default; hideInputs/hideInputText override it. */
  captureQueries?: boolean;
  /** @deprecated Alias for captureQueries, retained for older README examples. */
  captureStatements?: boolean;
  /** @deprecated Raw parameter capture is not supported. This option has no effect. */
  captureParameters?: boolean;
  /** @deprecated Vector contents are never captured. This option has no effect. */
  captureQueryVectors?: boolean;
  /** @deprecated Vector contents are never captured. This option has no effect. */
  captureResultVectors?: boolean;
  /** Trace only vector queries; every other query runs without a span. */
  vectorOnly?: boolean;
}

export class PgVectorInstrumentation extends InstrumentationBase<PgVectorInstrumentationConfig> {
  private _traceConfig?: TraceConfigOptions;
  // Lazily initialized: InstrumentationBase can call enable/patch in its constructor.
  private _patches?: Map<QueryPrototype, Patch>;
  private _manualModules?: Set<any>;

  constructor({ instrumentationConfig, traceConfig }: {
    instrumentationConfig?: PgVectorInstrumentationConfig;
    traceConfig?: TraceConfigOptions;
  } = {}) {
    super("@traceai/pgvector", VERSION, { ...instrumentationConfig });
    this._traceConfig = traceConfig;
  }

  public override getConfig(): PgVectorInstrumentationConfig {
    return super.getConfig();
  }

  public override setConfig(config: PgVectorInstrumentationConfig): void {
    super.setConfig(config);
  }

  /** True when only vector queries are traced. */
  public get vectorOnly(): boolean {
    return this.getConfig().vectorOnly === true;
  }

  protected init() {
    return new InstrumentationNodeModuleDefinition(
      "pg", [">=8.0.0 <9"], this.patch.bind(this), this.unpatch.bind(this)
    );
  }

  public override enable(): void {
    super.enable();
    this._manualModules?.forEach((module) => this.patch(module));
  }

  public override disable(): void {
    super.disable();
    this._patches?.forEach((_, prototype) => this.restore(prototype));
  }

  public manuallyInstrument(pgModule: any): void {
    (this._manualModules ??= new Set()).add(pgModule);
    if (this.isEnabled()) this.patch(pgModule);
  }

  private patch(moduleExports: any) {
    const prototype = (moduleExports.Client ?? moduleExports.default?.Client)?.prototype as QueryPrototype | undefined;
    if (!prototype || typeof prototype.query !== "function" || owners.has(prototype)) return moduleExports;
    // Another pg instrumentation may be active too: each records its own span.
    const original = prototype.query;
    const instrumentation = this;
    const wrapper: QueryFunction = function (...args) {
      if (!instrumentation.isEnabled()) return original.apply(this, args);
      return instrumentation.wrapQuery(this, original, args);
    };
    prototype.query = wrapper;
    (this._patches ??= new Map()).set(prototype, { original, wrapper });
    owners.set(prototype, this);
    patched.add(prototype);
    // Pool.query delegates to Client.query. Wrapping it too duplicates execution spans.
    return moduleExports;
  }

  private unpatch(moduleExports: any) {
    this.restore((moduleExports.Client ?? moduleExports.default?.Client)?.prototype);
    return moduleExports;
  }

  private restore(prototype?: QueryPrototype): void {
    if (!prototype) return;
    const patch = this._patches?.get(prototype);
    if (!patch) return;
    // Do not overwrite a wrapper installed by somebody else after ours.
    if (prototype.query === patch.wrapper) prototype.query = patch.original;
    this._patches!.delete(prototype);
    owners.delete(prototype);
    patched.delete(prototype);
  }

  private warn(message: string, error: unknown): void {
    try { this._diag.warn(message, error); } catch { /* The logger belongs to the application and can throw. */ }
  }

  /** Sends the query once, whatever happens to its span. */
  private wrapQuery(receiver: any, original: QueryFunction, given: any[]): any {
    let observed: ReturnType<PgVectorInstrumentation["observe"]>;
    try {
      observed = this.observe(receiver, given);
    } catch (error) {
      this.warn("A query is not traced", error);
    }
    if (!observed) return original.apply(receiver, given);
    const { args, parent, span, finish, returnsPromise } = observed;
    try {
      const result = context.with(trace.setSpan(parent, span), () => original.apply(receiver, args));
      if (returnsPromise && result && typeof result.then === "function") {
        return result.then(
          (value: any) => { finish(undefined, value); return value; },
          (error: any) => { finish(error); throw error; }
        );
      }
      return result;
    } catch (error) {
      finish(error);
      throw error;
    }
  }

  /** Starts the span of a query, and gives the arguments with which the query reports its end. Undefined: not traced. */
  private observe(receiver: any, given: any[]) {
    const args = [...given];
    const query = args[0];
    const submittable = query != null && typeof query.submit === "function";
    // pg gives an existing Submittable callback precedence, then values, then callback.
    const callbackIndex = submittable
      ? (typeof query.callback === "function" ? -1
        : typeof args[1] === "function" ? 1
        : typeof args[2] === "function" ? 2 : -1)
      : (typeof args[2] === "function" ? 2 : typeof args[1] === "function" ? 1 : -1);
    const callback = submittable && typeof query.callback === "function" ? query.callback
      : callbackIndex >= 0 ? args[callbackIndex] : query?.callback;
    const hasCallback = typeof callback === "function";
    const readTimeout = submittable && (query.query_timeout || receiver?.connectionParameters?.query_timeout);
    // pg's timeout path invokes a captured callback instead of emitting end/error.
    // Older pg versions call that callback even when none was supplied (and throw).
    // Give emitter-only queries a callback for the timeout path, while retaining
    // emit observation for queries that complete by emitting end/error.
    const cannotObserveTimeout = readTimeout && !hasCallback && !canAssign(query, "callback");
    if (submittable && ((!hasCallback && typeof query.emit !== "function") ||
        !canAssign(query, hasCallback ? "callback" : "emit") || cannotObserveTimeout)) {
      return undefined;
    }

    // Do not mutate reusable or frozen query config objects.
    let copy: any;
    if (hasCallback && callbackIndex < 0 && !submittable) {
      copy = Object.create(Object.getPrototypeOf(query), {
        ...Object.getOwnPropertyDescriptors(query),
        callback: { value: callback, writable: true, enumerable: true, configurable: true },
      });
      try {
        // A getter of the class can need a private field, and the copy has none.
        for (const key of ["text", "values", "name", "types", "rowMode"]) if (!Object.prototype.hasOwnProperty.call(query, key)) void copy[key];
      } catch {
        return undefined;
      }
    }

    const text = typeof query === "string" ? query : typeof query?.text === "string" ? query.text : "";
    if (this.vectorOnly && !isVectorOnlyQuery(text)) return undefined;
    const values = Array.isArray(args[1]) ? args[1] : query?.values;
    const { name, attributes } = queryAttributes(text, values);
    const traceConfig = generateTraceConfig(this._traceConfig);
    const config = this.getConfig();
    if ((config.captureQueries ?? config.captureStatements) && !traceConfig.hideInputs && !traceConfig.hideInputText && text) {
      attributes["db.statement"] = text.length > 1000 ? text.slice(0, 1000) + "..." : text;
    }
    // Resolve the current tracer/provider and privacy policy, including env settings.
    const tracer = new FITracer({ tracer: this.tracer, traceConfig });
    const parent = context.active();
    const span = tracer.startSpan(name, { kind: SpanKind.CLIENT, attributes }, parent);
    let ended = false;
    let restore = () => {};
    const finish = (error?: any, result?: any) => {
      if (ended) return;
      ended = true;
      // An error here must not keep the result from the application.
      try {
        restore();
        if (error) {
          span.recordException(error);
          span.setStatus({ code: SpanStatusCode.ERROR, message: error?.message });
        } else {
          if (Array.isArray(result?.rows)) span.setAttribute("db.response.returned_rows", result.rows.length);
          if (typeof result?.rowCount === "number") span.setAttribute("db.response.affected_rows", result.rowCount);
          span.setStatus({ code: SpanStatusCode.OK });
        }
        span.end();
      } catch (failure) {
        this.warn("The span of a query is not complete", failure);
      }
    };

    if (hasCallback) {
      const wrapped: QueryFunction = function (...callbackArgs) {
        finish(callbackArgs[0], callbackArgs[1]);
        // Complete telemetry before user code; a callback throw is not a DB failure.
        return context.with(parent, () => callback.apply(this, callbackArgs));
      };
      if (submittable) {
        const descriptor = Object.getOwnPropertyDescriptor(query, "callback");
        query.callback = wrapped;
        restore = () => {
          if (query.callback === wrapped) {
            if (callbackIndex >= 0) query.callback = callback;
            else if (descriptor) Object.defineProperty(query, "callback", descriptor);
            else delete query.callback;
          }
        };
      } else if (callbackIndex >= 0) {
        args[callbackIndex] = wrapped;
      } else {
        copy.callback = wrapped;
        args[0] = copy;
      }
    } else if (submittable) {
      const originalEmit = query.emit;
      const descriptor = Object.getOwnPropertyDescriptor(query, "emit");
      const wrappedEmit: QueryFunction = function (event, ...eventArgs) {
        if (event === "end") finish(undefined, eventArgs[0]);
        else if (event === "error") finish(eventArgs[0]);
        // Unlike adding an error listener, this preserves unhandled-error throws.
        return context.with(parent, () => originalEmit.call(this, event, ...eventArgs));
      };
      query.emit = wrappedEmit;
      const callbackDescriptor = readTimeout ? Object.getOwnPropertyDescriptor(query, "callback") : undefined;
      const timeoutCallback: QueryFunction = (error, result) => finish(error, result);
      if (readTimeout) query.callback = timeoutCallback;
      restore = () => {
        if (query.emit === wrappedEmit) {
          if (descriptor) Object.defineProperty(query, "emit", descriptor);
          else delete query.emit;
        }
        // If pg has replaced the callback with its timer wrapper, leave it alone:
        // that wrapper owns clearing the timer and handling late completions.
        if (readTimeout && query.callback === timeoutCallback) {
          if (callbackDescriptor) Object.defineProperty(query, "callback", callbackDescriptor);
          else delete query.callback;
        }
      };
    }
    return { args, parent, span, finish, returnsPromise: !hasCallback && !submittable };
  }
}

export default PgVectorInstrumentation;
