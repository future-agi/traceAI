import {
  InstrumentationBase,
  InstrumentationConfig,
  InstrumentationNodeModuleDefinition,
  safeExecuteInTheMiddle,
} from "@opentelemetry/instrumentation";
import {
  diag,
  context,
  trace,
  SpanKind,
  Attributes,
  SpanStatusCode,
  TracerProvider,
} from "@opentelemetry/api";
import { VERSION } from "./version";
import {
  SemanticConventions,
  FISpanKind,
  MimeType,
  LLMProvider,
} from "@traceai/fi-semantic-conventions";
import { isTracingSuppressed } from "@opentelemetry/core";
import {
  FITracer,
  safelyJSONStringify,
  TraceConfigOptions,
  TraceConfig,
  generateTraceConfig,
} from "@traceai/fi-core";

const MODULE_NAME = "@huggingface/inference";

const patchedInstrumentations = new Set<HuggingFaceInstrumentation>();
const CLIENT_CONSTRUCTORS = new Set([
  "InferenceClient", "HfInference", "InferenceClientEndpoint", "HfInferenceEndpoint",
]);
const PATCHABLE_METHODS = [
  "textGeneration",
  "textGenerationStream",
  "chatCompletion",
  "chatCompletionStream",
  "featureExtraction",
  "summarization",
  "translation",
  "questionAnswering",
] as const;

type PrototypePatch = {
  proto: Record<string, unknown>;
  key: string;
  descriptor: PropertyDescriptor;
  replacement: unknown;
};

/** Whether an enabled instrumentor has wrapped a module or client. */
export function isPatched() {
  return patchedInstrumentations.size > 0;
}

// Type definitions for HuggingFace Inference SDK
interface HFTextGenerationInput {
  model?: string;
  inputs: string;
  parameters?: {
    max_new_tokens?: number;
    temperature?: number;
    top_p?: number;
    top_k?: number;
    repetition_penalty?: number;
    stop_sequences?: string[];
    return_full_text?: boolean;
    [key: string]: unknown;
  };
}

interface HFTextGenerationOutput {
  generated_text: string;
}

interface HFToolCall {
  id?: string;
  type?: string;
  function: { name?: string; arguments?: string };
}

interface HFChatMessage {
  role: "system" | "user" | "assistant" | "tool";
  content?: string | null;
  tool_calls?: HFToolCall[];
  tool_call_id?: string;
}

interface HFChatCompletionInput {
  model?: string;
  messages: HFChatMessage[];
  max_tokens?: number;
  temperature?: number;
  top_p?: number;
  stop?: string[];
  stream?: boolean;
  [key: string]: unknown;
}

interface HFChatCompletionOutput {
  choices: Array<{
    index: number;
    message: HFChatMessage;
    finish_reason: string;
  }>;
  created: number;
  id: string;
  model: string;
  usage?: {
    prompt_tokens: number;
    completion_tokens: number;
    total_tokens: number;
  };
}

interface HFFeatureExtractionInput {
  model?: string;
  inputs: string | string[];
}

interface HFSummarizationInput {
  model?: string;
  inputs: string;
  parameters?: {
    max_length?: number;
    min_length?: number;
    [key: string]: unknown;
  };
}

interface HFSummarizationOutput {
  summary_text: string;
}

interface HFTranslationInput {
  model?: string;
  inputs: string;
}

interface HFTranslationOutput {
  translation_text: string;
}

interface HFQuestionAnsweringInput {
  model?: string;
  inputs: {
    question: string;
    context: string;
  };
}

interface HFQuestionAnsweringOutput {
  answer: string;
  score: number;
  start: number;
  end: number;
}

/**
 * @param instrumentationConfig The config for the instrumentation
 * @param traceConfig The FI trace configuration for masking sensitive information
 */
export class HuggingFaceInstrumentation extends InstrumentationBase {
  private fiTracer!: FITracer;
  private _traceConfig?: TraceConfigOptions;
  private resolvedTraceConfig!: TraceConfig;
  private readonly clients = new WeakMap<object, object>();
  private hasWrappedClients = false;
  private readonly constructors = new WeakMap<object, object>();
  private readonly prototypeOriginals = new WeakMap<Function, Function>();
  private readonly moduleSources = new WeakMap<Record<string, unknown>, Record<string, unknown>>();
  private readonly modules = new Map<Record<string, unknown>, {
    source: Record<string, unknown>;
    wrapped: Record<string, unknown>;
    originals: Map<string, PropertyDescriptor>;
    replacements: Map<string, unknown>;
    prototypePatches: PrototypePatch[];
  }>();

  constructor({
    instrumentationConfig,
    traceConfig,
  }: {
    instrumentationConfig?: InstrumentationConfig;
    traceConfig?: TraceConfigOptions;
  } = {}) {
    super(
      "@traceai/huggingface",
      VERSION,
      Object.assign({}, instrumentationConfig),
    );
    this._traceConfig = traceConfig;
    this.refreshTracer();
  }

  public override enable(): void {
    super.enable();
    this.refreshTracer();
    if (this.modules?.size || this.hasWrappedClients) patchedInstrumentations.add(this);
  }

