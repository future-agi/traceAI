/**
 * ConverseStream answers with typed events instead of one response. This rebuilds the
 * response they describe, so a streamed call gets the attributes of a Converse call.
 */
import { Span } from "@opentelemetry/api";
import {
  ContentBlock,
  ConverseResponse,
  ConverseStreamOutput,
} from "@aws-sdk/client-bedrock-runtime";
import { isObjectWithStringKeys, type TraceConfigOptions } from "@traceai/fi-core";
import { extractConverseResponseAttributes } from "./converse-response-attributes";
import {
  INCOMPLETE_TOOL_ARGUMENTS,
  type StreamEventObserver,
} from "./invoke-model-streaming-response-attributes";

interface StreamedBlock {
  text?: string;
  reasoning?: string;
  tool?: { toolUseId?: string; name?: string; input: string };
}

function toolInput(input: string): unknown {
  if (!input) return {};
  try {
    return JSON.parse(input);
  } catch {
    return INCOMPLETE_TOOL_ARGUMENTS;
  }
}

function contentBlock({ text, reasoning, tool }: StreamedBlock): ContentBlock | undefined {
  if (tool) {
    return {
      toolUse: { toolUseId: tool.toolUseId, name: tool.name, input: toolInput(tool.input) },
    } as ContentBlock;
  }
  if (reasoning !== undefined) {
    return { reasoningContent: { reasoningText: { text: reasoning } } };
  }
  return text === undefined ? undefined : { text };
}

/** Guardrail traces are not kept: they can quote the request. */
export function observeConverseEvents({
  span,
  traceConfig,
}: {
  span: Span;
  traceConfig?: TraceConfigOptions;
}): StreamEventObserver {
  const blocks = new Map<number, StreamedBlock>();
  let role: string | undefined;
  let stopReason: string | undefined;
  let metadata: { usage?: unknown; metrics?: unknown } | undefined;
  const block = (index: number | undefined): StreamedBlock => {
    const key = index ?? 0;
    const existing = blocks.get(key);
    if (existing) return existing;
    const created: StreamedBlock = {};
    blocks.set(key, created);
    return created;
  };

  return {
    onEvent(value) {
      if (!isObjectWithStringKeys(value)) return;
      const event = value as unknown as ConverseStreamOutput;
      if (event.messageStart) role = event.messageStart.role;
      if (event.contentBlockStart?.start?.toolUse) {
        const { toolUseId, name } = event.contentBlockStart.start.toolUse;
        block(event.contentBlockStart.contentBlockIndex).tool = { toolUseId, name, input: "" };
      }
      if (event.contentBlockDelta?.delta) {
        const { delta, contentBlockIndex } = event.contentBlockDelta;
        const target = block(contentBlockIndex);
        if (delta.text !== undefined) target.text = (target.text ?? "") + delta.text;
        if (delta.toolUse) {
          target.tool ??= { input: "" };
          target.tool.input += delta.toolUse.input ?? "";
        }
        if (delta.reasoningContent?.text !== undefined) {
          target.reasoning = (target.reasoning ?? "") + delta.reasoningContent.text;
        }
      }
      if (event.messageStop) stopReason = event.messageStop.stopReason;
      if (event.metadata) {
        metadata = { usage: event.metadata.usage, metrics: event.metadata.metrics };
      }
    },
    onFinish() {
      if (role === undefined && blocks.size === 0 && !metadata) return;
      const content = [...blocks.entries()]
        .sort(([a], [b]) => a - b)
        .map(([, streamed]) => contentBlock(streamed))
        .filter((item): item is ContentBlock => item !== undefined);
      extractConverseResponseAttributes({
        span,
        response: {
          output: { message: { role: role ?? "assistant", content } },
          stopReason,
          ...metadata,
        } as ConverseResponse,
        traceConfig,
      });
    },
  };
}
