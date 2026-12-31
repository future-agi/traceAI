import { Attributes, diag } from "@opentelemetry/api";
import {
  assertUnreachable,
  isNonEmptyArray,
  isNumber,
  isObject,
  isString,
} from "./typeUtils";
import { isAttributeValue } from "@opentelemetry/core";
import {
  MimeType,
  FISpanKind,
  RetrievalAttributePostfixes,
  SemanticAttributePrefixes,
  SemanticConventions,
} from "@traceai/fi-semantic-conventions";
import { Run } from "@langchain/core/tracers/base";
import {
  LLMMessage,
  LLMMessageFunctionCall,
  LLMMessageToolCalls,
  LLMMessagesAttributes,
  LLMParameterAttributes,
  PromptTemplateAttributes,
  RetrievalDocument,
  TokenCountAttributes,
  ToolAttributes,
} from "./types";
import { withoutMcpCredentials, withSafety } from "@traceai/fi-core";

export const RETRIEVAL_DOCUMENTS =
  `${SemanticAttributePrefixes.retrieval}.${RetrievalAttributePostfixes.documents}` as const;

export const SESSION_ID_KEYS = [
  "session_id",
  "thread_id",
  "conversation_id",
] as const;

/**
 * Handler for any unexpected errors that occur during processing.
 */
const onError = (message: string) => (error: unknown) => {
  diag.warn(
    `TraceAI-LangChain: error processing langchain run, falling back to null. ${message}. ${error}`,
  );
};

const safelyJSONStringify = withSafety({
  fn: JSON.stringify,
  onError: onError("Error stringifying JSON"),
});

/**
 * Flattens a nested object into a single level object with keys as dot-separated paths.
 * Specifies elements in arrays with their index as part of the path.
 * @param attributes - Nested attributes to flatten.
 * @param baseKey - Base key to prepend to all keys.
 * @returns Flattened attributes
 */
function flattenAttributes(
  attributes: Record<string, unknown>,
  baseKey: string = "",
): Attributes {
  const result: Attributes = {};
  for (const key in attributes) {
    const newKey = baseKey ? `${baseKey}.${key}` : key;
    const value = attributes[key];

    if (value == null) {
      continue;
    }

    if (isObject(value)) {
      Object.assign(result, flattenAttributes(value, newKey));
    } else if (Array.isArray(value)) {
      value.forEach((item, index) => {
        if (isObject(item)) {
          Object.assign(result, flattenAttributes(item, `${newKey}.${index}`));
        } else {
          result[`${newKey}.${index}`] = item;
        }
      });
    } else if (isAttributeValue(value)) {
      result[newKey] = value;
    }
  }
  return result;
}

/**
 * Gets the FI span kind based on the langchain run type.
 * @param runType - The langchain run type
 * @returns The FI span kind based on the langchain run type or "UNKNOWN".
 */
function getFISpanKindFromRunType(runType: string) {
  const normalizedRunType = runType.toUpperCase();
  if (normalizedRunType.includes("AGENT")) {
    return FISpanKind.AGENT;
  }

  if (normalizedRunType in FISpanKind) {
    return FISpanKind[normalizedRunType as keyof typeof FISpanKind];
  }
  return FISpanKind.CHAIN;
}

/**
 * Formats the input or output of a langchain run into FI attributes for a span.
 * @param ioConfig - The input or output of a langchain run and the type of IO
 * @param ioConfig.io - The input or output of a langchain run
 * @param ioConfig.ioType - The type of IO
 * @returns The formatted input or output attributes for the span
 */
function formatIO({
  io,
  ioType,
}: {
  io: Run["inputs"] | Run["outputs"];
  ioType: "input" | "output";
}) {
  let valueAttribute: string;
  let mimeTypeAttribute: string;
  switch (ioType) {
    case "input": {
      valueAttribute = SemanticConventions.INPUT_VALUE;
      mimeTypeAttribute = SemanticConventions.INPUT_MIME_TYPE;
      break;
    }
    case "output": {
      valueAttribute = SemanticConventions.OUTPUT_VALUE;
      mimeTypeAttribute = SemanticConventions.OUTPUT_MIME_TYPE;
      break;
    }
    default:
      assertUnreachable(ioType);
  }
  if (io == null) {
    return {};
  }
  const values = Object.values(io);
  if (values.length === 1 && typeof values[0] === "string") {
    return {
      [valueAttribute]: values[0],
      [mimeTypeAttribute]: MimeType.TEXT,
    };
  }

  return {
    [valueAttribute]: safelyJSONStringify(io),
    [mimeTypeAttribute]: MimeType.JSON,
  };
}