  public override setTracerProvider(provider: TracerProvider): void {
    super.setTracerProvider(provider);
    this.refreshTracer();
  }

  private refreshTracer(): void {
    this.resolvedTraceConfig = generateTraceConfig(this._traceConfig);
    this.fiTracer = new FITracer({ tracer: this.tracer, traceConfig: this.resolvedTraceConfig });
  }

  public override disable(): void {
    super.disable();
    // OTel does not know about modules patched through manuallyInstrument().
    for (const module of this.modules?.keys() ?? []) this.unpatch(module);
    patchedInstrumentations.delete(this);
  }

  public readonly instrumentationName = "@traceai/huggingface";

  protected init() {
    const module = new InstrumentationNodeModuleDefinition(
      "@huggingface/inference",
      [">=2.0.0"],
      this.patch.bind(this),
      this.unpatch.bind(this),
    );
    return module;
  }

  /**
   * Use the returned module, especially with ESM/read-only exports. Mutable
   * CommonJS exports are also patched in place for existing callers.
   */
  manuallyInstrument<T extends Record<string, unknown>>(module: T): T {
    return this.patch(module) as T;
  }

  /** Wrap an already-created client without changing its immutable task methods. */
  instrumentClient<T extends object>(client: T): T {
    return this.wrapClient(client);
  }

  private wrapClient<T extends object>(client: T, subclassBase?: object): T {
    const existing = this.clients.get(client);
    if (existing) return existing as T;
    const instrumentation = this;
    const methods = new Map<PropertyKey, { original: unknown; wrapped: unknown }>();
    // A proxy of client itself cannot replace a nonconfigurable, nonwritable
    // property. Inherit from it instead; instanceof and the SDK receiver survive.
    const target = Object.create(client);
    const isSubclassMember = (key: PropertyKey): boolean => {
      if (!subclassBase) return false;
      for (let proto = Object.getPrototypeOf(client); proto && proto !== subclassBase; proto = Object.getPrototypeOf(proto)) {
        if (Object.prototype.hasOwnProperty.call(proto, key)) return true;
      }
      return false;
    };
    const wrapped = new Proxy(target, {
      get(_target, key) {
        // A subclass initializes public fields on the shadow target and private
        // brands on the returned proxy, not on the underlying SDK client.
        const own = Object.getOwnPropertyDescriptor(target, key);
        const clientOwn = Object.getOwnPropertyDescriptor(client, key);
        const receiver = own ? target : isSubclassMember(key) ? wrapped : client;
        const original = own ? Reflect.get(target, key, target) : Reflect.get(client, key, receiver);
        if (typeof original !== "function" || key === "constructor") return original;
        const unwrapped = instrumentation.prototypeOriginals.get(original) ?? original;
        const cached = methods.get(key);
        if (cached && cached.original === unwrapped) return cached.wrapped;
        const bound = unwrapped.bind(receiver);
        const factory = typeof key === "string"
          ? instrumentation.getWrapperForMethod(key, instrumentation) : null;
        const method = key === "endpoint"
          ? (...args: unknown[]) => instrumentation.instrumentClient(bound(...args))
          : factory ? factory(bound) : bound;
        methods.set(key, { original: unwrapped, wrapped: method });
        return method;
      },
      set(_target, key, value, receiver) {
        if (Object.prototype.hasOwnProperty.call(target, key)) {
          return Reflect.set(target, key, value, receiver);
        }
        if (isSubclassMember(key)) {
          // Private brands live on the returned proxy for subclasses created
          // from the wrapped constructor. Accessor setters need that receiver.
          for (let proto = Object.getPrototypeOf(client); proto && proto !== subclassBase; proto = Object.getPrototypeOf(proto)) {
            const descriptor = Object.getOwnPropertyDescriptor(proto, key);
            if (descriptor) {
              return "set" in descriptor
                ? Reflect.set(client, key, value, wrapped)
                : Reflect.set(target, key, value, target);
            }
          }
        }
        return Reflect.set(client, key, value, client);
      },
    }) as T;
    this.clients.set(client, wrapped);
    this.clients.set(wrapped, wrapped);
    this.hasWrappedClients = true;
    if (this.isEnabled()) patchedInstrumentations.add(this);
    return wrapped;
  }

  private wrapConstructor(original: Function): Function {
    const existing = this.constructors.get(original);
    if (existing) return existing as Function;
    const instrumentation = this;
    const wrapped: Function = new Proxy(original, {
      construct(target, args, newTarget): object {
        return instrumentation.wrapClient(
          Reflect.construct(target, args, newTarget),
          newTarget === wrapped || newTarget === target ? undefined : target.prototype,
        );
      },
    });
    this.constructors.set(original, wrapped);
    this.constructors.set(wrapped, wrapped);
    return wrapped;
  }

