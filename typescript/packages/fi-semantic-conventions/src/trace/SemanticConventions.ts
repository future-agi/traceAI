/**
 * Semantic conventions for TraceAI tracing
 */

export const SemanticAttributePrefixes = {
    input: "input",
    output: "output",
    llm: "llm",
    retrieval: "retrieval",
    reranker: "reranker",
    messages: "messages",
    message: "message",
    document: "document",
    embedding: "embedding",
    tool: "tool",
    tool_call: "tool_call",
    metadata: "metadata",
    tag: "tag",
    session: "session",
    user: "user",
    traceai: "traceai",
    fi: "fi",
    message_content: "message_content",
    image: "image",
    audio: "audio",
    prompt: "prompt",
  } as const;
  
  export const LLMAttributePostfixes = {
    provider: "provider",
    system: "system",
    model_name: "model_name",
    token_count: "token_count",
    input_messages: "input_messages",
    output_messages: "output_messages",
    invocation_parameters: "invocation_parameters",
    prompts: "prompts",
    prompt_template: "prompt_template",
    function_call: "function_call",
    tools: "tools",
  } as const;
  
  export const LLMPromptTemplateAttributePostfixes = {
    variables: "variables",
    template: "template",
  } as const;
  
  export const RetrievalAttributePostfixes = {
    documents: "documents",
  } as const;
  
  export const RerankerAttributePostfixes = {
    input_documents: "input_documents",
    output_documents: "output_documents",
    query: "query",
    model_name: "model_name",
    top_k: "top_k",
  } as const;
  
  export const EmbeddingAttributePostfixes = {
    embeddings: "embeddings",
    text: "text",
    model_name: "model_name",
    vector: "vector",
  } as const;
  
  export const ToolAttributePostfixes = {
    name: "name",
    description: "description",
    parameters: "parameters",
    json_schema: "json_schema",
  } as const;
  
  export const MessageAttributePostfixes = {
    role: "role",
    content: "content",
    contents: "contents",
    name: "name",
    function_call_name: "function_call_name",
    function_call_arguments_json: "function_call_arguments_json",
    tool_calls: "tool_calls",
    tool_call_id: "tool_call_id",
  } as const;
  
  export const MessageContentsAttributePostfixes = {
    type: "type",
    text: "text",
    image: "image",
  } as const;
  
  export const ImageAttributesPostfixes = {
    url: "url",
  } as const;
  
  export const ToolCallAttributePostfixes = {
    function_name: "function.name",
    function_arguments_json: "function.arguments",
    id: "id",
  } as const;
  
  export const DocumentAttributePostfixes = {
    id: "id",
    content: "content",
    score: "score",
    metadata: "metadata",
  } as const;
  
  export const TagAttributePostfixes = {
    tags: "tags",
  } as const;
  
  export const SessionAttributePostfixes = {
    id: "id",
  } as const;
  
  export const UserAttributePostfixes = {
    id: "id",
  } as const;
  
  export const AudioAttributesPostfixes = {
    url: "url",
    mime_type: "mime_type",
    transcript: "transcript",
  } as const;
  
  export const PromptAttributePostfixes = {
    vendor: "vendor",
    id: "id",
    url: "url",
  } as const;
  
  /**
   * The input to any span
   */
  export const INPUT_VALUE = `${SemanticAttributePrefixes.input}.value` as const;
  export const INPUT_MIME_TYPE =
    `${SemanticAttributePrefixes.input}.mime_type` as const;
  /**
   * The output of any span
   */
  export const OUTPUT_VALUE =
    `${SemanticAttributePrefixes.output}.value` as const;
  export const OUTPUT_MIME_TYPE =
    `${SemanticAttributePrefixes.output}.mime_type` as const;
  /**
   * The messages sent to the LLM for completions (JSON blob)
   * OTEL GenAI semantic convention: gen_ai.input.messages
   */
  export const GEN_AI_INPUT_MESSAGES = "gen_ai.input.messages" as const;

  /** @deprecated Use GEN_AI_INPUT_MESSAGES instead. */
  export const LLM_INPUT_MESSAGES = GEN_AI_INPUT_MESSAGES;

  /**
   * The prompts sent to the LLM for completions
   */
  export const GEN_AI_PROMPTS = "gen_ai.prompts" as const;

  /** @deprecated Use GEN_AI_PROMPTS instead. */
  export const LLM_PROMPTS = GEN_AI_PROMPTS;

  /**
   * The JSON representation of the parameters passed to the LLM
   */
  export const GEN_AI_REQUEST_PARAMETERS = "gen_ai.request.parameters" as const;

  /** @deprecated Use GEN_AI_REQUEST_PARAMETERS instead. */
  export const LLM_INVOCATION_PARAMETERS = GEN_AI_REQUEST_PARAMETERS;

  /**
   * The messages received from the LLM for completions (JSON blob)
   * OTEL GenAI semantic convention: gen_ai.output.messages
   */
  export const GEN_AI_OUTPUT_MESSAGES = "gen_ai.output.messages" as const;

  /** @deprecated Use GEN_AI_OUTPUT_MESSAGES instead. */
  export const LLM_OUTPUT_MESSAGES = GEN_AI_OUTPUT_MESSAGES;

  /**
   * The name of the LLM model (request)
   */
  export const GEN_AI_REQUEST_MODEL = "gen_ai.request.model" as const;

  /** @deprecated Use GEN_AI_REQUEST_MODEL instead. */
  export const LLM_MODEL_NAME = GEN_AI_REQUEST_MODEL;

  /**
   * The provider of the inferences. E.g. the cloud provider
   */
  export const GEN_AI_PROVIDER_NAME = "gen_ai.provider.name" as const;

  /** @deprecated Use GEN_AI_PROVIDER_NAME instead. */
  export const LLM_PROVIDER = GEN_AI_PROVIDER_NAME;

  /**
   * The AI product as identified by the client or server.
   * @deprecated Use GEN_AI_PROVIDER_NAME instead.
   */
  export const LLM_SYSTEM = GEN_AI_PROVIDER_NAME;

  /** Token count for the completion by the llm */
  export const GEN_AI_USAGE_OUTPUT_TOKENS = "gen_ai.usage.output_tokens" as const;

  /** @deprecated Use GEN_AI_USAGE_OUTPUT_TOKENS instead. */
  export const LLM_TOKEN_COUNT_COMPLETION = GEN_AI_USAGE_OUTPUT_TOKENS;

  /** Token count for the reasoning steps in the completion */
  export const GEN_AI_USAGE_OUTPUT_TOKENS_REASONING = "gen_ai.usage.output_tokens.reasoning" as const;

  /** @deprecated Use GEN_AI_USAGE_OUTPUT_TOKENS_REASONING instead. */
  export const LLM_TOKEN_COUNT_COMPLETION_DETAILS_REASONING = GEN_AI_USAGE_OUTPUT_TOKENS_REASONING;

  /** Token count for audio output generated by the model */
  export const GEN_AI_USAGE_OUTPUT_TOKENS_AUDIO = "gen_ai.usage.output_tokens.audio" as const;

  /** @deprecated Use GEN_AI_USAGE_OUTPUT_TOKENS_AUDIO instead. */
  export const LLM_TOKEN_COUNT_COMPLETION_DETAILS_AUDIO = GEN_AI_USAGE_OUTPUT_TOKENS_AUDIO;

  /** Token count for the prompt to the llm */
  export const GEN_AI_USAGE_INPUT_TOKENS = "gen_ai.usage.input_tokens" as const;

  /** @deprecated Use GEN_AI_USAGE_INPUT_TOKENS instead. */
  export const LLM_TOKEN_COUNT_PROMPT = GEN_AI_USAGE_INPUT_TOKENS;

  /** Token count for the tokens written to the cache */
  export const GEN_AI_USAGE_CACHE_WRITE_TOKENS = "gen_ai.usage.cache_write_tokens" as const;

  /** @deprecated Use GEN_AI_USAGE_CACHE_WRITE_TOKENS instead. */
  export const LLM_TOKEN_COUNT_PROMPT_DETAILS_CACHE_WRITE = GEN_AI_USAGE_CACHE_WRITE_TOKENS;

  /** Token count for the tokens retrieved from the cache */
  export const GEN_AI_USAGE_CACHE_READ_TOKENS = "gen_ai.usage.cache_read_tokens" as const;

  /** @deprecated Use GEN_AI_USAGE_CACHE_READ_TOKENS instead. */
  export const LLM_TOKEN_COUNT_PROMPT_DETAILS_CACHE_READ = GEN_AI_USAGE_CACHE_READ_TOKENS;

  /** Token count for audio input presented in the prompt */
  export const GEN_AI_USAGE_INPUT_TOKENS_AUDIO = "gen_ai.usage.input_tokens.audio" as const;

  /** @deprecated Use GEN_AI_USAGE_INPUT_TOKENS_AUDIO instead. */
  export const LLM_TOKEN_COUNT_PROMPT_DETAILS_AUDIO = GEN_AI_USAGE_INPUT_TOKENS_AUDIO;

  /** Token count for the entire transaction with the llm */
  export const GEN_AI_USAGE_TOTAL_TOKENS = "gen_ai.usage.total_tokens" as const;

  /** @deprecated Use GEN_AI_USAGE_TOTAL_TOKENS instead. */
  export const LLM_TOKEN_COUNT_TOTAL = GEN_AI_USAGE_TOTAL_TOKENS;
  /**
   * The role that the LLM assumes the message is from
   * during the LLM invocation
   */
  export const MESSAGE_ROLE =
    `${SemanticAttributePrefixes.message}.${MessageAttributePostfixes.role}` as const;
  
  /**
   * The name of the message. This is only used for role 'function' where the name
   * of the function is captured in the name field and the parameters are captured in the
   * content.
   */
  export const MESSAGE_NAME =
    `${SemanticAttributePrefixes.message}.${MessageAttributePostfixes.name}` as const;
  
  /**
   * The tool calls generated by the model, such as function calls.
   */
  export const MESSAGE_TOOL_CALLS =
    `${SemanticAttributePrefixes.message}.${MessageAttributePostfixes.tool_calls}` as const;
  
  /**
   * The id of the tool call on a "tool" role message
   */
  export const MESSAGE_TOOL_CALL_ID =
    `${SemanticAttributePrefixes.message}.${MessageAttributePostfixes.tool_call_id}` as const;
  
  /**
   * tool_call.function.name
   */
  export const TOOL_CALL_FUNCTION_NAME =
    `${SemanticAttributePrefixes.tool_call}.${ToolCallAttributePostfixes.function_name}` as const;
  
  /**
   * tool_call.function.argument (JSON string)
   */
  export const TOOL_CALL_FUNCTION_ARGUMENTS_JSON =
    `${SemanticAttributePrefixes.tool_call}.${ToolCallAttributePostfixes.function_arguments_json}` as const;
  
  /**
   * The id of the tool call
   */
  export const TOOL_CALL_ID =
    `${SemanticAttributePrefixes.tool_call}.${ToolCallAttributePostfixes.id}` as const;
  
  /**
   * The LLM function call function name
   */
  export const MESSAGE_FUNCTION_CALL_NAME =
    `${SemanticAttributePrefixes.message}.${MessageAttributePostfixes.function_call_name}` as const;
  
  /**
   * The LLM function call function arguments in a json string
   */
  export const MESSAGE_FUNCTION_CALL_ARGUMENTS_JSON =
    `${SemanticAttributePrefixes.message}.${MessageAttributePostfixes.function_call_arguments_json}` as const;
  /**
   * The content of the message sent to the LLM
   */
  export const MESSAGE_CONTENT =
    `${SemanticAttributePrefixes.message}.${MessageAttributePostfixes.content}` as const;
  /**
   * The array of contents for the message sent to the LLM. Each element of the array is
   * an `message_content` object.
   */
  export const MESSAGE_CONTENTS =
    `${SemanticAttributePrefixes.message}.${MessageAttributePostfixes.contents}` as const;
  /**
   * The type of content sent to the LLM
   */
  export const MESSAGE_CONTENT_TYPE =
    `${SemanticAttributePrefixes.message_content}.${MessageContentsAttributePostfixes.type}` as const;
  /**
   * The text content of the message sent to the LLM
   */
  export const MESSAGE_CONTENT_TEXT =
    `${SemanticAttributePrefixes.message_content}.${MessageContentsAttributePostfixes.text}` as const;
  /**
   * The image content of the message sent to the LLM
   */
  export const MESSAGE_CONTENT_IMAGE =
    `${SemanticAttributePrefixes.message_content}.${MessageContentsAttributePostfixes.image}` as const;
  /**
   * The http or base64 link to the image
   */
  export const IMAGE_URL =
    `${SemanticAttributePrefixes.image}.${ImageAttributesPostfixes.url}` as const;
  
  export const DOCUMENT_ID =
    `${SemanticAttributePrefixes.document}.${DocumentAttributePostfixes.id}` as const;
  
  export const DOCUMENT_CONTENT =
    `${SemanticAttributePrefixes.document}.${DocumentAttributePostfixes.content}` as const;
  
  export const DOCUMENT_SCORE =
    `${SemanticAttributePrefixes.document}.${DocumentAttributePostfixes.score}` as const;
  
  export const DOCUMENT_METADATA =
    `${SemanticAttributePrefixes.document}.${DocumentAttributePostfixes.metadata}` as const;
  
  /**
   * The text that was embedded to create the vector
   */
  export const EMBEDDING_TEXT =
    `${SemanticAttributePrefixes.embedding}.${EmbeddingAttributePostfixes.text}` as const;
  
  /**
   * The name of the model that was used to create the vector
   */
  export const EMBEDDING_MODEL_NAME =
    `${SemanticAttributePrefixes.embedding}.${EmbeddingAttributePostfixes.model_name}` as const;
  
  /**
   * The embedding vector. Typically a high dimensional vector of floats or ints
   */
  export const EMBEDDING_VECTOR =
    `${SemanticAttributePrefixes.embedding}.${EmbeddingAttributePostfixes.vector}` as const;
  
  /**
   * The embedding list root
   */
  export const EMBEDDING_EMBEDDINGS =
    `${SemanticAttributePrefixes.embedding}.${EmbeddingAttributePostfixes.embeddings}` as const;
  
  /**
   * The retrieval documents list root
   */
  export const RETRIEVAL_DOCUMENTS =
    `${SemanticAttributePrefixes.retrieval}.${RetrievalAttributePostfixes.documents}` as const;
  
  const PROMPT_TEMPLATE_PREFIX =
    `${SemanticAttributePrefixes.llm}.${LLMAttributePostfixes.prompt_template}` as const;
  
  /**
   * The JSON representation of the variables used in the prompt template
   */
  export const PROMPT_TEMPLATE_VARIABLES =
    `${PROMPT_TEMPLATE_PREFIX}.variables` as const;
  
  /**
   * A prompt template
   */
  export const PROMPT_TEMPLATE_TEMPLATE =
    `${PROMPT_TEMPLATE_PREFIX}.template` as const;
  
  /**
   * The JSON representation of a function call of an LLM
   */
  export const GEN_AI_TOOL_CALL = "gen_ai.tool.call" as const;

  /** @deprecated Use GEN_AI_TOOL_CALL instead. */
  export const LLM_FUNCTION_CALL = GEN_AI_TOOL_CALL;

  /**
   * List of tools that are advertised to the LLM to be able to call
   */
  export const GEN_AI_TOOL_DEFINITIONS = "gen_ai.tool.definitions" as const;

  /** @deprecated Use GEN_AI_TOOL_DEFINITIONS instead. */
  export const LLM_TOOLS = GEN_AI_TOOL_DEFINITIONS;
  
  /**
   * The name of a tool
   */
  export const TOOL_NAME =
    `${SemanticAttributePrefixes.tool}.${ToolAttributePostfixes.name}` as const;
  
  /**
   * The description of a tool
   */
  export const TOOL_DESCRIPTION =
    `${SemanticAttributePrefixes.tool}.${ToolAttributePostfixes.description}` as const;
  
  /**
   * The parameters of the tool represented as a JSON string
   */
  export const TOOL_PARAMETERS =
    `${SemanticAttributePrefixes.tool}.${ToolAttributePostfixes.parameters}` as const;
  
  /**
   * The json schema of a tool input, It is RECOMMENDED that this be in the
   * OpenAI tool calling format: https://platform.openai.com/docs/assistants/tools
   */
  export const TOOL_JSON_SCHEMA =
    `${SemanticAttributePrefixes.tool}.${ToolAttributePostfixes.json_schema}` as const;
  
  /**
   * The session id of a trace. Used to correlate spans in a single session.
   */
  export const SESSION_ID =
    `${SemanticAttributePrefixes.session}.${SessionAttributePostfixes.id}` as const;
  
  /**
   * The user id of a trace. Used to correlate spans for a single user.
   */
  export const USER_ID =
    `${SemanticAttributePrefixes.user}.${UserAttributePostfixes.id}` as const;
  
  /**
   * The documents used as input to the reranker
   */
  export const RERANKER_INPUT_DOCUMENTS =
    `${SemanticAttributePrefixes.reranker}.${RerankerAttributePostfixes.input_documents}` as const;
  
  /**
   * The documents output by the reranker
   */
  export const RERANKER_OUTPUT_DOCUMENTS =
    `${SemanticAttributePrefixes.reranker}.${RerankerAttributePostfixes.output_documents}` as const;
  
  /**
   * The query string for the reranker
   */
  export const RERANKER_QUERY =
    `${SemanticAttributePrefixes.reranker}.${RerankerAttributePostfixes.query}` as const;
  
  /**
   * The model name for the reranker
   */
  export const RERANKER_MODEL_NAME =
    `${SemanticAttributePrefixes.reranker}.${RerankerAttributePostfixes.model_name}` as const;
  
  /**
   * The top k parameter for the reranker
   */
  export const RERANKER_TOP_K =
    `${SemanticAttributePrefixes.reranker}.${RerankerAttributePostfixes.top_k}` as const;
  
  /**
   * Metadata for a span, used to store user-defined key-value pairs
   */
  export const METADATA = "metadata" as const;
  
  /**
   * A prompt template version
   */
  export const PROMPT_TEMPLATE_VERSION =
    `${PROMPT_TEMPLATE_PREFIX}.version` as const;
  
  /**
   * The tags associated with a span
   */
  export const TAG_TAGS =
    `${SemanticAttributePrefixes.tag}.${TagAttributePostfixes.tags}` as const;
  
  /**
   * The url of an audio file
   */
  export const AUDIO_URL =
    `${SemanticAttributePrefixes.audio}.${AudioAttributesPostfixes.url}` as const;
  
  /**
   * The audio mime type
   */
  export const AUDIO_MIME_TYPE =
    `${SemanticAttributePrefixes.audio}.${AudioAttributesPostfixes.mime_type}` as const;
  
  /**
   * The audio transcript as text
   */
  export const AUDIO_TRANSCRIPT =
    `${SemanticAttributePrefixes.audio}.${AudioAttributesPostfixes.transcript}` as const;
  
  /**
   * The vendor or origin of the prompt, e.g. a prompt library, a specialized service, etc.
   */
  export const PROMPT_VENDOR =
    `${SemanticAttributePrefixes.prompt}.${PromptAttributePostfixes.vendor}` as const;
  
  /**
   * A vendor-specific id used to locate the prompt
   */
  export const PROMPT_ID =
    `${SemanticAttributePrefixes.prompt}.${PromptAttributePostfixes.id}` as const;
  
  /**
   * A vendor-specific URL used to locate the prompt
   */
  export const PROMPT_URL =
    `${SemanticAttributePrefixes.prompt}.${PromptAttributePostfixes.url}` as const;
  
  // --- OTEL GenAI Semantic Convention additions ---

  /** The operation name for the GenAI span (e.g. "chat", "embeddings", "text_completion") */
  export const GEN_AI_OPERATION_NAME = "gen_ai.operation.name" as const;

  /** The actual model used in the response (may differ from requested model) */
  export const GEN_AI_RESPONSE_MODEL = "gen_ai.response.model" as const;

  /** The unique identifier for the response from the GenAI provider */
  export const GEN_AI_RESPONSE_ID = "gen_ai.response.id" as const;

  /** The finish reasons for the response (e.g. ["stop"], ["length"]) */
  export const GEN_AI_RESPONSE_FINISH_REASONS = "gen_ai.response.finish_reasons" as const;

  /** The conversation/session identifier */
  export const GEN_AI_CONVERSATION_ID = "gen_ai.conversation.id" as const;

  /**
   * The identifier for a graph node (used in agent frameworks with graph-based execution)
   */
  export const GRAPH_NODE_ID = "graph.node.id" as const;

  /**
   * The identifier for the parent graph node
   */
  export const GRAPH_NODE_PARENT_ID = "graph.node.parent_id" as const;


  // Coding-agent usage and provenance. fi.agent.* is metadata, not a backend aggregation gate.
  /** Total cost in USD for this additive usage owner only; omit unknown costs, preserve an explicitly reported zero. */
  export const GEN_AI_COST_TOTAL = "gen_ai.cost.total" as const;

  /** Input cost in USD for this additive usage owner only; total cost takes precedence over input plus output. */
  export const GEN_AI_COST_INPUT = "gen_ai.cost.input" as const;

  /** Output cost in USD for this additive usage owner only; total cost takes precedence over input plus output. */
  export const GEN_AI_COST_OUTPUT = "gen_ai.cost.output" as const;

  /** Measured time to first token in milliseconds for the Future AGI span attribute consumer. Not the OTel histogram unit (seconds). Convert seconds to milliseconds before emission; omit for reconstructed timing. The current gateway seconds writer is inconsistent with the dashboard and requires a separate migration. */
  export const GEN_AI_SERVER_TIME_TO_FIRST_TOKEN = "gen_ai.server.time_to_first_token" as const;

  /** Scope of canonical usage: request, attempt, turn or unknown. A turn aggregate is not a measured individual request. */
  export const FI_USAGE_SCOPE = "fi.usage.scope" as const;

  /** Use none for non-additive summaries and additive for the sole owner of canonical usage. Never duplicate canonical tokens or cost on summaries: older aggregate readers sum all span kinds. */
  export const FI_USAGE_CONTRIBUTION = "fi.usage.contribution" as const;

  /** Cost provenance understood by Future AGI: provider_reported, estimated or unknown. Unknown must not be represented by an invented zero. */
  export const FI_COST_KIND = "fi.cost.kind" as const;

  /** Evidence fidelity: native-request, reconstructed-message, aggregate-turn or unknown. Only source-observed requests/messages may be LLM spans. */
  export const FI_AGENT_FIDELITY = "fi.agent.fidelity" as const;

  /** Timing provenance: source, reconstructed or observed-event. Reconstructed message timing is not measured request latency or TTFT. */
  export const FI_AGENT_TIMING = "fi.agent.timing" as const;

  /** Terminal outcome: success, error, interrupted or incomplete; missing stop events are incomplete, not success. */
  export const FI_AGENT_OUTCOME = "fi.agent.outcome" as const;

  /** Boolean provenance flag for canonical usage ownership; not itself a backend aggregation gate. Request/attempt plans count each observed model operation once. For turn-only totals, place canonical usage exactly once on the last source-observed generation (marked scope=turn), or the AGENT root if there is no generation. Keep all other spans summary-only; never fabricate a model request. */
  export const FI_AGENT_USAGE_ADDITIVE = "fi.agent.usage.additive" as const;

  /** One immutable plan per turn: request, attempt, turn or unknown. Never mix per-request counters and overlapping turn totals; unknown plans remain summary-only. */
  export const FI_AGENT_USAGE_PLAN = "fi.agent.usage.plan" as const;

  /** Boolean: source input count already includes cache reads/writes. Normalize input once; cache detail counters are subsets, not additional total tokens. */
  export const FI_AGENT_USAGE_CACHE_IN_INPUT = "fi.agent.usage.cache_in_input" as const;

  /** Boolean: source output count already includes reasoning. Normalize output once; reasoning is a subset, not extra total tokens. */
  export const FI_AGENT_USAGE_REASONING_IN_OUTPUT = "fi.agent.usage.reasoning_in_output" as const;

  /** Source of the cost, for example reported or host-price-table; independent of whether this span contributes to totals. */
  export const FI_AGENT_COST_SOURCE = "fi.agent.cost.source" as const;

  /** Identifier/version of the estimator or price table for estimated costs; omit for reported costs. Never include credentials. */
  export const FI_AGENT_COST_ESTIMATOR = "fi.agent.cost.estimator" as const;

  /** Bounded diagnostic code for missing evidence, for example MISSING_PARENT, MISSING_CHILD_STOP or UNRESOLVED_USAGE; not raw error content. */
  export const FI_AGENT_GAP = "fi.agent.gap" as const;

  /** Versioned transport contract identifier; not an endpoint URL or credential. */
  export const FI_AGENT_TRANSPORT = "fi.agent.transport" as const;

  /** Opaque integration correlation identifier; not a substitute for a source-provided tool_call.id. */
  export const FI_AGENT_SOURCE_CALL_ID = "fi.agent.source_call_id" as const;

  /** Non-additive normalized input token summary; never summed into canonical usage. */
  export const FI_AGENT_SUMMARY_INPUT = "fi.agent.summary.input" as const;

  /** Non-additive normalized output token summary; never summed into canonical usage. */
  export const FI_AGENT_SUMMARY_OUTPUT = "fi.agent.summary.output" as const;

  /** Non-additive input plus output token summary; never summed into canonical usage. */
  export const FI_AGENT_SUMMARY_TOTAL = "fi.agent.summary.total" as const;

  /** Non-additive cache-read token summary, a subset of normalized input. */
  export const FI_AGENT_SUMMARY_CACHE_READ = "fi.agent.summary.cache_read" as const;

  /** Non-additive cache-write token summary, a subset of normalized input. */
  export const FI_AGENT_SUMMARY_CACHE_WRITE = "fi.agent.summary.cache_write" as const;

  /** Non-additive reasoning token summary, a subset of normalized output. */
  export const FI_AGENT_SUMMARY_REASONING = "fi.agent.summary.reasoning" as const;

  /** Non-additive cost summary in USD; never place this amount in canonical cost as well unless this span owns the usage. */
  export const FI_AGENT_SUMMARY_COST_USD = "fi.agent.summary.cost_usd" as const;

  /** JSON-encoded array of configured bounded tags, subject to the integration privacy policy. */
  export const FI_AGENT_TAGS = "fi.agent.tags" as const;

  /** Agent lifecycle event type, for example compaction; not a model invocation. */
  export const FI_AGENT_EVENT = "fi.agent.event" as const;

  /** Source input completeness, for example partial; do not present an excerpt as the full model input. */
  export const FI_AGENT_INPUT_COMPLETENESS = "fi.agent.input.completeness" as const;

  /** Provenance of captured content, for example a source transcript; not evidence of native request capture. */
  export const FI_AGENT_CONTENT_SOURCE = "fi.agent.content.source" as const;

  /** Verified runtime loads are delivery evidence, never proof of model use. */
  export const SKILL_LOAD_SPAN_NAME = "skill.load" as const;
  export const CONTEXT_LOAD_SPAN_NAME = "context.load" as const;
  export const FI_SKILL_ID = "fi.skill.id" as const;
  export const FI_SKILL_NAME = "fi.skill.name" as const;
  export const FI_SKILL_VERSION_ID = "fi.skill.version_id" as const;
  export const FI_SKILL_VERSION = "fi.skill.version" as const;
  export const FI_SKILL_DIGEST = "fi.skill.digest" as const;
  export const FI_SKILL_REQUESTED_LABEL = "fi.skill.requested_label" as const;
  export const FI_SKILL_REQUESTED_VERSION = "fi.skill.requested_version" as const;
  export const FI_SKILL_LOAD_VIA = "fi.skill.load.via" as const;
  export const FI_SKILL_LOAD_EVIDENCE = "fi.skill.load.evidence" as const;
  export const FI_SKILL_LOAD_CACHED = "fi.skill.load.cached" as const;
  export const FI_SKILL_LOAD_ROOT_FILE = "fi.skill.load.root_file" as const;
  export const FI_SKILL_FILES = "fi.skill.files" as const;
  export const FI_SKILL_BYTES = "fi.skill.bytes" as const;
  export const FI_SKILL_VIA_CONTEXT_VERSION_ID = "fi.skill.via_context.version_id" as const;
  /** Ordered, capped scope lists; scalar fi.skill.* belongs only on skill.load. */
  export const FI_SKILLS_VERSION_IDS = "fi.skills.version_ids" as const;
  export const FI_SKILLS_IDS = "fi.skills.ids" as const;
  export const FI_SKILLS_REFS = "fi.skills.refs" as const;
  export const FI_SKILLS_COUNT = "fi.skills.count" as const;
  export const FI_SKILLS_TRUNCATED = "fi.skills.truncated" as const;
  export const FI_CONTEXT_ID = "fi.context.id" as const;
  export const FI_CONTEXT_VERSION_ID = "fi.context.version_id" as const;
  export const FI_CONTEXT_DIGEST = "fi.context.digest" as const;
  export const FI_CONTEXT_NAME = "fi.context.name" as const;
  export const FI_CONTEXT_VERSION = "fi.context.version" as const;
  export const FI_CONTEXT_REQUESTED_LABEL = "fi.context.requested_label" as const;
  export const FI_CONTEXT_BINDING_ID = "fi.context.binding_id" as const;
  export const FI_CONTEXT_SESSION_ID = "fi.context.session_id" as const;
  /** Available closure, not loaded skills; emitted only on context.load. */
  export const FI_CONTEXT_LINKED_SKILL_VERSION_IDS = "fi.context.linked_skill_version_ids" as const;
  export const GEN_AI_AGENT_NAME = "gen_ai.agent.name" as const;
  export const GEN_AI_AGENT_ID = "gen_ai.agent.id" as const;
  export const ERROR_TYPE = "error.type" as const;

  /** Values of fi.skill.load.via: the boundary that observed a skill.load. */
  export const SkillLoadVia = {
    SDK_READ_FILE: "sdk.read_file",
    SDK_READ_ALL: "sdk.read_all",
    CONTEXT_READ: "context.read",
    DEEPAGENTS_READ: "deepagents.read",
    EXPLICIT: "explicit",
    LOCK: "lock",
    /** A coding-agent host read a managed skill file, recognised by the host integration. */
    HOST_CLAUDE_CODE: "host.claude-code",
    HOST_CODEX: "host.codex",
  } as const;

  /** Values of fi.skill.load.evidence: how strongly a skill.load shows delivery. */
  export const SkillLoadEvidence = {
    /** The SDK handed the bytes to the caller. */
    DELIVERED: "delivered",
    /** An agent read the installed, digest-verified bytes itself. */
    AGENT_READ: "agent_read",
    /** The caller declared the skill; nothing was read at this boundary. */
    DECLARED: "declared",
  } as const;

  /** Values of error.type on a failed skill.load. */
  export const SkillLoadErrorType = {
    INTEGRITY: "integrity",
    AUTHORIZATION: "authorization",
    LEASE: "lease",
    NOT_FOUND: "not_found",
    OTHER: "other",
    /** The installed files no longer match the version that was installed. */
    LOCAL_MODIFICATION: "local_modification",
  } as const;

  export const SemanticConventions = {
    FI_SKILL_ID,
    FI_SKILL_NAME,
    FI_SKILL_VERSION_ID,
    FI_SKILL_VERSION,
    FI_SKILL_DIGEST,
    FI_SKILL_REQUESTED_LABEL,
    FI_SKILL_REQUESTED_VERSION,
    FI_SKILL_LOAD_VIA,
    FI_SKILL_LOAD_EVIDENCE,
    FI_SKILL_LOAD_CACHED,
    FI_SKILL_LOAD_ROOT_FILE,
    FI_SKILL_FILES,
    FI_SKILL_BYTES,
    FI_SKILL_VIA_CONTEXT_VERSION_ID,
    FI_SKILLS_VERSION_IDS,
    FI_SKILLS_IDS,
    FI_SKILLS_REFS,
    FI_SKILLS_COUNT,
    FI_SKILLS_TRUNCATED,
    FI_CONTEXT_ID,
    FI_CONTEXT_VERSION_ID,
    FI_CONTEXT_DIGEST,
    FI_CONTEXT_NAME,
    FI_CONTEXT_VERSION,
    FI_CONTEXT_REQUESTED_LABEL,
    FI_CONTEXT_BINDING_ID,
    FI_CONTEXT_SESSION_ID,
    FI_CONTEXT_LINKED_SKILL_VERSION_IDS,
    GEN_AI_AGENT_NAME,
    GEN_AI_AGENT_ID,
    ERROR_TYPE,
    GEN_AI_COST_TOTAL,
    GEN_AI_COST_INPUT,
    GEN_AI_COST_OUTPUT,
    GEN_AI_SERVER_TIME_TO_FIRST_TOKEN,
    FI_USAGE_SCOPE,
    FI_USAGE_CONTRIBUTION,
    FI_COST_KIND,
    FI_AGENT_FIDELITY,
    FI_AGENT_TIMING,
    FI_AGENT_OUTCOME,
    FI_AGENT_USAGE_ADDITIVE,
    FI_AGENT_USAGE_PLAN,
    FI_AGENT_USAGE_CACHE_IN_INPUT,
    FI_AGENT_USAGE_REASONING_IN_OUTPUT,
    FI_AGENT_COST_SOURCE,
    FI_AGENT_COST_ESTIMATOR,
    FI_AGENT_GAP,
    FI_AGENT_TRANSPORT,
    FI_AGENT_SOURCE_CALL_ID,
    FI_AGENT_SUMMARY_INPUT,
    FI_AGENT_SUMMARY_OUTPUT,
    FI_AGENT_SUMMARY_TOTAL,
    FI_AGENT_SUMMARY_CACHE_READ,
    FI_AGENT_SUMMARY_CACHE_WRITE,
    FI_AGENT_SUMMARY_REASONING,
    FI_AGENT_SUMMARY_COST_USD,
    FI_AGENT_TAGS,
    FI_AGENT_EVENT,
    FI_AGENT_INPUT_COMPLETENESS,
    FI_AGENT_CONTENT_SOURCE,

    IMAGE_URL,
    INPUT_VALUE,
    INPUT_MIME_TYPE,
    OUTPUT_VALUE,
    OUTPUT_MIME_TYPE,
    GEN_AI_INPUT_MESSAGES,
    GEN_AI_PROMPTS,
    GEN_AI_REQUEST_PARAMETERS,
    GEN_AI_OUTPUT_MESSAGES,
    GEN_AI_REQUEST_MODEL,
    GEN_AI_PROVIDER_NAME,
    GEN_AI_USAGE_OUTPUT_TOKENS,
    GEN_AI_USAGE_OUTPUT_TOKENS_REASONING,
    GEN_AI_USAGE_OUTPUT_TOKENS_AUDIO,
    GEN_AI_USAGE_INPUT_TOKENS,
    GEN_AI_USAGE_CACHE_WRITE_TOKENS,
    GEN_AI_USAGE_CACHE_READ_TOKENS,
    GEN_AI_USAGE_INPUT_TOKENS_AUDIO,
    GEN_AI_USAGE_TOTAL_TOKENS,
    GEN_AI_TOOL_CALL,
    GEN_AI_TOOL_DEFINITIONS,
    /** @deprecated Use GEN_AI_INPUT_MESSAGES instead. */
    LLM_INPUT_MESSAGES,
    /** @deprecated Use GEN_AI_OUTPUT_MESSAGES instead. */
    LLM_OUTPUT_MESSAGES,
    /** @deprecated Use GEN_AI_REQUEST_MODEL instead. */
    LLM_MODEL_NAME,
    /** @deprecated Use GEN_AI_PROMPTS instead. */
    LLM_PROMPTS,
    /** @deprecated Use GEN_AI_REQUEST_PARAMETERS instead. */
    LLM_INVOCATION_PARAMETERS,
    /** @deprecated Use GEN_AI_USAGE_OUTPUT_TOKENS instead. */
    LLM_TOKEN_COUNT_COMPLETION,
    /** @deprecated Use GEN_AI_USAGE_OUTPUT_TOKENS_REASONING instead. */
    LLM_TOKEN_COUNT_COMPLETION_DETAILS_REASONING,
    /** @deprecated Use GEN_AI_USAGE_OUTPUT_TOKENS_AUDIO instead. */
    LLM_TOKEN_COUNT_COMPLETION_DETAILS_AUDIO,
    /** @deprecated Use GEN_AI_USAGE_INPUT_TOKENS instead. */
    LLM_TOKEN_COUNT_PROMPT,
    /** @deprecated Use GEN_AI_USAGE_CACHE_WRITE_TOKENS instead. */
    LLM_TOKEN_COUNT_PROMPT_DETAILS_CACHE_WRITE,
    /** @deprecated Use GEN_AI_USAGE_CACHE_READ_TOKENS instead. */
    LLM_TOKEN_COUNT_PROMPT_DETAILS_CACHE_READ,
    /** @deprecated Use GEN_AI_USAGE_INPUT_TOKENS_AUDIO instead. */
    LLM_TOKEN_COUNT_PROMPT_DETAILS_AUDIO,
    /** @deprecated Use GEN_AI_USAGE_TOTAL_TOKENS instead. */
    LLM_TOKEN_COUNT_TOTAL,
    /** @deprecated Use GEN_AI_PROVIDER_NAME instead. */
    LLM_SYSTEM,
    /** @deprecated Use GEN_AI_PROVIDER_NAME instead. */
    LLM_PROVIDER,
    /** @deprecated Use GEN_AI_TOOL_DEFINITIONS instead. */
    LLM_TOOLS,
    MESSAGE_ROLE,
    MESSAGE_NAME,
    MESSAGE_TOOL_CALLS,
    MESSAGE_TOOL_CALL_ID,
    TOOL_CALL_ID,
    TOOL_CALL_FUNCTION_NAME,
    TOOL_CALL_FUNCTION_ARGUMENTS_JSON,
    MESSAGE_FUNCTION_CALL_NAME,
    MESSAGE_FUNCTION_CALL_ARGUMENTS_JSON,
    MESSAGE_CONTENT,
    MESSAGE_CONTENTS,
    MESSAGE_CONTENT_IMAGE,
    MESSAGE_CONTENT_TEXT,
    MESSAGE_CONTENT_TYPE,
    DOCUMENT_ID,
    DOCUMENT_CONTENT,
    DOCUMENT_SCORE,
    DOCUMENT_METADATA,
    EMBEDDING_EMBEDDINGS,
    EMBEDDING_TEXT,
    EMBEDDING_MODEL_NAME,
    EMBEDDING_VECTOR,
    TOOL_DESCRIPTION,
    TOOL_NAME,
    TOOL_PARAMETERS,
    TOOL_JSON_SCHEMA,
    PROMPT_TEMPLATE_VARIABLES,
    PROMPT_TEMPLATE_TEMPLATE,
    PROMPT_TEMPLATE_VERSION,
    RERANKER_INPUT_DOCUMENTS,
    RERANKER_OUTPUT_DOCUMENTS,
    RERANKER_QUERY,
    RERANKER_MODEL_NAME,
    RERANKER_TOP_K,
    /** @deprecated Use GEN_AI_TOOL_CALL instead. */
    LLM_FUNCTION_CALL,
    RETRIEVAL_DOCUMENTS,
    SESSION_ID,
    USER_ID,
    METADATA,
    TAG_TAGS,
    FI_SPAN_KIND: `${SemanticAttributePrefixes.fi}.span.kind`,
    PROMPT_VENDOR,
    PROMPT_ID,
    PROMPT_URL,
    GEN_AI_OPERATION_NAME,
    GEN_AI_RESPONSE_MODEL,
    GEN_AI_RESPONSE_ID,
    GEN_AI_RESPONSE_FINISH_REASONS,
    GEN_AI_CONVERSATION_ID,
    GRAPH_NODE_ID,
    GRAPH_NODE_PARENT_ID,
    RAW_INPUT: "raw.input",
    RAW_OUTPUT: "raw.output",

    // Vector Database attributes
    DB_SYSTEM: "db.system",
    DB_OPERATION_NAME: "db.operation.name",
    DB_NAMESPACE: "db.namespace",
    DB_VECTOR_QUERY_TOP_K: "db.vector.query.top_k",
    DB_VECTOR_QUERY_FILTER: "db.vector.query.filter",
    DB_VECTOR_QUERY_INCLUDE_METADATA: "db.vector.query.include_metadata",
    DB_VECTOR_QUERY_INCLUDE_VECTORS: "db.vector.query.include_vectors",
    DB_VECTOR_QUERY_SCORE_THRESHOLD: "db.vector.query.score_threshold",
    DB_VECTOR_QUERY_METRIC: "db.vector.query.metric",
    DB_VECTOR_RESULTS_COUNT: "db.vector.results.count",
    DB_VECTOR_RESULTS_SCORES: "db.vector.results.scores",
    DB_VECTOR_RESULTS_IDS: "db.vector.results.ids",
    DB_VECTOR_UPSERT_COUNT: "db.vector.upsert.count",
    DB_VECTOR_UPSERT_DIMENSIONS: "db.vector.upsert.dimensions",
    DB_VECTOR_DELETE_COUNT: "db.vector.delete.count",
    DB_VECTOR_DELETE_ALL: "db.vector.delete.all",
    DB_VECTOR_INDEX_NAME: "db.vector.index.name",
    DB_VECTOR_COLLECTION_NAME: "db.vector.collection.name",
    DB_VECTOR_INDEX_METRIC: "db.vector.index.metric",
    DB_VECTOR_INDEX_DIMENSIONS: "db.vector.index.dimensions",
    DB_VECTOR_NAMESPACE: "db.vector.namespace",
  } as const;
  
  export enum FISpanKind {
    LLM = "LLM",
    CHAIN = "CHAIN",
    TOOL = "TOOL",
    RETRIEVER = "RETRIEVER",
    RERANKER = "RERANKER",
    EMBEDDING = "EMBEDDING",
    AGENT = "AGENT",
    GUARDRAIL = "GUARDRAIL",
    EVALUATOR = "EVALUATOR",
    VECTOR_DB = "VECTOR_DB",
    UNKNOWN = "UNKNOWN",
  }
  
  /**
   * An enum of common mime types. Not exhaustive.
   */
  export enum MimeType {
    TEXT = "text/plain",
    JSON = "application/json",
    AUDIO_WAV = "audio/wav",
  }
  
  export enum LLMSystem {
    OPENAI = "openai",
    ANTHROPIC = "anthropic",
    MISTRALAI = "mistralai",
    COHERE = "cohere",
    VERTEXAI = "vertexai",
    AI21 = "ai21",
    META = "meta",
    AMAZON = "amazon",
    GROQ = "groq",
    GOOGLE_GENERATIVE_AI = "google_generative_ai",
    OLLAMA = "ollama",
    TOGETHER = "together",
    HUGGINGFACE = "huggingface",
    VLLM = "vllm",
    DEEPSEEK = "deepseek",
    FIREWORKS = "fireworks",
    CEREBRAS = "cerebras",
    XAI = "xai",
  }

  export enum LLMProvider {
    OPENAI = "openai",
    ANTHROPIC = "anthropic",
    MISTRALAI = "mistralai",
    COHERE = "cohere",
    // Cloud Providers of LLM systems
    GOOGLE = "google",
    AWS = "aws",
    AZURE = "azure",
    GROQ = "groq",
    GOOGLE_GENERATIVE_AI = "google_generative_ai",
    OLLAMA = "ollama",
    TOGETHER = "together",
    HUGGINGFACE = "huggingface",
    VLLM = "vllm",
    DEEPSEEK = "deepseek",
    FIREWORKS = "fireworks",
    CEREBRAS = "cerebras",
    XAI = "xai",
  }

  /**
   * Vector Database Semantic Conventions
   *
   * Based on OpenTelemetry database semantic conventions with extensions
   * for vector-specific operations.
   */

  // Semantic attribute prefixes for vector databases
  export const VectorDBAttributePrefixes = {
    db: "db",
    dbVector: "db.vector",
    dbVectorQuery: "db.vector.query",
    dbVectorResults: "db.vector.results",
    dbVectorUpsert: "db.vector.upsert",
    dbVectorDelete: "db.vector.delete",
    dbVectorIndex: "db.vector.index",
    dbVectorCollection: "db.vector.collection",
  } as const;

  // Core DB attributes (OTEL standard)
  export const DB_SYSTEM = "db.system" as const;
  export const DB_OPERATION_NAME = "db.operation.name" as const;
  export const DB_NAMESPACE = "db.namespace" as const;

  // Query attributes
  export const DB_VECTOR_QUERY_TOP_K = "db.vector.query.top_k" as const;
  export const DB_VECTOR_QUERY_FILTER = "db.vector.query.filter" as const;
  export const DB_VECTOR_QUERY_INCLUDE_METADATA = "db.vector.query.include_metadata" as const;
  export const DB_VECTOR_QUERY_INCLUDE_VECTORS = "db.vector.query.include_vectors" as const;
  export const DB_VECTOR_QUERY_SCORE_THRESHOLD = "db.vector.query.score_threshold" as const;
  export const DB_VECTOR_QUERY_METRIC = "db.vector.query.metric" as const;

  // Result attributes
  export const DB_VECTOR_RESULTS_COUNT = "db.vector.results.count" as const;
  export const DB_VECTOR_RESULTS_SCORES = "db.vector.results.scores" as const;
  export const DB_VECTOR_RESULTS_IDS = "db.vector.results.ids" as const;

  // Upsert/Insert attributes
  export const DB_VECTOR_UPSERT_COUNT = "db.vector.upsert.count" as const;
  export const DB_VECTOR_UPSERT_DIMENSIONS = "db.vector.upsert.dimensions" as const;

  // Delete attributes
  export const DB_VECTOR_DELETE_COUNT = "db.vector.delete.count" as const;
  export const DB_VECTOR_DELETE_ALL = "db.vector.delete.all" as const;

  // Index/Collection attributes
  export const DB_VECTOR_INDEX_NAME = "db.vector.index.name" as const;
  export const DB_VECTOR_COLLECTION_NAME = "db.vector.collection.name" as const;
  export const DB_VECTOR_INDEX_METRIC = "db.vector.index.metric" as const;
  export const DB_VECTOR_INDEX_DIMENSIONS = "db.vector.index.dimensions" as const;

  // Namespace
  export const DB_VECTOR_NAMESPACE = "db.vector.namespace" as const;

  /**
   * Vector Database Semantic Conventions object
   */
  export const VectorDBSemanticConventions = {
    // Core DB attributes
    DB_SYSTEM,
    DB_OPERATION_NAME,
    DB_NAMESPACE,

    // Query attributes
    DB_VECTOR_QUERY_TOP_K,
    DB_VECTOR_QUERY_FILTER,
    DB_VECTOR_QUERY_INCLUDE_METADATA,
    DB_VECTOR_QUERY_INCLUDE_VECTORS,
    DB_VECTOR_QUERY_SCORE_THRESHOLD,
    DB_VECTOR_QUERY_METRIC,

    // Result attributes
    DB_VECTOR_RESULTS_COUNT,
    DB_VECTOR_RESULTS_SCORES,
    DB_VECTOR_RESULTS_IDS,

    // Upsert/Insert attributes
    DB_VECTOR_UPSERT_COUNT,
    DB_VECTOR_UPSERT_DIMENSIONS,

    // Delete attributes
    DB_VECTOR_DELETE_COUNT,
    DB_VECTOR_DELETE_ALL,

    // Index/Collection attributes
    DB_VECTOR_INDEX_NAME,
    DB_VECTOR_COLLECTION_NAME,
    DB_VECTOR_INDEX_METRIC,
    DB_VECTOR_INDEX_DIMENSIONS,

    // Namespace
    DB_VECTOR_NAMESPACE,
  } as const;

  /**
   * Supported vector database systems
   */
  export enum VectorDBSystem {
    CHROMADB = "chromadb",
    PINECONE = "pinecone",
    QDRANT = "qdrant",
    WEAVIATE = "weaviate",
    MILVUS = "milvus",
    PGVECTOR = "pgvector",
    REDIS = "redis",
    MONGODB = "mongodb",
    LANCEDB = "lancedb",
  }

  /**
   * Vector distance/similarity metrics
   */
  export enum VectorMetric {
    COSINE = "cosine",
    EUCLIDEAN = "euclidean",
    DOT_PRODUCT = "dot_product",
    L2 = "l2",
    IP = "ip",
    HAMMING = "hamming",
  }