/**
 * Gets the role of a message from the langchain message data.
 * @param messageData - The langchain message data to extract the role from
 * @returns The role of the message or null
 */
function getRoleFromMessageData(
  messageData: Record<string, unknown>,
): string | null {
  const messageIds = messageData.lc_id;
  if (!isNonEmptyArray(messageIds)) {
    return null;
  }
  const langchainMessageClass = messageIds[messageIds.length - 1];
  const normalizedLangchainMessageClass = isString(langchainMessageClass)
    ? langchainMessageClass.toLowerCase()
    : "";
  if (normalizedLangchainMessageClass.includes("human")) {
    return "user";
  }
  if (normalizedLangchainMessageClass.includes("ai")) {
    return "assistant";
  }
  if (normalizedLangchainMessageClass.includes("system")) {
    return "system";
  }
  if (normalizedLangchainMessageClass.includes("function")) {
    return "function";
  }
  if (normalizedLangchainMessageClass.includes("tool")) {
    return "tool";
  }
  if (
    normalizedLangchainMessageClass.includes("chat") &&
    isObject(messageData.kwargs) &&
    isString(messageData.kwargs.role)
  ) {
    return messageData.kwargs.role;
  }
  return null;
}

/**
 * Gets the content of a message from the langchain message kwargs.
 * @param messageKwargs - The langchain message kwargs to extract the content from
 * @returns The content of the message or null
 */
function getContentFromMessageData(
  messageKwargs: Record<string, unknown>,
): string | null {
  return isString(messageKwargs.content) ? messageKwargs.content : null;
}

function getFunctionCallDataFromAdditionalKwargs(
  additionalKwargs: Record<string, unknown>,
): LLMMessageFunctionCall {
  const functionCall = additionalKwargs.function_call;
  if (!isObject(functionCall)) {
    return {};
  }
  const functionCallName = isString(functionCall.name)
    ? functionCall.name
    : undefined;
  // Legacy OpenAI function_call uses `arguments`; retain the existing `args`
  // spelling as a fallback for non-standard adapters.
  const functionCallArgs = isString(functionCall.arguments)
    ? functionCall.arguments
    : isString(functionCall.args)
      ? functionCall.args
      : undefined;
  return {
    [SemanticConventions.MESSAGE_FUNCTION_CALL_NAME]: functionCallName,
    [SemanticConventions.MESSAGE_FUNCTION_CALL_ARGUMENTS_JSON]:
      functionCallArgs,
  };
}

/**
 * Formats provider-neutral tool calls or the legacy OpenAI additional kwargs shape.
 * Normalized calls contain object `args`; legacy calls contain string `function.arguments`.
 */
function getToolCallData(
  toolCalls: unknown,
  normalized: boolean,
): LLMMessageToolCalls {
  if (!Array.isArray(toolCalls)) {
    return {};
  }
  const formattedToolCalls = toolCalls.map((toolCall) => {
    if (!isObject(toolCall)) {
      return {};
    }
    const functionCall = normalized ? toolCall : toolCall.function;
    if (!isObject(functionCall)) {
      return {};
    }
    const toolCallName = isString(functionCall.name)
      ? functionCall.name
      : undefined;
    const toolCallArgs = normalized
      ? safelyJSONStringify(functionCall.args) ?? undefined
      : isString(functionCall.arguments)
        ? functionCall.arguments
        : undefined;
    return {
      [SemanticConventions.TOOL_CALL_ID]: isString(toolCall.id) ? toolCall.id : undefined,
      [SemanticConventions.TOOL_CALL_FUNCTION_NAME]: toolCallName,
      [SemanticConventions.TOOL_CALL_FUNCTION_ARGUMENTS_JSON]: toolCallArgs,
    };
  });
  return {
    [SemanticConventions.MESSAGE_TOOL_CALLS]: formattedToolCalls,
  };
}

/**
 * Parses a langchain message into FI attributes.
 * @param messageData - The langchain message data to parse
 * @returns The FI attributes for the message
 */