  private patch(module: Record<string, unknown>) {
    module = this.moduleSources.get(module) ?? module;
    const existing = this.modules.get(module);
    if (existing) return existing.wrapped;
    const wrapped: Record<string, unknown> = Object.create(Object.getPrototypeOf(module));
    const originals = new Map<string, PropertyDescriptor>();
    const replacements = new Map<string, unknown>();
    const prototypePatches: PrototypePatch[] = [];
    for (const key of Object.getOwnPropertyNames(module)) {
      const original = module[key];
      const factory = this.getWrapperForMethod(key, this);
      let value: unknown = original;
      if (typeof original === "function") {
        if (CLIENT_CONSTRUCTORS.has(key)) {
          value = this.wrapConstructor(original);
          this.patchPrototype(original, prototypePatches);
        } else if (factory) {
          value = factory(original.bind(module));
        }
      }
      Object.defineProperty(wrapped, key, { value, enumerable: true, configurable: true, writable: true });
      if (value === original) continue;
      replacements.set(key, value);
      const descriptor = Object.getOwnPropertyDescriptor(module, key)!;
      // CJS 4.x exports are configurable. ESM namespaces and older SDK exports
      // are immutable, so their caller must use the returned facade.
      try {
        if (descriptor.configurable) {
          Object.defineProperty(module, key, { value, enumerable: descriptor.enumerable, configurable: true, writable: true });
          originals.set(key, descriptor);
        } else if (descriptor.writable && Reflect.set(module, key, value)) {
          originals.set(key, descriptor);
        }
      } catch (error) {
        // Export mutation is best effort; the returned wrapper still works.
        diag.debug(`${MODULE_NAME}: could not replace export ${key}; using the returned wrapper`, error);
      }
    }
    if (replacements.size === 0 && prototypePatches.length === 0) return module;
    Object.defineProperty(wrapped, "fiPatched", { get: () => this.isEnabled(), configurable: true });
    const record = { source: module, wrapped, originals, replacements, prototypePatches };
    this.modules.set(module, record);
    this.modules.set(wrapped, record);
    this.moduleSources.set(wrapped, module);
    if (this.isEnabled()) patchedInstrumentations.add(this);
    if (originals.size < replacements.size) {
      diag.debug(`${MODULE_NAME}: use the module returned by manuallyInstrument() for read-only exports`);
    }
    return wrapped;
  }

  private patchPrototype(ctor: Function, prototypePatches: PrototypePatch[]) {
    const proto = (ctor as { prototype?: Record<string, unknown> }).prototype;
    if (!proto || typeof proto !== "object") return;
    for (const method of PATCHABLE_METHODS) {
      const descriptor = Object.getOwnPropertyDescriptor(proto, method);
      if (!descriptor || typeof descriptor.value !== "function") continue;
      if (this.prototypeOriginals.has(descriptor.value)) continue;
      const factory = this.getWrapperForMethod(method, this);
      if (!factory) continue;
      const wrappedMethod = factory(descriptor.value);
      try {
        if (descriptor.configurable) {
          Object.defineProperty(proto, method, {
            value: wrappedMethod,
            enumerable: descriptor.enumerable,
            configurable: true,
            writable: true,
          });
          this.prototypeOriginals.set(wrappedMethod, descriptor.value);
          prototypePatches.push({ proto, key: method, descriptor, replacement: wrappedMethod });
        } else if (descriptor.writable && Reflect.set(proto, method, wrappedMethod)) {
          this.prototypeOriginals.set(wrappedMethod, descriptor.value);
          prototypePatches.push({ proto, key: method, descriptor, replacement: wrappedMethod });
        }
      } catch (error) {
        diag.debug(`${MODULE_NAME}: could not patch prototype method ${method}`, error);
      }
    }
  }

  private getWrapperForMethod(method: string, instrumentation: HuggingFaceInstrumentation) {
    switch (method) {
      case "textGenerationStream":
        return this.createStreamingWrapper(instrumentation, false);
      case "textGeneration":
        return this.createTextGenerationWrapper(instrumentation);
      case "chatCompletion":
        return this.createChatCompletionWrapper(instrumentation);
      case "chatCompletionStream":
        return this.createChatCompletionStreamWrapper(instrumentation);
      case "featureExtraction":
        return this.createFeatureExtractionWrapper(instrumentation);
      case "summarization":
        return this.createSummarizationWrapper(instrumentation);
      case "translation":
        return this.createTranslationWrapper(instrumentation);
      case "questionAnswering":
        return this.createQuestionAnsweringWrapper(instrumentation);
      default:
        return null;
    }
  }

