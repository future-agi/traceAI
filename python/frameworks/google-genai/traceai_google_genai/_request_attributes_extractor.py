import inspect
import logging
import base64
from enum import Enum
from typing import Any, Callable, Dict, Iterable, Iterator, Mapping, Tuple, TypeVar, cast

from google.genai.types import Content, FunctionCall, FunctionResponse, Part, UserContent
from opentelemetry.util.types import AttributeValue

from fi_instrumentation import safe_json_dumps
from traceai_google_genai._utils import (
    _as_input_attributes,
    _io_value_and_type,
)
from fi_instrumentation.fi_types import (
    MessageAttributes,
    MessageContentAttributes,
    FiLLMProviderValues,
    FiSpanKindValues,
    SpanAttributes,
    ToolAttributes,
    ToolCallAttributes,
)

__all__ = ("_RequestAttributesExtractor",)

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


class _ToolName(str):
    """A name that is written without quotes in the text of a configuration object."""

    def __repr__(self) -> str:
        return str(self)


def _with_tool_names(config: Any) -> Any:
    """The configuration as it is recorded, with the qualified name of each Python function among its tools."""
    tools = config.get("tools") if isinstance(config, dict) else getattr(config, "tools", None)
    if not isinstance(tools, (list, tuple)) or not any(callable(tool) for tool in tools):
        return config
    names = [
        _ToolName(getattr(tool, "__qualname__", None) or type(tool).__qualname__) if callable(tool) else tool
        for tool in tools
    ]
    return {**config, "tools": names} if isinstance(config, dict) else config.model_copy(update={"tools": names})