function parseMessage(messageData: Record<string, unknown>): LLMMessage {
  const message: LLMMessage = {};

  const maybeRole = getRoleFromMessageData(messageData);
  if (maybeRole != null) {
    message[SemanticConventions.MESSAGE_ROLE] = maybeRole;
  }

  const messageKwargs = isObject(messageData.lc_kwargs)
    ? messageData.lc_kwargs
    : messageData;
  const maybeContent = getContentFromMessageData(messageKwargs);
  if (maybeContent != null) {
    message[SemanticConventions.MESSAGE_CONTENT] = maybeContent;
  }
  const toolCallId = isString(messageData.tool_call_id)
    ? messageData.tool_call_id
    : messageKwargs.tool_call_id;
  if (isString(toolCallId)) {
    message[SemanticConventions.MESSAGE_TOOL_CALL_ID] = toolCallId;
  }

  const additionalKwargs: Record<string, unknown> = isObject(messageKwargs.additional_kwargs)
    ? messageKwargs.additional_kwargs
    : {};
  // Runtime fields are authoritative; serialized messages retain these in lc_kwargs.
  // Empty normalized arrays are common defaults on legacy adapters. Fall back in
  // that case, but never append a duplicate legacy copy to normalized calls.
  const normalizedToolCalls = isNonEmptyArray(messageData.tool_calls)
    ? messageData.tool_calls
    : messageKwargs.tool_calls;
  const toolCalls = isNonEmptyArray(normalizedToolCalls)
    ? getToolCallData(normalizedToolCalls, true)
    : getToolCallData(additionalKwargs.tool_calls, false);
  return {
    ...message,
    ...getFunctionCallDataFromAdditionalKwargs(additionalKwargs),
    ...toolCalls,
  };
}

/**
 * Formats the input messages of a langchain run into FI attributes.
 * @param input - The input of a langchain run.
 * @returns The FI attributes for the input messages.
 */
function formatInputMessages(
  input: Run["inputs"],
): LLMMessagesAttributes | null {
  const maybeMessages = input.messages;
  if (!isNonEmptyArray(maybeMessages)) {
    return null;
  }

  // Only support the first 'set' of messages
  const firstMessages = maybeMessages[0];
  if (!isNonEmptyArray(firstMessages)) {
    return null;
  }

  const parsedMessages: LLMMessage[] = [];
  firstMessages.forEach((messageData) => {
    if (!isObject(messageData)) {
      return;
    }
    parsedMessages.push(parseMessage(messageData));
  });

  if (parsedMessages.length > 0) {
    // Convert to JSON blob format for gen_ai.input.messages
    const serialized = parsedMessages.map((msg) => {
      const obj: Record<string, unknown> = {};
      if (msg[SemanticConventions.MESSAGE_ROLE]) obj.role = msg[SemanticConventions.MESSAGE_ROLE];
      if (msg[SemanticConventions.MESSAGE_CONTENT]) obj.content = msg[SemanticConventions.MESSAGE_CONTENT];
      if (msg[SemanticConventions.MESSAGE_TOOL_CALL_ID] != null) obj.tool_call_id = msg[SemanticConventions.MESSAGE_TOOL_CALL_ID];
      if (msg[SemanticConventions.MESSAGE_FUNCTION_CALL_NAME]) {
        obj.function_call = {
          name: msg[SemanticConventions.MESSAGE_FUNCTION_CALL_NAME],
          arguments: msg[SemanticConventions.MESSAGE_FUNCTION_CALL_ARGUMENTS_JSON],
        };
      }
      if (msg[SemanticConventions.MESSAGE_TOOL_CALLS]) {
        obj.tool_calls = msg[SemanticConventions.MESSAGE_TOOL_CALLS]?.map((tc) => ({
          id: tc[SemanticConventions.TOOL_CALL_ID],
          function: {
            name: tc[SemanticConventions.TOOL_CALL_FUNCTION_NAME],
            arguments: tc[SemanticConventions.TOOL_CALL_FUNCTION_ARGUMENTS_JSON],
          },
        }));
      }
      return obj;
    });
    return { [SemanticConventions.LLM_INPUT_MESSAGES]: safelyJSONStringify(serialized) ?? "[]" } as LLMMessagesAttributes;
  }

  return null;
}

/**
 * Gets the first generation of the output of a langchain run.
 * @param output - The output of a langchain run.
 * @returns The first generation of the output or null.
 */