  /**
   * Creates a wrapper for textGeneration
   */
  private createTextGenerationWrapper(instrumentation: HuggingFaceInstrumentation) {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    return (original: any): any => {
      return function patchedTextGeneration(
        this: unknown,
        args: HFTextGenerationInput,
        ...options: unknown[]
      ) {
        if (!args || !instrumentation.isEnabled() || isTracingSuppressed(context.active())) {
          return original.apply(this, [args, ...options]);
        }
        const span = instrumentation.fiTracer.startSpan(
          `HuggingFace Text Generation`,
          {
            kind: SpanKind.INTERNAL,
            attributes: {
              [SemanticConventions.FI_SPAN_KIND]: FISpanKind.LLM,
              [SemanticConventions.LLM_MODEL_NAME]: args.model ?? "unknown",
              [SemanticConventions.INPUT_VALUE]: args.inputs,
              [SemanticConventions.INPUT_MIME_TYPE]: MimeType.TEXT,
              // Parameters can contain request text (e.g. stop sequences).
              ...(!instrumentation.resolvedTraceConfig.hideInputs && !instrumentation.resolvedTraceConfig.hideInputText
                ? { [SemanticConventions.LLM_INVOCATION_PARAMETERS]: JSON.stringify(args.parameters ?? {}) }
                : {}),
              [SemanticConventions.LLM_PROVIDER]: LLMProvider.HUGGINGFACE,
              [SemanticConventions.GEN_AI_OPERATION_NAME]: "text_completion",
              ...(!instrumentation.resolvedTraceConfig.hideInputs && !instrumentation.resolvedTraceConfig.hideInputText
                ? { [`${SemanticConventions.LLM_PROMPTS}.0`]: args.inputs } : {}),
              [SemanticConventions.RAW_INPUT]: safelyJSONStringify(safeInput(args)) ?? "",
            },
          },
        );

        const execContext = context.active();
        const execPromise = safeExecuteInTheMiddle(
          () => {
            return context.with(trace.setSpan(execContext, span), () => {
              return original.apply(this, [args, ...options]);
            });
          },
          (error) => {
            if (error) {
              span.recordException(error);
              span.setStatus({ code: SpanStatusCode.ERROR, message: error.message });
              span.end();
            }
          },
        );

        const wrappedPromise = (execPromise as Promise<HFTextGenerationOutput>).then((result) => {
          span.setAttributes({
            [SemanticConventions.OUTPUT_VALUE]: result?.generated_text,
            [SemanticConventions.OUTPUT_MIME_TYPE]: MimeType.TEXT,
            [SemanticConventions.RAW_OUTPUT]: safelyJSONStringify(result) ?? "",
          });
          span.setStatus({ code: SpanStatusCode.OK });
          span.end();
          return result;
        }).catch((error: Error) => {
          span.recordException(error);
          span.setStatus({ code: SpanStatusCode.ERROR, message: error.message });
          span.end();
          throw error;
        });

        return context.bind(execContext, wrappedPromise) as Promise<HFTextGenerationOutput>;
      };
    };
  }

  /**
   * Creates a wrapper for chatCompletion
   */
  private createChatCompletionWrapper(instrumentation: HuggingFaceInstrumentation) {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    return (original: any): any => {
      return function patchedChatCompletion(
        this: unknown,
        args: HFChatCompletionInput,
        ...options: unknown[]
      ) {
        if (!args || !instrumentation.isEnabled() || isTracingSuppressed(context.active())) {
          return original.apply(this, [args, ...options]);
        }
        const span = instrumentation.fiTracer.startSpan(
          `HuggingFace Chat Completion`,
          {
            kind: SpanKind.INTERNAL,
            attributes: {
              [SemanticConventions.FI_SPAN_KIND]: FISpanKind.LLM,
              [SemanticConventions.LLM_MODEL_NAME]: args.model ?? "unknown",
              [SemanticConventions.INPUT_VALUE]: safelyJSONStringify(safeInput(args)) ?? "",
              [SemanticConventions.INPUT_MIME_TYPE]: MimeType.JSON,
              [SemanticConventions.LLM_PROVIDER]: LLMProvider.HUGGINGFACE,
              [SemanticConventions.GEN_AI_OPERATION_NAME]: "chat",
              ...readAttributes(() => getChatInputMessagesAttributes(args)),
              [SemanticConventions.RAW_INPUT]: safelyJSONStringify(safeInput(args)) ?? "",
            },
          },
        );

        const execContext = context.active();
        const execPromise = safeExecuteInTheMiddle(
          () => {
            return context.with(trace.setSpan(execContext, span), () => {
              return original.apply(this, [args, ...options]);
            });
          },
          (error) => {
            if (error) {
              span.recordException(error);
              span.setStatus({ code: SpanStatusCode.ERROR, message: error.message });
              span.end();
            }
          },
        );

        const wrappedPromise = (execPromise as Promise<HFChatCompletionOutput>).then((result) => {
          span.setAttributes({
            [SemanticConventions.OUTPUT_VALUE]: JSON.stringify(result),
            [SemanticConventions.OUTPUT_MIME_TYPE]: MimeType.JSON,
            [SemanticConventions.LLM_MODEL_NAME]: result?.model,
            [SemanticConventions.GEN_AI_RESPONSE_MODEL]: result?.model,
            [SemanticConventions.GEN_AI_RESPONSE_ID]: result?.id,
            ...readAttributes(() => ({
              [SemanticConventions.GEN_AI_RESPONSE_FINISH_REASONS]: safelyJSONStringify(result.choices.map(c => c.finish_reason)) ?? "[]",
            })),
            ...readAttributes(() => getChatOutputMessagesAttributes(result)),
            ...readAttributes(() => getUsageAttributes(result)),
            [SemanticConventions.RAW_OUTPUT]: safelyJSONStringify(result) ?? "",
          });
          span.setStatus({ code: SpanStatusCode.OK });
          span.end();
          return result;
        }).catch((error: Error) => {
          span.recordException(error);
          span.setStatus({ code: SpanStatusCode.ERROR, message: error.message });
          span.end();
          throw error;
        });

        return context.bind(execContext, wrappedPromise) as Promise<HFChatCompletionOutput>;
      };
    };
  }