class _RequestAttributesExtractor:
    __slots__ = ()

    def get_attributes_from_request(
        self,
        request_parameters: Mapping[str, Any],
    ) -> Iterator[Tuple[str, AttributeValue]]:
        yield SpanAttributes.GEN_AI_SPAN_KIND, FiSpanKindValues.LLM.value
        yield SpanAttributes.GEN_AI_PROVIDER_NAME, FiLLMProviderValues.GOOGLE.value
        try:
            recorded = dict(request_parameters)
            if recorded.get("config"):
                recorded["config"] = _with_tool_names(recorded["config"])
            yield from _as_input_attributes(
                _io_value_and_type(recorded),
            )
        except Exception:
            logger.exception(
                f"Failed to get input attributes from request parameters of "
                f"type {type(request_parameters)}"
            )

        # Extract tools as high-priority attributes (avoid 128 attribute limit dropping them)
        if isinstance(request_parameters, Mapping):
            if config := request_parameters.get("config", None):
                yield from self._get_tools_from_config(config)

    def get_extra_attributes_from_request(
        self,
        request_parameters: Mapping[str, Any],
    ) -> Iterator[Tuple[str, AttributeValue]]:
        # Start an index for the messages since we want to start with system instruction
        input_messages_index = 0
        if not isinstance(request_parameters, Mapping):
            return

        # The response's model replaces this one; a failed request has only this one.
        if model := request_parameters.get("model"):
            yield SpanAttributes.GEN_AI_REQUEST_MODEL, model

        if config := request_parameters.get("config"):
            # config can either be a TypedDict or a pydantic object so we need to handle both cases
            if isinstance(config, dict):
                system_instruction = config.get("system_instruction") or config.get("systemInstruction")
                config_json = safe_json_dumps(_with_tool_names(config))
            else:
                system_instruction = getattr(config, "system_instruction", None)
                config_json = self._serialize_config_safely(config)
            yield (
                SpanAttributes.GEN_AI_REQUEST_PARAMETERS,
                config_json,
            )

            # We push the system instruction to the first message for replay and consistency
            if system_instruction:
                for attr, value in self._get_attributes_from_system_instruction(system_instruction):
                    yield f"{SpanAttributes.GEN_AI_INPUT_MESSAGES}.{input_messages_index}.{attr}", value
                yield (
                    f"{SpanAttributes.GEN_AI_INPUT_MESSAGES}.{input_messages_index}.{MessageAttributes.MESSAGE_ROLE}",
                    "system",
                )
                input_messages_index += 1

            # Tools are now extracted in get_attributes_from_request for higher priority

        if input_contents := request_parameters.get("contents"):
            if isinstance(input_contents, list):
                for input_content in input_contents:
                    for attr, value in self._get_attributes_from_message_param(input_content):
                        yield (
                            f"{SpanAttributes.GEN_AI_INPUT_MESSAGES}.{input_messages_index}.{attr}",
                            value,
                        )
                    # Move on to the next message
                    input_messages_index += 1
            else:
                for attr, value in self._get_attributes_from_message_param(input_contents):
                    # Default to index 0 for a single message
                    yield (
                        f"{SpanAttributes.GEN_AI_INPUT_MESSAGES}.{input_messages_index}.{attr}",
                        value,
                    )

    def _get_attributes_from_system_instruction(self, instruction: Any) -> Iterator[Tuple[str, AttributeValue]]:
        """The content of the system message, for every form the SDK accepts.

        An instruction whose text cannot be read is recorded as JSON.
        """
        content = instruction
        try:
            if isinstance(content, (list, tuple)):
                texts = (part if isinstance(part, str) else get_attribute(part, "text") for part in content)
                content = "\n".join(text for text in texts if text)
            elif isinstance(content, dict):
                content = (Content if "parts" in content else Part).model_validate(content)
            attributes = []
            if content and isinstance(content, (str, Content, Part)):
                attributes = [
                    (attr, value)
                    for attr, value in self._get_attributes_from_message_param(content)
                    if attr != MessageAttributes.MESSAGE_ROLE
                ]
        except Exception as error:
            logger.warning("Could not read the system instruction (%s)", type(error).__name__)
            attributes = []
        yield from attributes or [(MessageAttributes.MESSAGE_CONTENT, safe_json_dumps(instruction))]

    def _serialize_config_safely(self, config: Any) -> str:
        """
        Serialize a config object to JSON, handling Pydantic model classes
        that can't be directly serialized.
        """
        # Create a copy with serializable values - excluding tools which may contain a python
        # function object which will fail to serialize correctly later on
        config_dict = config.model_dump(exclude_none=True, exclude={"tools"})

        # Handle response_schema if it's a Pydantic model class
        if "response_schema" in config_dict:
            response_schema = config_dict["response_schema"]
            if hasattr(response_schema, "__pydantic_core_schema__"):
                # It's a Pydantic model class, convert to schema name or string representation
                config_dict["response_schema"] = getattr(
                    response_schema, "__name__", str(response_schema)
                )
            elif hasattr(response_schema, "model_json_schema"):
                # It's a Pydantic model instance, use its schema
                config_dict["response_schema"] = response_schema.model_json_schema()

        return safe_json_dumps(config_dict)

    def _get_tools_from_config(self, config: Any) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract tools from the GenerateContentConfig object."""
        if not hasattr(config, "tools") or not config.tools:
            return

        tools = config.tools
        if not isinstance(tools, list):
            return

        tool_index = 0  # Track across all function declarations

        for tool in tools:
            try:
                # Handle different types of tools
                if callable(tool):
                    # Python function for automatic function calling
                    tool_dict = self._convert_automatic_function_to_schema(tool)
                elif hasattr(tool, "model_dump"):
                    # Pydantic model
                    tool_dict = tool.model_dump(exclude_none=True)
                elif hasattr(tool, "__dict__"):
                    # Regular object with attributes
                    tool_dict = self._convert_tool_to_dict(tool)
                else:
                    # Already a dict or other serializable format
                    tool_dict = tool

                # Extract function declarations and create separate tool entries
                if isinstance(tool_dict, dict) and "function_declarations" in tool_dict:
                    function_declarations = tool_dict["function_declarations"]
                    if isinstance(function_declarations, list):
                        for func_decl in function_declarations:
                            # Convert Google GenAI format to flattened format
                            flattened_format = self._convert_to_flattened_format(func_decl)
                            yield (
                                f"{SpanAttributes.GEN_AI_TOOL_DEFINITIONS}.{tool_index}.{ToolAttributes.TOOL_JSON_SCHEMA}",
                                safe_json_dumps(flattened_format),
                            )
                            tool_index += 1
                else:
                    # Tool doesn't have function_declarations, use as-is
                    yield (
                        f"{SpanAttributes.GEN_AI_TOOL_DEFINITIONS}.{tool_index}.{ToolAttributes.TOOL_JSON_SCHEMA}",
                        safe_json_dumps(tool_dict),
                    )
                    tool_index += 1

            except Exception:
                logger.exception(f"Failed to serialize tool: {tool}")

    def _convert_to_flattened_format(self, func_decl: Dict[str, Any]) -> Dict[str, Any]:
        """Convert Google GenAI function declaration to flattened format."""
        flattened_tool = {}

        # Copy name and description directly
        if "name" in func_decl:
            flattened_tool["name"] = func_decl["name"]
        if "description" in func_decl:
            flattened_tool["description"] = func_decl["description"]

        # flatten parameters
        if "parameters" in func_decl:
            flattened_tool["parameters"] = func_decl["parameters"]

        return flattened_tool

    def _convert_automatic_function_to_schema(self, func: Callable[..., Any]) -> Dict[str, Any]:
        """Convert a Python function to a tool schema for automatic function calling."""
        import inspect
        from typing import get_type_hints

        # Get function metadata - cast to tell mypy that functions have these attributes
        func_name = cast(Any, func).__name__
        func_doc = cast(Any, func).__doc__ or ""

        # Get function signature
        sig = inspect.signature(func)
        type_hints = get_type_hints(func)

        # Build parameters schema
        parameters_schema = self._build_parameters_schema(sig, type_hints)

        # Return in Google GenAI Tool format
        return {
            "function_declarations": [
                {
                    "name": func_name,
                    "description": func_doc.strip() or f"Function {func_name}",
                    "parameters": parameters_schema,
                }
            ]
        }

    def _build_parameters_schema(
        self, sig: inspect.Signature, type_hints: Dict[str, type]
    ) -> Dict[str, Any]:
        """Build JSON schema for function parameters."""
        properties = {}
        required = []

        for param_name, param in sig.parameters.items():
            if param_name == "self":
                continue

            # Determine if parameter is required (no default value)
            if param.default == inspect.Parameter.empty:
                required.append(param_name)

            # Get parameter type information
            param_type = type_hints.get(param_name, str)
            param_info = {"type": self._python_type_to_json_schema_type(param_type)}

            # Add description from docstring if available
            param_info["description"] = f"Parameter {param_name}"

            properties[param_name] = param_info

        # Build the schema
        parameters_schema = {"type": "object", "properties": properties}

        if required:
            parameters_schema["required"] = required

        return parameters_schema

    def _python_type_to_json_schema_type(self, python_type: type) -> str:
        """Convert Python type to JSON schema type string."""
        if python_type is str:
            return "string"
        elif python_type is int:
            return "integer"
        elif python_type is float:
            return "number"
        elif python_type is bool:
            return "boolean"
        elif python_type is list:
            return "array"
        elif python_type is dict:
            return "object"
        else:
            # Default to string for unknown types
            return "string"

    def _convert_tool_to_dict(self, tool: Any) -> Dict[str, Any]:
        """Convert a Tool object to a dictionary representation."""
        try:
            # Handle Google GenAI Tool object
            if hasattr(tool, "function_declarations"):
                func_declarations = []
                for func_decl in tool.function_declarations:
                    if hasattr(func_decl, "model_dump"):
                        func_declarations.append(func_decl.model_dump(exclude_none=True))
                    else:
                        # Manually extract attributes
                        func_dict = {
                            "name": getattr(func_decl, "name", None),
                            "description": getattr(func_decl, "description", None),
                        }

                        # Handle parameters which might be a Schema object
                        parameters = getattr(func_decl, "parameters", None)
                        if parameters is not None:
                            if hasattr(parameters, "model_dump"):
                                func_dict["parameters"] = parameters.model_dump(exclude_none=True)
                            elif hasattr(parameters, "__dict__"):
                                func_dict["parameters"] = parameters.__dict__
                            else:
                                func_dict["parameters"] = parameters

                        # Remove None values
                        func_dict = {k: v for k, v in func_dict.items() if v is not None}
                        func_declarations.append(func_dict)

                return {"function_declarations": func_declarations}
            else:
                # Fallback: convert all attributes to dict
                return {k: v for k, v in tool.__dict__.items() if not k.startswith("_")}
        except Exception:
            logger.exception(f"Failed to convert tool to dict: {tool}")
            return {}

    def _get_attributes_from_message_param(
        self,
        input_contents: Mapping[str, Any],
    ) -> Iterator[Tuple[str, AttributeValue]]:
        # https://github.com/googleapis/python-genai/blob/6e55222895a6639d41e54202e3d9a963609a391f/google/genai/models.py#L3890 # noqa: E501
        if isinstance(input_contents, str):
            # When provided a string, the GenAI SDK ingests it as
            # a UserContent object with role "user"
            # https://googleapis.github.io/python-genai/index.html#provide-a-string
            yield (MessageAttributes.MESSAGE_CONTENT, input_contents)
            yield (MessageAttributes.MESSAGE_ROLE, "user")
        elif isinstance(input_contents, Content) or isinstance(input_contents, UserContent):
            yield from self._get_attributes_from_content(input_contents)
        elif isinstance(input_contents, Part):
            yield from self._get_attributes_from_part(input_contents, 0)
        else:
            # TODO: Implement for File, PIL_Image
            logger.exception(f"Unexpected input contents type: {type(input_contents)}")

    def _get_attributes_from_content(
        self, content: Content
    ) -> Iterator[Tuple[str, AttributeValue]]:
        if role := get_attribute(content, "role"):
            yield (
                MessageAttributes.MESSAGE_ROLE,
                role.value if isinstance(role, Enum) else role,
            )
        else:
            yield (
                MessageAttributes.MESSAGE_ROLE,
                "user",
            )
        # Process parts as separate content items
        if parts := get_attribute(content, "parts"):
            yield from self._get_attributes_from_parts(parts)

    def _get_attributes_from_function_call(
        self, function_call: FunctionCall, tool_call_index: int
    ) -> Iterator[Tuple[str, AttributeValue]]:
        if name := get_attribute(function_call, "name"):
            if isinstance(name, str):
                yield (
                    MessageAttributes.MESSAGE_TOOL_CALLS
                    + f".{tool_call_index}."
                    + ToolCallAttributes.TOOL_CALL_FUNCTION_NAME,
                    name,
                )
        if args := get_attribute(function_call, "args"):
            yield (
                MessageAttributes.MESSAGE_TOOL_CALLS
                + f".{tool_call_index}."
                + ToolCallAttributes.TOOL_CALL_FUNCTION_ARGUMENTS_JSON,
                safe_json_dumps(args),
            )

        if id := get_attribute(function_call, "id"):
            yield (
                MessageAttributes.MESSAGE_TOOL_CALLS
                + f".{tool_call_index}."
                + ToolCallAttributes.TOOL_CALL_ID,
                id,
            )

    def _get_attributes_from_function_response(
        self, function_response: FunctionResponse
    ) -> Iterator[Tuple[str, AttributeValue]]:
        if response := get_attribute(function_response, "response"):
            yield (MessageAttributes.MESSAGE_CONTENT, safe_json_dumps(response))
        if id := get_attribute(function_response, "id"):
            yield (
                MessageAttributes.MESSAGE_TOOL_CALL_ID,
                id,
            )

    def _get_attributes_from_parts(self, parts: list[Part]) -> Iterator[Tuple[str, AttributeValue]]:
        """Process parts as separate content items under message.contents.{index}"""
        content_index = 0
        tool_call_index = 0
        
        for part in parts:
            # Check if this part is a tool call or function response (not a content item)
            part_attrs = list(self._get_attributes_from_part(part, tool_call_index))
            has_tool_calls = any(
                attr.startswith(MessageAttributes.MESSAGE_TOOL_CALLS) 
                for attr, _ in part_attrs
            )
            has_tool_call_id = any(
                attr == MessageAttributes.MESSAGE_TOOL_CALL_ID 
                for attr, _ in part_attrs
            )
            
            if has_tool_calls or has_tool_call_id:
                # Tool calls and function responses are not content items
                for attr, value in part_attrs:
                    if attr.startswith(MessageAttributes.MESSAGE_TOOL_CALLS):
                        tool_call_index = self._extract_tool_call_index(attr) + 1
                    yield (attr, value)
            else:
                # This is a content item (text, image, audio, video)
                for attr, value in part_attrs:
                    # Map attributes to messageContent.* format
                    if attr == MessageAttributes.MESSAGE_CONTENT:
                        # Text content
                        yield (
                            f"{MessageAttributes.MESSAGE_CONTENTS}.{content_index}.{MessageContentAttributes.MESSAGE_CONTENT_TYPE}",
                            "text",
                        )
                        yield (
                            f"{MessageAttributes.MESSAGE_CONTENTS}.{content_index}.{MessageContentAttributes.MESSAGE_CONTENT_TEXT}",
                            value,
                        )
                    elif attr == MessageContentAttributes.MESSAGE_CONTENT_TYPE:
                        # Media content type
                        yield (
                            f"{MessageAttributes.MESSAGE_CONTENTS}.{content_index}.{MessageContentAttributes.MESSAGE_CONTENT_TYPE}",
                            value,
                        )
                    elif attr in (
                        MessageContentAttributes.MESSAGE_CONTENT_IMAGE,
                        MessageContentAttributes.MESSAGE_CONTENT_AUDIO,
                        MessageContentAttributes.MESSAGE_CONTENT_VIDEO,
                    ):
                        # Media content data
                        yield (
                            f"{MessageAttributes.MESSAGE_CONTENTS}.{content_index}.{attr}",
                            value,
                        )
                content_index += 1

    def _extract_tool_call_index(self, attr: str) -> int:
        """Extract tool call index from message tool call attribute key.

        Example: 'message.tool_calls.0.function_name' -> 0
        """
        parts = attr.split(".")
        if len(parts) >= 3 and parts[2].isdigit():
            return int(parts[2])
        return 0

    def _get_attributes_from_part(
        self, part: Part, tool_call_index: int
    ) -> Iterator[Tuple[str, AttributeValue]]:
        # https://github.com/googleapis/python-genai/blob/main/google/genai/types.py#L566
        if text := get_attribute(part, "text"):
            yield (
                MessageAttributes.MESSAGE_CONTENT,
                text,
            )
        elif inline_data := get_attribute(part, "inline_data"):
            yield from self._get_attributes_from_inline_data(inline_data)
        elif file_data := get_attribute(part, "file_data"):
            yield from self._get_attributes_from_file_data(file_data)
        elif function_call := get_attribute(part, "function_call"):
            yield from self._get_attributes_from_function_call(function_call, tool_call_index)
        elif function_response := get_attribute(part, "function_response"):
            yield from self._get_attributes_from_function_response(function_response)
        else:
            logger.debug(f"Other field types of parts are not supported yet: {part}")

    def _get_attributes_from_inline_data(
        self, inline_data: Any
    ) -> Iterator[Tuple[str, AttributeValue]]:
        mime_type = get_attribute(inline_data, "mime_type")
        data = get_attribute(inline_data, "data")

        if not mime_type or data is None:
            return

        # Encode data if it's bytes
        if isinstance(data, bytes):
            try:
                data = base64.b64encode(data).decode("utf-8")
            except Exception:
                logger.warning("Failed to base64 encode inline data", exc_info=True)
                return

        # Determine type based on mime_type
        if mime_type.startswith("image/"):
            yield (MessageContentAttributes.MESSAGE_CONTENT_IMAGE, data)
            yield (MessageContentAttributes.MESSAGE_CONTENT_TYPE, "image")
        elif mime_type.startswith("audio/"):
            yield (MessageContentAttributes.MESSAGE_CONTENT_AUDIO, data)
            yield (MessageContentAttributes.MESSAGE_CONTENT_TYPE, "audio")
        elif mime_type.startswith("video/"):
            yield (MessageContentAttributes.MESSAGE_CONTENT_VIDEO, data)
            yield (MessageContentAttributes.MESSAGE_CONTENT_TYPE, "video")

    def _get_attributes_from_file_data(
        self, file_data: Any
    ) -> Iterator[Tuple[str, AttributeValue]]:
        mime_type = get_attribute(file_data, "mime_type")
        file_uri = get_attribute(file_data, "file_uri")

        if not mime_type or not file_uri:
            return

        if mime_type.startswith("image/"):
            yield (MessageContentAttributes.MESSAGE_CONTENT_IMAGE, file_uri)
            yield (MessageContentAttributes.MESSAGE_CONTENT_TYPE, "image")
        elif mime_type.startswith("audio/"):
            yield (MessageContentAttributes.MESSAGE_CONTENT_AUDIO, file_uri)
            yield (MessageContentAttributes.MESSAGE_CONTENT_TYPE, "audio")
        elif mime_type.startswith("video/"):
            yield (MessageContentAttributes.MESSAGE_CONTENT_VIDEO, file_uri)
            yield (MessageContentAttributes.MESSAGE_CONTENT_TYPE, "video")


T = TypeVar("T", bound=type)


def is_iterable_of(lst: Iterable[object], tp: T) -> bool:
    return isinstance(lst, Iterable) and all(isinstance(x, tp) for x in lst)


def get_attribute(obj: Any, attr_name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(attr_name, default)
    return getattr(obj, attr_name, default)