function getFirstOutputGeneration(output: Run["outputs"]) {
  if (!isObject(output)) {
    return null;
  }
  const maybeGenerations = output.generations;
  if (!isNonEmptyArray(maybeGenerations)) {
    return null;
  }
  // Only support the first 'set' of generations
  const firstGeneration = maybeGenerations[0];
  if (!isNonEmptyArray(firstGeneration)) {
    return null;
  }
  return firstGeneration;
}

/**
 * Formats the output messages of a langchain run into FI attributes.
 * @param output - The output of a langchain run.
 * @returns The FI attributes for the output messages.
 */
function formatOutputMessages(
  output: Run["outputs"],
): LLMMessagesAttributes | null {
  const firstGeneration = getFirstOutputGeneration(output);
  if (firstGeneration == null) {
    return null;
  }
  const parsedMessages: LLMMessage[] = [];
  firstGeneration.forEach((generation) => {
    if (!isObject(generation) || !isObject(generation.message)) {
      return;
    }
    parsedMessages.push(parseMessage(generation.message));
  });

  if (parsedMessages.length > 0) {
    // Convert to JSON blob format for gen_ai.output.messages
    const serialized = parsedMessages.map((msg) => {
      const obj: Record<string, unknown> = {};
      if (msg[SemanticConventions.MESSAGE_ROLE]) obj.role = msg[SemanticConventions.MESSAGE_ROLE];
      if (msg[SemanticConventions.MESSAGE_CONTENT]) obj.content = msg[SemanticConventions.MESSAGE_CONTENT];
      if (msg[SemanticConventions.MESSAGE_TOOL_CALL_ID] != null) obj.tool_call_id = msg[SemanticConventions.MESSAGE_TOOL_CALL_ID];
      if (msg[SemanticConventions.MESSAGE_FUNCTION_CALL_NAME]) {
        obj.function_call = {
          name: msg[SemanticConventions.MESSAGE_FUNCTION_CALL_NAME],
          arguments: msg[SemanticConventions.MESSAGE_FUNCTION_CALL_ARGUMENTS_JSON],
        };
      }
      if (msg[SemanticConventions.MESSAGE_TOOL_CALLS]) {
        obj.tool_calls = msg[SemanticConventions.MESSAGE_TOOL_CALLS]?.map((tc) => ({
          id: tc[SemanticConventions.TOOL_CALL_ID],
          function: {
            name: tc[SemanticConventions.TOOL_CALL_FUNCTION_NAME],
            arguments: tc[SemanticConventions.TOOL_CALL_FUNCTION_ARGUMENTS_JSON],
          },
        }));
      }
      return obj;
    });
    return { [SemanticConventions.LLM_OUTPUT_MESSAGES]: safelyJSONStringify(serialized) ?? "[]" } as LLMMessagesAttributes;
  }

  return null;
}

/**
 * Parses a langchain retrieval document into FI attributes.
 * @param document - The langchain retrieval document to parse
 * @returns The FI attributes for the retrieval document
 */
function parseRetrievalDocument(document: unknown) {
  if (!isObject(document)) {
    return null;
  }
  const parsedDocument: RetrievalDocument = {};
  if (isString(document.pageContent)) {
    parsedDocument["document.content"] = document.pageContent;
  }
  if (isObject(document.metadata)) {
    parsedDocument["document.metadata"] =
      safelyJSONStringify(document.metadata) ?? undefined;
  }
  return parsedDocument;
}

/**
 * Formats the retrieval documents of a langchain run into FI attributes.
 * @param run - The langchain run to extract the retrieval documents from
 * @returns The FI attributes for the retrieval documents.
 */
function formatRetrievalDocuments(run: Run) {
  const normalizedRunType = run.run_type.toLowerCase();
  if (normalizedRunType !== "retriever") {
    return null;
  }
  if (!isObject(run.outputs) || !Array.isArray(run.outputs.documents)) {
    return null;
  }
  return {
    [RETRIEVAL_DOCUMENTS]: run.outputs.documents
      .map(parseRetrievalDocument)
      .filter((doc) => doc != null),
  };
}

/**
 * Gets the model name from the langchain run extra data.
 * @param runExtra - The extra data from a langchain run
 * @returns The FI attributes for the model name
 */