  private createChatCompletionStreamWrapper(instrumentation: HuggingFaceInstrumentation) {
    return this.createStreamingWrapper(instrumentation, true);
  }

  private createStreamingWrapper(instrumentation: HuggingFaceInstrumentation, chat: boolean) {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    return (original: any) => function (this: unknown, ...args: any[]) {
      const receiver = this;
      const parent = context.active();
      // Keep the SDK's synchronous AsyncIterable API, including for-await without
      // an await. Start lazily so an unconsumed iterator does not leak a span.
      return (async function* () {
        if (!args[0] || !instrumentation.isEnabled() || isTracingSuppressed(parent)) {
          yield* await original.apply(receiver, args);
          return;
        }
        const input = args[0];
        const span = instrumentation.fiTracer.startSpan(
          chat ? "HuggingFace Chat Completion Stream" : "HuggingFace Text Generation Stream",
          { kind: SpanKind.INTERNAL, attributes: {
            [SemanticConventions.FI_SPAN_KIND]: FISpanKind.LLM,
            [SemanticConventions.LLM_MODEL_NAME]: input.model ?? "unknown",
            [SemanticConventions.LLM_PROVIDER]: LLMProvider.HUGGINGFACE,
            [SemanticConventions.GEN_AI_OPERATION_NAME]: chat ? "chat" : "text_completion",
            [SemanticConventions.INPUT_VALUE]: chat ? safelyJSONStringify(safeInput(input)) ?? "" : input.inputs,
            [SemanticConventions.INPUT_MIME_TYPE]: chat ? MimeType.JSON : MimeType.TEXT,
            [SemanticConventions.RAW_INPUT]: safelyJSONStringify(safeInput(input)) ?? "",
            ...(chat ? readAttributes(() => getChatInputMessagesAttributes(input)) : {}),
          } }, parent,
        );
        const active = trace.setSpan(parent, span);
        let iterator: AsyncIterator<any> | undefined;
        let complete = false;
        let content = "";
        // The span is written once, at the end: each write is checked for credentials.
        const collected: Attributes = {};
        const chatMessages = new Map<number, { index: number; role: string; content: string; calls: Map<number, HFToolCall> }>();
        try {
          const stream = await context.with(active, () => original.apply(receiver, args));
          iterator = stream[Symbol.asyncIterator]();
          while (true) {
            const item = await context.with(active, () => iterator!.next());
            if (item.done) { complete = true; break; }
            const chunk = item.value;
            try {
              if (chat) {
                for (const choice of chunk.choices ?? []) {
                  const index = choice.index ?? 0;
                  const message = chatMessages.get(index) ?? { index, role: "assistant", content: "", calls: new Map<number, HFToolCall>() };
                  if (choice.delta?.role) message.role = choice.delta.role;
                  message.content += choice.delta?.content ?? "";
                  appendToolCalls(message.calls, choice.delta?.tool_calls);
                  chatMessages.set(index, message);
                }
                for (const [key, value] of Object.entries(getUsageAttributes(chunk))) if (value != null) collected[key] = value;
                if (chunk.model) collected[SemanticConventions.GEN_AI_RESPONSE_MODEL] = chunk.model;
                if (chunk.id) collected[SemanticConventions.GEN_AI_RESPONSE_ID] = chunk.id;
              } else {
                content = chunk.generated_text ?? (content + (chunk.token?.text ?? chunk.choices?.[0]?.text ?? ""));
              }
            } catch { /* Recording must not change what the client delivers. */ }
            yield chunk;
          }
          span.setStatus({ code: SpanStatusCode.OK });
        } catch (error) {
          span.recordException(error as Error);
          span.setStatus({ code: SpanStatusCode.ERROR, message: (error as Error).message });
          throw error;
        } finally {
          try {
            if (!complete && iterator?.return) {
              await context.with(active, () => iterator!.return!());
            }
          } catch (error) {
            span.recordException(error as Error);
            span.setStatus({ code: SpanStatusCode.ERROR, message: (error as Error).message });
            throw error;
          } finally {
            span.setAttributes({ ...collected, ...readAttributes(() => {
              const messages = [...chatMessages.values()].sort((a, b) => a.index - b.index).map(({ calls, ...message }) => ({
                ...message,
                ...(calls.size ? { tool_calls: [...calls].sort(([a], [b]) => a - b).map(([, call]) => call) } : {}),
              }));
              // One plain text is the output itself. Several choices, or an answer that
              // is only a tool call, need the messages.
              const asJson = chat && (messages.length > 1 || (messages.length === 1 && !messages[0].content && "tool_calls" in messages[0]));
              return {
                [SemanticConventions.OUTPUT_VALUE]: chat
                  ? asJson ? JSON.stringify(messages.length > 1 ? messages : messages[0]) : messages[0]?.content ?? ""
                  : content,
                [SemanticConventions.OUTPUT_MIME_TYPE]: asJson ? MimeType.JSON : MimeType.TEXT,
                ...(chat ? { [SemanticConventions.LLM_OUTPUT_MESSAGES]: safelyJSONStringify(messages) ?? "[]" } : {}),
              };
            }) });
            span.end();
          }
        }
      })();
    };
  }

