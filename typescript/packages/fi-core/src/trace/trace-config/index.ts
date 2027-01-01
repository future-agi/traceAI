export { TraceConfigOptions, TraceConfig } from "./types";
export {
  FI_BASE64_IMAGE_MAX_LENGTH,
  FI_HIDE_EMBEDDING_VECTORS,
  DEFAULT_BASE64_IMAGE_MAX_LENGTH,
  DEFAULT_HIDE_EMBEDDING_VECTORS,
  DEFAULT_HIDE_INPUTS,
  DEFAULT_HIDE_INPUT_IMAGES,
  DEFAULT_HIDE_INPUT_MESSAGES,
  DEFAULT_HIDE_INPUT_TEXT,
  DEFAULT_HIDE_OUTPUTS,
  DEFAULT_HIDE_OUTPUT_MESSAGES,
  DEFAULT_HIDE_OUTPUT_TEXT,
  FI_HIDE_INPUTS,
  FI_HIDE_INPUT_IMAGES,
  FI_HIDE_INPUT_MESSAGES,
  FI_HIDE_INPUT_TEXT,
  FI_HIDE_OUTPUTS,
  FI_HIDE_OUTPUT_MESSAGES,
  FI_HIDE_OUTPUT_TEXT,
  FI_HIDE_ERROR_DETAILS,
  FI_PII_REDACTION,
  FI_SECRET_REDACTION,
  DEFAULT_PII_REDACTION,
  DEFAULT_SECRET_REDACTION,
  HIDE_ERROR_DETAILS_IMPLIED_BY,
  REDACTED_VALUE,
} from "./constants";
export { generateTraceConfig } from "./traceConfig";
export {
  ERROR_TYPE,
  ERROR_MESSAGE,
  ERROR_TYPE_OTHER,
  ERROR_DETAIL_ATTRIBUTE_KEYS,
  EXCEPTION_EVENT_NAME,
  EXCEPTION_TYPE,
  EXCEPTION_MESSAGE,
  EXCEPTION_STACKTRACE,
  EXCEPTION_ESCAPED,
  getErrorType,
  getExceptionType,
  getErrorMessage,
  stripStackTrace,
} from "./errorDetails";
export { FITracer } from "./FITracer";
export { activeFIContext, runInFIContext } from "./activeContext";
export { type FISpan } from "./FISpan";
export { redactSecretsInString, redactSecretsInValue } from "./piiRedaction";
export {
  maskAttributesInOrder as maskAttributes,
  redactPiiInOrder as redactPiiInString,
  redactPiiInValueInOrder as redactPiiInValue,
} from "./maskingRules";