function formatLLMParams(
  runExtra: Run["extra"],
): LLMParameterAttributes | null {
  if (!isObject(runExtra) || !isObject(runExtra.invocation_params)) {
    return null;
  }
  const fiParams: LLMParameterAttributes = {};
  const invocationParams = withoutMcpCredentials(runExtra.invocation_params);

  fiParams[SemanticConventions.LLM_INVOCATION_PARAMETERS] =
    safelyJSONStringify(invocationParams) ?? undefined;

  if (isString(runExtra.invocation_params.model_name)) {
    fiParams[SemanticConventions.LLM_MODEL_NAME] =
      runExtra.invocation_params.model_name;
  } else if (isString(runExtra.invocation_params.model)) {
    fiParams[SemanticConventions.LLM_MODEL_NAME] =
      runExtra.invocation_params.model;
  }

  // add tool json schema if present in the invocation params
  const tools = invocationParams.tools;
  if (Array.isArray(tools) && tools.length > 0) {
    fiParams[SemanticConventions.LLM_TOOLS] = safelyJSONStringify(tools) ?? undefined;
  }
  return fiParams;
}

function getTemplateFromSerialized(serialized: Run["serialized"]) {
  if (!isObject(serialized) || !isObject(serialized.kwargs)) {
    return null;
  }
  const messages = serialized.kwargs.messages;
  if (!isNonEmptyArray(messages)) {
    return null;
  }
  const firstMessage = messages[0];
  if (!isObject(firstMessage) || !isObject(firstMessage.prompt)) {
    return null;
  }
  const template = firstMessage.prompt.template;
  if (!isString(template)) {
    return null;
  }
  return template;
}

const safelyGetTemplateFromSerialized = withSafety({
  fn: getTemplateFromSerialized,
});

/**
 * A best effort function to extract the prompt template from a langchain run.
 * @param run - The langchain run to extract the prompt template from
 * @returns The FI attributes for the prompt template
 */
function formatPromptTemplate(run: Run): PromptTemplateAttributes | null {
  if (run.run_type.toLowerCase() !== "prompt") {
    return null;
  }
  return {
    [SemanticConventions.PROMPT_TEMPLATE_VARIABLES]:
      safelyJSONStringify(run.inputs) ?? undefined,
    [SemanticConventions.PROMPT_TEMPLATE_TEMPLATE]:
      safelyGetTemplateFromSerialized(run.serialized) ?? undefined,
  };
}

function getTokenCount(maybeCount: unknown) {
  return isNumber(maybeCount) ? maybeCount : undefined;
}

/**
 * Formats the token counts of a langchain run into FI attributes.
 * @param outputs - The outputs of a langchain run
 * @returns The FI attributes for the token counts
 *
 * @see https://github.com/langchain-ai/langchainjs/blob/main/langchain-core/src/language_models/chat_models.ts#L403 for how token counts get added to outputs
 */