  /**
   * Creates a wrapper for featureExtraction (embeddings)
   */
  private createFeatureExtractionWrapper(instrumentation: HuggingFaceInstrumentation) {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    return (original: any): any => {
      return function patchedFeatureExtraction(
        this: unknown,
        args: HFFeatureExtractionInput,
        ...options: unknown[]
      ) {
        if (!args || !instrumentation.isEnabled() || isTracingSuppressed(context.active())) {
          return original.apply(this, [args, ...options]);
        }
        const inputTexts = Array.isArray(args.inputs) ? args.inputs : [args.inputs];

        const span = instrumentation.fiTracer.startSpan(
          `HuggingFace Feature Extraction`,
          {
            kind: SpanKind.INTERNAL,
            attributes: {
              [SemanticConventions.FI_SPAN_KIND]: FISpanKind.EMBEDDING,
              [SemanticConventions.EMBEDDING_MODEL_NAME]: args.model ?? "unknown",
              [SemanticConventions.INPUT_VALUE]: safelyJSONStringify(safeInput(args)) ?? "",
              [SemanticConventions.INPUT_MIME_TYPE]: MimeType.JSON,
              [SemanticConventions.LLM_PROVIDER]: LLMProvider.HUGGINGFACE,
              [SemanticConventions.GEN_AI_OPERATION_NAME]: "embeddings",
              ...(!instrumentation.resolvedTraceConfig.hideInputs ? getEmbeddingInputAttributes(inputTexts) : {}),
              [SemanticConventions.RAW_INPUT]: safelyJSONStringify(safeInput(args)) ?? "",
            },
          },
        );

        const execContext = context.active();
        const execPromise = safeExecuteInTheMiddle(
          () => {
            return context.with(trace.setSpan(execContext, span), () => {
              return original.apply(this, [args, ...options]);
            });
          },
          (error) => {
            if (error) {
              span.recordException(error);
              span.setStatus({ code: SpanStatusCode.ERROR, message: error.message });
              span.end();
            }
          },
        );

        const wrappedPromise = (execPromise as Promise<number[] | number[][]>).then((result) => {
          span.setAttributes({
            [SemanticConventions.OUTPUT_VALUE]: JSON.stringify(result),
            [SemanticConventions.OUTPUT_MIME_TYPE]: MimeType.JSON,
            ...(!instrumentation.resolvedTraceConfig.hideOutputs ? readAttributes(() => getEmbeddingOutputAttributes(result, inputTexts.length)) : {}),
            [SemanticConventions.RAW_OUTPUT]: safelyJSONStringify(result) ?? "",
          });
          span.setStatus({ code: SpanStatusCode.OK });
          span.end();
          return result;
        }).catch((error: Error) => {
          span.recordException(error);
          span.setStatus({ code: SpanStatusCode.ERROR, message: error.message });
          span.end();
          throw error;
        });

        return context.bind(execContext, wrappedPromise) as Promise<number[] | number[][]>;
      };
    };
  }

  /**
   * Creates a wrapper for summarization
   */
  private createSummarizationWrapper(instrumentation: HuggingFaceInstrumentation) {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    return (original: any): any => {
      return function patchedSummarization(
        this: unknown,
        args: HFSummarizationInput,
        ...options: unknown[]
      ) {
        if (!args || !instrumentation.isEnabled() || isTracingSuppressed(context.active())) {
          return original.apply(this, [args, ...options]);
        }
        const span = instrumentation.fiTracer.startSpan(
          `HuggingFace Summarization`,
          {
            kind: SpanKind.INTERNAL,
            attributes: {
              [SemanticConventions.FI_SPAN_KIND]: FISpanKind.LLM,
              [SemanticConventions.LLM_MODEL_NAME]: args.model ?? "unknown",
              [SemanticConventions.INPUT_VALUE]: args.inputs,
              [SemanticConventions.INPUT_MIME_TYPE]: MimeType.TEXT,
              // Parameters can contain request text (e.g. stop sequences).
              ...(!instrumentation.resolvedTraceConfig.hideInputs && !instrumentation.resolvedTraceConfig.hideInputText
                ? { [SemanticConventions.LLM_INVOCATION_PARAMETERS]: JSON.stringify(args.parameters ?? {}) }
                : {}),
              [SemanticConventions.LLM_PROVIDER]: LLMProvider.HUGGINGFACE,
              [SemanticConventions.RAW_INPUT]: safelyJSONStringify(safeInput(args)) ?? "",
            },
          },
        );

        const execContext = context.active();
        const execPromise = safeExecuteInTheMiddle(
          () => {
            return context.with(trace.setSpan(execContext, span), () => {
              return original.apply(this, [args, ...options]);
            });
          },
          (error) => {
            if (error) {
              span.recordException(error);
              span.setStatus({ code: SpanStatusCode.ERROR, message: error.message });
              span.end();
            }
          },
        );

        const wrappedPromise = (execPromise as Promise<HFSummarizationOutput>).then((result) => {
          span.setAttributes({
            [SemanticConventions.OUTPUT_VALUE]: result?.summary_text,
            [SemanticConventions.OUTPUT_MIME_TYPE]: MimeType.TEXT,
            [SemanticConventions.RAW_OUTPUT]: safelyJSONStringify(result) ?? "",
          });
          span.setStatus({ code: SpanStatusCode.OK });
          span.end();
          return result;
        }).catch((error: Error) => {
          span.recordException(error);
          span.setStatus({ code: SpanStatusCode.ERROR, message: error.message });
          span.end();
          throw error;
        });

        return context.bind(execContext, wrappedPromise) as Promise<HFSummarizationOutput>;
      };
    };
  }