function formatTokenCounts(
  outputs: Run["outputs"],
): TokenCountAttributes | null {
  if (!isObject(outputs)) {
    return null;
  }
  const firstGeneration = getFirstOutputGeneration(outputs);

  /**
   * Some community models have non standard output structures and show token counts in different places notable ChatBedrock
   * @see https://github.com/langchain-ai/langchainjs/blob/a173e300ef9ada416220876a2739e024b3a7f268/libs/langchain-community/src/chat_models/bedrock/web.ts
   */
  // Generations is an array of arrays containing messages
  const maybeGenerationComponent =
    firstGeneration != null ? firstGeneration[0] : null;
  const maybeMessage = isObject(maybeGenerationComponent)
    ? maybeGenerationComponent.message
    : null;
  const usageMetadata = isObject(maybeMessage)
    ? maybeMessage.usage_metadata
    : null;
  if (isObject(usageMetadata)) {
    const tokenCountAttributes: TokenCountAttributes = {
      [SemanticConventions.LLM_TOKEN_COUNT_COMPLETION]: getTokenCount(
        usageMetadata.output_tokens,
      ),
      [SemanticConventions.LLM_TOKEN_COUNT_PROMPT]: getTokenCount(
        usageMetadata.input_tokens,
      ),
      [SemanticConventions.LLM_TOKEN_COUNT_TOTAL]: getTokenCount(
        usageMetadata.total_tokens,
      ),
    };
    // Parse out the prompt / input token details.
    // Note we fallback to undefined if the token details are not present just to save keys
    if (isObject(usageMetadata.input_token_details)) {
      tokenCountAttributes[
        SemanticConventions.LLM_TOKEN_COUNT_PROMPT_DETAILS_CACHE_READ
      ] = getTokenCount(usageMetadata.input_token_details.cache_read);
      tokenCountAttributes[
        SemanticConventions.LLM_TOKEN_COUNT_PROMPT_DETAILS_CACHE_WRITE
      ] = getTokenCount(usageMetadata.input_token_details.cache_creation);
      tokenCountAttributes[
        SemanticConventions.LLM_TOKEN_COUNT_PROMPT_DETAILS_AUDIO
      ] = getTokenCount(usageMetadata.input_token_details.audio) || undefined;
    }
    // Parse out the completion / output token details
    if (isObject(usageMetadata.output_token_details)) {
      tokenCountAttributes[
        SemanticConventions.LLM_TOKEN_COUNT_COMPLETION_DETAILS_REASONING
      ] =
        getTokenCount(usageMetadata.output_token_details.reasoning) ||
        undefined;
      tokenCountAttributes[
        SemanticConventions.LLM_TOKEN_COUNT_COMPLETION_DETAILS_AUDIO
      ] = getTokenCount(usageMetadata.output_token_details.audio) || undefined;
    }
    return tokenCountAttributes;
  }
  const llmOutput = outputs.llmOutput;
  if (!isObject(llmOutput)) {
    return null;
  }
  if (isObject(llmOutput.tokenUsage)) {
    return {
      [SemanticConventions.LLM_TOKEN_COUNT_COMPLETION]: getTokenCount(
        llmOutput.tokenUsage.completionTokens,
      ),
      [SemanticConventions.LLM_TOKEN_COUNT_PROMPT]: getTokenCount(
        llmOutput.tokenUsage.promptTokens,
      ),
      [SemanticConventions.LLM_TOKEN_COUNT_TOTAL]: getTokenCount(
        llmOutput.tokenUsage.totalTokens,
      ),
    };
  }
  /**
   * In the case of streamed outputs, the token counts are not available
   * only estimated counts provided by langchain (not the model provider) are available
   */
  if (isObject(llmOutput.estimatedTokenUsage)) {
    return {
      [SemanticConventions.LLM_TOKEN_COUNT_COMPLETION]: getTokenCount(
        llmOutput.estimatedTokenUsage.completionTokens,
      ),
      [SemanticConventions.LLM_TOKEN_COUNT_PROMPT]: getTokenCount(
        llmOutput.estimatedTokenUsage.promptTokens,
      ),
      [SemanticConventions.LLM_TOKEN_COUNT_TOTAL]: getTokenCount(
        llmOutput.estimatedTokenUsage.totalTokens,
      ),
    };
  }

  /**
   * In some cases community models have a different output structure do to the way they extend the base model
   * Notably ChatBedrock may have tokens stored in this format instead of normalized
   * @see https://github.com/langchain-ai/langchainjs/blob/a173e300ef9ada416220876a2739e024b3a7f268/libs/langchain-community/src/chat_models/bedrock/web.ts for ChatBedrock
   * and
   * @see https://github.com/langchain-ai/langchainjs/blob/main/langchain-core/src/language_models/chat_models.ts#L403 for nomalization
   */
  if (isObject(llmOutput.usage)) {
    const maybePromptTokens = getTokenCount(llmOutput.usage.input_tokens);
    const maybeCompletionTokens = getTokenCount(llmOutput.usage.output_tokens);
    let maybeTotalTokens = getTokenCount(llmOutput.usage.total_tokens);
    if (maybeTotalTokens == null) {
      maybeTotalTokens =
        isNumber(maybePromptTokens) && isNumber(maybeCompletionTokens)
          ? maybePromptTokens + maybeCompletionTokens
          : undefined;
    }
    return {
      [SemanticConventions.LLM_TOKEN_COUNT_COMPLETION]: getTokenCount(
        maybeCompletionTokens,
      ),
      [SemanticConventions.LLM_TOKEN_COUNT_PROMPT]:
        getTokenCount(maybePromptTokens),
      [SemanticConventions.LLM_TOKEN_COUNT_TOTAL]: maybeTotalTokens,
    };
  }
  return null;
}

/**
 * Formats the function calls of a langchain run into FI attributes.
 * @param outputs - The outputs of a langchain run
 * @returns The FI attributes for the function calls
 */