  /**
   * Creates a wrapper for translation
   */
  private createTranslationWrapper(instrumentation: HuggingFaceInstrumentation) {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    return (original: any): any => {
      return function patchedTranslation(
        this: unknown,
        args: HFTranslationInput,
        ...options: unknown[]
      ) {
        if (!args || !instrumentation.isEnabled() || isTracingSuppressed(context.active())) {
          return original.apply(this, [args, ...options]);
        }
        const span = instrumentation.fiTracer.startSpan(
          `HuggingFace Translation`,
          {
            kind: SpanKind.INTERNAL,
            attributes: {
              [SemanticConventions.FI_SPAN_KIND]: FISpanKind.LLM,
              [SemanticConventions.LLM_MODEL_NAME]: args.model ?? "unknown",
              [SemanticConventions.INPUT_VALUE]: args.inputs,
              [SemanticConventions.INPUT_MIME_TYPE]: MimeType.TEXT,
              [SemanticConventions.LLM_PROVIDER]: LLMProvider.HUGGINGFACE,
              [SemanticConventions.RAW_INPUT]: safelyJSONStringify(safeInput(args)) ?? "",
            },
          },
        );

        const execContext = context.active();
        const execPromise = safeExecuteInTheMiddle(
          () => {
            return context.with(trace.setSpan(execContext, span), () => {
              return original.apply(this, [args, ...options]);
            });
          },
          (error) => {
            if (error) {
              span.recordException(error);
              span.setStatus({ code: SpanStatusCode.ERROR, message: error.message });
              span.end();
            }
          },
        );

        const wrappedPromise = (execPromise as Promise<HFTranslationOutput>).then((result) => {
          span.setAttributes({
            [SemanticConventions.OUTPUT_VALUE]: result?.translation_text,
            [SemanticConventions.OUTPUT_MIME_TYPE]: MimeType.TEXT,
            [SemanticConventions.RAW_OUTPUT]: safelyJSONStringify(result) ?? "",
          });
          span.setStatus({ code: SpanStatusCode.OK });
          span.end();
          return result;
        }).catch((error: Error) => {
          span.recordException(error);
          span.setStatus({ code: SpanStatusCode.ERROR, message: error.message });
          span.end();
          throw error;
        });

        return context.bind(execContext, wrappedPromise) as Promise<HFTranslationOutput>;
      };
    };
  }

  /**
   * Creates a wrapper for questionAnswering
   */
  private createQuestionAnsweringWrapper(instrumentation: HuggingFaceInstrumentation) {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    return (original: any): any => {
      return function patchedQuestionAnswering(
        this: unknown,
        args: HFQuestionAnsweringInput,
        ...options: unknown[]
      ) {
        if (!args || !instrumentation.isEnabled() || isTracingSuppressed(context.active())) {
          return original.apply(this, [args, ...options]);
        }
        const span = instrumentation.fiTracer.startSpan(
          `HuggingFace Question Answering`,
          {
            kind: SpanKind.INTERNAL,
            attributes: {
              [SemanticConventions.FI_SPAN_KIND]: FISpanKind.LLM,
              [SemanticConventions.LLM_MODEL_NAME]: args.model ?? "unknown",
              [SemanticConventions.INPUT_VALUE]: JSON.stringify(args.inputs),
              [SemanticConventions.INPUT_MIME_TYPE]: MimeType.JSON,
              [SemanticConventions.LLM_PROVIDER]: LLMProvider.HUGGINGFACE,
              [SemanticConventions.RAW_INPUT]: safelyJSONStringify(safeInput(args)) ?? "",
            },
          },
        );

        const execContext = context.active();
        const execPromise = safeExecuteInTheMiddle(
          () => {
            return context.with(trace.setSpan(execContext, span), () => {
              return original.apply(this, [args, ...options]);
            });
          },
          (error) => {
            if (error) {
              span.recordException(error);
              span.setStatus({ code: SpanStatusCode.ERROR, message: error.message });
              span.end();
            }
          },
        );

        const wrappedPromise = (execPromise as Promise<HFQuestionAnsweringOutput>).then((result) => {
          span.setAttributes({
            [SemanticConventions.OUTPUT_VALUE]: result?.answer,
            [SemanticConventions.OUTPUT_MIME_TYPE]: MimeType.TEXT,
            [SemanticConventions.RAW_OUTPUT]: safelyJSONStringify(result) ?? "",
          });
          span.setStatus({ code: SpanStatusCode.OK });
          span.end();
          return result;
        }).catch((error: Error) => {
          span.recordException(error);
          span.setStatus({ code: SpanStatusCode.ERROR, message: error.message });
          span.end();
          throw error;
        });

        return context.bind(execContext, wrappedPromise) as Promise<HFQuestionAnsweringOutput>;
      };
    };
  }

  private unpatch(module: Record<string, unknown>) {
    const record = this.modules.get(module);
    if (!record) return;
    for (const [key, descriptor] of record.originals) {
      if (record.source[key] === record.replacements.get(key)) {
        Object.defineProperty(record.source, key, descriptor);
      }
    }
    for (const patch of record.prototypePatches) {
      if (patch.proto[patch.key] === patch.replacement) {
        if (patch.descriptor.configurable) {
          Object.defineProperty(patch.proto, patch.key, patch.descriptor);
        } else if (patch.descriptor.writable) {
          Reflect.set(patch.proto, patch.key, patch.descriptor.value);
        }
      }
    }
    this.modules.delete(record.source);
    this.modules.delete(record.wrapped);
    if (!this.modules.size) patchedInstrumentations.delete(this);
  }
}

/** Builds span attributes. A request or an answer in another shape is traced without them; it never fails the call. */
function readAttributes(read: () => Attributes): Attributes {
  try {
    return read();
  } catch (error) {
    diag.debug("@traceai/huggingface: could not record part of a call", error);
    return {};
  }
}

/** Do not export credentials accepted by the SDK's standalone task functions. */
function safeInput(input: object): object {
  const { accessToken: _token, apiKey: _key, headers: _headers, endpointUrl: _endpointUrl, ...rest } = input as Record<string, unknown>;
  return rest;
}

type HFToolCallFragment = Partial<HFToolCall> & { index?: number };

/**
 * Joins streamed tool-call fragments by the provider's index; providers send the
 * arguments in pieces. Older client types declare one object instead of a list.
 */
function appendToolCalls(
  calls: Map<number, HFToolCall>,
  fragments: HFToolCallFragment | HFToolCallFragment[] | null | undefined,
): void {
  const list = Array.isArray(fragments) ? fragments : [fragments];
  list.forEach((fragment, position) => {
    if (!fragment || typeof fragment !== "object") return;
    const index = fragment.index ?? position;
    const call = calls.get(index) ?? { type: "function", function: { name: "", arguments: "" } };
    if (fragment.id) call.id = fragment.id;
    if (fragment.type) call.type = fragment.type;
    call.function.name += fragment.function?.name ?? "";
    call.function.arguments += fragment.function?.arguments ?? "";
    calls.set(index, call);
  });
}

/**
 * Gets input message attributes for chat requests (JSON blob)
 */
function getChatInputMessagesAttributes(request: HFChatCompletionInput): Attributes {
  const serialized = request.messages.map((message) => {
    const obj: Record<string, unknown> = { role: message.role };
    if (message.content) {
      obj.content = message.content;
    }
    if (message.tool_calls?.length) obj.tool_calls = message.tool_calls;
    if (message.tool_call_id) obj.tool_call_id = message.tool_call_id;
    return obj;
  });
  return { [SemanticConventions.LLM_INPUT_MESSAGES]: safelyJSONStringify(serialized) ?? "[]" };
}

/**
 * Gets output message attributes from chat response (JSON blob)
 */
function getChatOutputMessagesAttributes(response: HFChatCompletionOutput): Attributes {
  const messages = response.choices.map(choice => {
    const msg: Record<string, unknown> = { index: choice.index, role: choice.message.role };
    if (choice.message.content) msg.content = choice.message.content;
    if (choice.message.tool_calls?.length) msg.tool_calls = choice.message.tool_calls;
    return msg;
  });
  return { [SemanticConventions.LLM_OUTPUT_MESSAGES]: safelyJSONStringify(messages) ?? "[]" };
}

/**
 * Gets usage attributes from chat response
 */
function getUsageAttributes(response: HFChatCompletionOutput): Attributes {
  if (response.usage) {
    return {
      [SemanticConventions.LLM_TOKEN_COUNT_COMPLETION]: response.usage.completion_tokens,
      [SemanticConventions.LLM_TOKEN_COUNT_PROMPT]: response.usage.prompt_tokens,
      [SemanticConventions.LLM_TOKEN_COUNT_TOTAL]: response.usage.total_tokens,
    };
  }
  return {};
}

/**
 * Gets embedding input attributes
 */
function getEmbeddingInputAttributes(texts: string[]): Attributes {
  return texts.reduce((acc: Attributes, text, index) => {
    acc[`${SemanticConventions.EMBEDDING_EMBEDDINGS}.${index}.${SemanticConventions.EMBEDDING_TEXT}`] = text;
    return acc;
  }, {});
}

/**
 * Gets embedding output attributes
 */
function getEmbeddingOutputAttributes(result: number[] | number[][], inputCount: number): Attributes {
  const attributes: Attributes = {};

  // Handle both single embedding and batch embeddings
  if (inputCount === 1 && !Array.isArray(result[0])) {
    // Single embedding
    attributes[`${SemanticConventions.EMBEDDING_EMBEDDINGS}.0.${SemanticConventions.EMBEDDING_VECTOR}`] =
      JSON.stringify(result);
  } else {
    // Batch embeddings
    (result as number[][]).forEach((embedding, index) => {
      attributes[`${SemanticConventions.EMBEDDING_EMBEDDINGS}.${index}.${SemanticConventions.EMBEDDING_VECTOR}`] =
        JSON.stringify(embedding);
    });
  }

  return attributes;
}