function formatFunctionCalls(outputs: Run["outputs"]) {
  const firstGeneration = getFirstOutputGeneration(outputs);
  if (firstGeneration == null) {
    return null;
  }
  const maybeGeneration = firstGeneration[0];
  if (!isObject(maybeGeneration) || !isObject(maybeGeneration.message)) {
    return null;
  }

  const additionalKwargs = maybeGeneration.message.additional_kwargs;

  if (
    !isObject(additionalKwargs) ||
    !isObject(additionalKwargs.function_call)
  ) {
    return null;
  }

  return {
    [SemanticConventions.LLM_FUNCTION_CALL]: safelyJSONStringify(
      additionalKwargs.function_call,
    ),
  };
}

/**
 * Formats the tool calls of a langchain run into FI attributes.
 * @param run - The langchain run to extract the tool calls from
 * @returns The FI attributes for the tool calls
 */
function formatToolCalls(run: Run) {
  const normalizedRunType = run.run_type.toLowerCase();
  if (normalizedRunType !== "tool") {
    return null;
  }
  const toolAttributes: ToolAttributes = {
    [SemanticConventions.TOOL_NAME]: run.name,
  };
  if (!isObject(run.serialized)) {
    return toolAttributes;
  }
  if (isString(run.serialized.name)) {
    toolAttributes[SemanticConventions.TOOL_NAME] = run.serialized.name;
  }
  if (isString(run.serialized.description)) {
    toolAttributes[SemanticConventions.TOOL_DESCRIPTION] =
      run.serialized.description;
  }
  return toolAttributes;
}

/**
 * Formats the metadata of a langchain run into FI attributes.
 * @param run - The langchain run to extract the metadata from
 * @param contextMetadata - The metadata the application set on the context (`setMetadata`,
 * `setAttributes`). It is kept next to the run's own, which wins for a key in both.
 * @returns The FI attributes for the metadata
 */
function formatMetadata(run: Run, contextMetadata?: Record<string, unknown>) {
  if (!isObject(run.extra) || !isObject(run.extra.metadata)) {
    return null;
  }
  return {
    [SemanticConventions.METADATA]: safelyJSONStringify({
      ...contextMetadata,
      ...run.extra.metadata,
    }),
  };
}

/**
 * Formats the session id of a langchain run into FI attributes.
 *
 * @see https://docs.smith.langchain.com/observability/how_to_guides/monitoring/threads#group-traces-into-threads
 *
 * @param run - The langchain run to extract the session id from
 * @returns The FI attributes for the session id
 */
function formatSessionId(run: Run) {
  if (!isObject(run.extra)) {
    return null;
  }
  const metadata = run.extra.metadata;
  if (!isObject(metadata)) {
    return null;
  }
  const sessionId = SESSION_ID_KEYS.find((key) => isString(metadata[key]));
  if (sessionId == null) {
    return null;
  }
  return {
    [SemanticConventions.SESSION_ID]: metadata[sessionId],
  };
}

export const safelyFlattenAttributes = withSafety({
  fn: flattenAttributes,
  onError: onError("Error flattening attributes"),
});
export const safelyFormatIO = withSafety({
  fn: formatIO,
  onError: onError("Error formatting IO"),
});
export const safelyFormatInputMessages = withSafety({
  fn: formatInputMessages,
  onError: onError("Error formatting input messages"),
});
export const safelyFormatOutputMessages = withSafety({
  fn: formatOutputMessages,
  onError: onError("Error formatting output messages"),
});
export const safelyGetFISpanKindFromRunType = withSafety({
  fn: getFISpanKindFromRunType,
  onError: onError("Error getting FI span kind from run type"),
});
export const safelyFormatRetrievalDocuments = withSafety({
  fn: formatRetrievalDocuments,
  onError: onError("Error formatting retrieval documents"),
});
export const safelyFormatLLMParams = withSafety({
  fn: formatLLMParams,
  onError: onError("Error formatting LLM params"),
});
export const safelyFormatPromptTemplate = withSafety({
  fn: formatPromptTemplate,
  onError: onError("Error formatting prompt template"),
});
export const safelyFormatTokenCounts = withSafety({
  fn: formatTokenCounts,
  onError: onError("Error formatting token counts"),
});
export const safelyFormatFunctionCalls = withSafety({
  fn: formatFunctionCalls,
  onError: onError("Error formatting function calls"),
});
export const safelyFormatToolCalls = withSafety({
  fn: formatToolCalls,
  onError: onError("Error formatting tool calls"),
});
export const safelyFormatMetadata = withSafety({
  fn: formatMetadata,
  onError: onError("Error formatting metadata"),
});
export const safelyFormatSessionId = withSafety({
  fn: formatSessionId,
  onError: onError("Error formatting session id"),
});