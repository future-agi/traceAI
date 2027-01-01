"""Hides the values of a recorded request that can be a credential.

Integrations record a request as JSON: the call's arguments, its parameters and its tools. Next to
the model and the messages, an SDK also takes connection options there, such as extra headers or the
key of a tool server. The core calls this module for every attribute that holds a request and for
every object it writes as text, so an integration does not have to know these fields.

A hidden member keeps its name and shows ``<redacted>``, headers one by one. Messages, prompts and schemas are not read,
and data of the application stays: words such as ``headers`` or ``token`` count only where a request
or a connection is described.
"""

import json
import re
from typing import Any, Dict, Optional

from . import _server_address
from ._writable import writable

_PARAMETER_KEYS = ("gen_ai.request.parameters", "llm.invocation_parameters")
_TOOL_KEYS = ("gen_ai.tool.definitions", "huggingface.tools")
_INPUT_KEYS = ("input.value", "raw.input")
# A step that prepares a request has it as its output.
_OUTPUT_KEY = "output.value"

# Connection options, hidden wherever they are. Of headers and query values the names stay.
_NAMED_VALUES = frozenset({
    "extraheaders", "extraquery", "defaultheaders", "defaultquery", "httpheaders", "additionalheaders",
    "additionalqueryparameters",
})
_AUTHENTICATION = frozenset({"authconfig", "apiauth", "domainsecrets"})
# The ``type`` of an ``auth`` object that is a credential for a provider to store.
_STORED_CREDENTIALS = ("static_bearer", "mcp_oauth", "environment_variable")
# Objects that describe a connection, settings of a tool that the provider runs, or fields the SDK merges into the request.
_CONNECTIONS = frozenset({
    "additionalbodyparameters", "additionalkwargs", "asyncclientargs", "clientargs", "clientkwargs", "exaaisearch", "extrabody",
    "httpoptions", "lm", "mcpservers", "parallelaisearch", "requestoptions", "streamablehttptransport", "wolframsettings",
})
# Hidden only as a direct member of a request, a tool server or one of _CONNECTIONS. Elsewhere they are
# ordinary words: the headers of a mail or of a table.
_OPTIONS_OF_A_CONNECTION = frozenset({"headers", "cookies", "env"})
# What the fields can be: data, those of a request or a connection, or those of a tool server.
_DATA, _CONNECTION, _SERVER = 0, 1, 2
_SERVERS = frozenset({"mcpservers", "streamablehttptransport"})

# A credential by the end of its name. The names of the second group are ordinary words outside a request.
_KEY_NAME = re.compile(
    r"(?:api_?keys?(?:_string|_secret)?|proxy_?authorization|.(?:secret|password|passwd|passphrase)|"
    r"(?:^|_)(?:access_?key(?:_id)?|(?:account|encryption|oci|private|secret|signing|subscription|virtual)_?key|"
    r"(?:access|ad|api|app|auth|authorization|bearer|bot|client|github|gitlab|hf|id|oauth2?|refresh|service|session|slack|user)"
    r"_?token))$"
)
_CREDENTIAL_WORD = re.compile(
    r"(?:^|_)(?:credentials?|cookie)$|^(?:auth|authentication|authorization|passphrase|passwd|password|secret|token)$"
)
# The names that say it alone, for the inputs of a model or a step that are neither a request nor next to messages.
_CLEAR_KEY_NAME = re.compile(r"(?:(?:^|_)(?:api_key|access_token|auth_token|client_secret)|^hf_token)$")
# Which names count: none, those of a key, all of them here, all of them here and further down.
_NO_NAMES, _KEY_NAMES, _ALL_NAMES, _ALL_LEVELS = 0, 1, 2, 3
# The marker zero-code start already writes in these places.
_MARKER = "<redacted>"
# A SecretStr writes stars, and some integrations write a marker of their own. Both stay.
_HIDDEN_ALREADY = re.compile(r"(?:\*+|[\[<_*]*redacted[\]>_*]*|<API_KEY>)$", re.IGNORECASE)

# What the model reads, and descriptions of data: a member called api_key in there is not a key.
_NOT_READ = frozenset({
    "arguments", "content", "contents", "documents", "examples", "input", "inputexamples", "inputs", "instructions",
    "messages", "prompt", "system", "systeminstruction", "text", "texts",
    "defs", "definitions", "inputschema", "jsonschema", "outputschema", "parameterdefinitions", "parametersjsonschema",
    "properties", "responseformat", "responsejsonschema", "responseschema", "schema",
})
_SCHEMA_TYPES = frozenset({
    "string", "object", "array", "integer", "number", "boolean", "null", "str", "int", "float", "bool", "list", "dict",
})
_MAY_HOLD_ONE = re.compile(
    r'"[\w.\- ]{0,40}(?:headers|query|api_?key|key(?!s|w)|token(?!s)|secret|pass(?:w|phrase)|auth|credential|env|cookie|mcp|server_?url)'
    r'[\w\- ]{0,24}"\s*:|:\s*"mcp(?:_server)?"',
    re.IGNORECASE,
)
_WORD_START = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_MAX_DEPTH = 40


def without_request_credentials(key: Optional[str], value: Any) -> Any:
    """The JSON *value* of the attribute *key* with these values hidden, or the same object when it has none."""
    if key is None or not isinstance(value, str) or value.lstrip()[:1] not in ("{", "["):
        return value
    parameters, tools = key.startswith(_PARAMETER_KEYS), key.startswith(_TOOL_KEYS)
    if not (parameters or tools or key in _INPUT_KEYS or (key == _OUTPUT_KEY and '"messages"' in value)):
        return value
    if _MAY_HOLD_ONE.search(value) is None:
        return value
    try:
        recorded = json.loads(value)
        if key == _OUTPUT_KEY and not _is_prepared_request(recorded):
            return value
        names = _ALL_NAMES if parameters else _NO_NAMES if tools else _names_of(recorded)
        cleaned = _clean(recorded, names, _CONNECTION if names == _ALL_NAMES else _DATA, 0)
        if names == _NO_NAMES and key in _INPUT_KEYS and isinstance(cleaned, dict):
            cleaned = _without_clear_keys(cleaned)
        if cleaned is recorded:
            return value
        # Half of a surrogate pair cannot be exported, so it goes back to its JSON escape.
        return json.dumps(cleaned, ensure_ascii=False).encode("utf-8", "backslashreplace").decode("utf-8")
    except (ValueError, RecursionError):
        return value


def as_json(value: Any, **kwargs: Any) -> str:
    """``json.dumps(value)`` that writes an object JSON cannot hold as text, an SDK's model with these values hidden.

    It does not raise: what ``json.dumps()`` refuses, such as a key that is not text, is written from a copy.
    """
    text = _Text()
    try:
        return _dumps(value, text, kwargs)
    except Exception:  # noqa: BLE001 - see _writable
        text.is_repeated = True
    for options in (kwargs, {}):  # an encoder class of the caller can raise itself
        for depth in _DEPTHS:
            try:
                copy = writable(
                    value, text, depth, sort_keys=bool(options.get("sort_keys")), allow_nan=options.get("allow_nan", True)
                )
                return _dumps(copy, text, options)
            except Exception:  # noqa: BLE001, PERF203 - the next depth, or the next options
                continue
    return json.dumps(f"<{type(value).__name__}>")


# How deep a copy is. The stack of the application can leave little room.
_DEPTHS = (400, 100, 20)


class _Text:
    """Writes an object as text. When a value is written again, each object keeps the text it gave the first time."""

    def __init__(self) -> None:
        self.has_models = False
        self.is_repeated = False
        self._known: Dict[int, Any] = {}

    def __call__(self, item: Any) -> str:
        self.has_models = self.has_models or _is_model(item)
        if self.is_repeated and id(item) in self._known:
            return self._known[id(item)][1]
        try:
            text = _as_text(item, _NO_NAMES, _DATA)
        except Exception:  # noqa: BLE001 - an object without a text must not cost the other values
            text = f"<{type(item).__name__}>"
        self._known[id(item)] = (item, text)  # with the object, so that its id stays its own
        return text


def _dumps(value: Any, text: _Text, options: Dict[str, Any]) -> str:
    written = json.dumps(value, default=text, ensure_ascii=False, **options)
    if text.has_models:
        # json.dumps() does not say in which field an object is, and a model can be one of _CONNECTIONS.
        named = _with_connections_as_text(value, _DATA, 0)
        if named is not value:
            return json.dumps(named, default=text, ensure_ascii=False, **options)
    return written


def _with_connections_as_text(value: Any, connection: int, depth: int) -> Any:
    if depth > _MAX_DEPTH:
        return value
    if isinstance(value, (list, tuple)):
        items = [_with_connections_as_text(item, connection, depth + 1) for item in value]
        return value if all(a is b for a, b in zip(items, value)) else items
    if isinstance(value, dict):
        fields = {}
        for name, field in value.items():
            folded = _folded(_spelled(name))
            below = _DATA if folded in _NOT_READ or folded == "tools" else _connection_in(folded) or connection
            fields[name] = _with_connections_as_text(field, below, depth + 1)
        return value if all(fields[name] is field for name, field in value.items()) else fields
    return _as_text(value, _ALL_LEVELS, connection) if connection and _is_model(value) else value


def _as_text(value: Any, names: int, connection: int) -> str:
    try:
        if _is_model(value):
            value = _clean(value, names, connection, 0)
    except Exception:
        # The class cannot be copied, so its values cannot be hidden.
        return f"<{type(value).__name__}>"
    return str(value)


def _is_model(value: Any) -> bool:
    try:
        return hasattr(type(value), "model_fields") and hasattr(type(value), "model_copy")
    except Exception:  # noqa: BLE001 - a class can raise when it is asked for an attribute
        return False


def _spelled(name: Any) -> str:
    return _WORD_START.sub("_", str(name)).replace("-", "_").lower()


def _folded(spelled: str) -> str:
    return spelled.replace("_", "").lstrip("$")


def _connection_in(folded: str) -> int:
    return _SERVER if folded in _SERVERS else _CONNECTION if folded in _CONNECTIONS else _DATA


def _names_of(value: Any) -> int:
    """The credential names that count at the top of an ``input.value``: a provider call, or the state of an application."""
    if isinstance(value, list) and value:
        value = value[0]
    if not isinstance(value, dict):
        return _NO_NAMES
    if "model" in value and any(name in value for name in ("messages", "contents", "prompt", "input", "inputs", "texts")):
        return _ALL_NAMES
    args = value.get("args")
    if isinstance(args, list) and args and _are_messages(args[0]):
        return _ALL_NAMES
    return _KEY_NAMES if args is not None or any(name in value for name in ("messages", "contents", "prompt")) else _NO_NAMES


def _without_clear_keys(inputs: Dict[str, Any]) -> Dict[str, Any]:
    """The inputs with the text under a _CLEAR_KEY_NAME hidden. Only at the top, below it is data of the application."""
    hidden = {
        name: _MARKER for name, field in inputs.items()
        if isinstance(field, str) and not _is_empty_or_hidden(field) and _CLEAR_KEY_NAME.search(_spelled(name))
    }
    return {**inputs, **hidden} if hidden else inputs


def _are_messages(value: Any) -> bool:
    """Messages given by position, as objects or as text such as ``ChatMessage(...)``."""
    if not isinstance(value, list) or not value:
        return False
    return "role" in value[0] if isinstance(value[0], dict) else isinstance(value[0], str) and value[0].startswith("ChatMessage(")


def _is_prepared_request(value: Any) -> bool:
    return isinstance(value, dict) and "messages" in value and any(name in value for name in ("model", "tools", "tool_choice"))


def _is_tool_server(fields: Dict[str, Any]) -> bool:
    return (
        fields.get("type") in ("mcp", "mcp_server") or "server_url" in fields or "serverUrl" in fields
        or (fields.get("type") == "connector" and ("connector_id" in fields or "connectorId" in fields))
        or (fields.get("type") == "stdio" and "command" in fields)
    )


def _is_schema(value: Any) -> bool:
    return isinstance(value, dict) and (
        "$defs" in value or "$ref" in value or isinstance(value.get("properties"), dict)
        or (isinstance(value.get("type"), str) and value["type"] in _SCHEMA_TYPES)
    )


def _clean(value: Any, names: int, connection: int, depth: int) -> Any:
    if depth > _MAX_DEPTH:
        return value
    if isinstance(value, (list, tuple)):
        items = [_clean(item, names, connection, depth + 1) for item in value]
        return value if all(a is b for a, b in zip(items, value)) else items
    if isinstance(value, dict):
        return _clean_fields(value, names, connection, depth) or value
    if _is_model(value):
        fields = value.__dict__
        if "headers" in fields and ("timeout" in fields or "base_url" in fields):
            # The options of an HTTP client, also when they are not in one of _CONNECTIONS.
            names, connection = _ALL_LEVELS, _SERVER
        cleaned = _clean_fields(dict(fields), names, connection, depth)
        if cleaned is not None:
            return value.model_copy(update={name: field for name, field in cleaned.items() if field is not fields[name]})
    return value


def _clean_fields(fields: Dict[str, Any], names: int, connection: int, depth: int) -> Optional[Dict[str, Any]]:
    """The fields with these values hidden, or None when there is nothing to hide.

    *names* says which credential names count here, *connection* what the fields are.
    """
    if _is_schema(fields):
        return None
    if _is_tool_server(fields):
        names, connection = _ALL_LEVELS, _SERVER
    elif fields.get("type") == "openai_hosted":
        # An environment that the provider runs. It has an ``env`` too.
        connection = _CONNECTION
    if names == _ALL_LEVELS:
        nested = _ALL_LEVELS
    else:
        # What a request nests is mostly data. There only the names count that are always a key.
        nested = _KEY_NAMES if names == _ALL_NAMES or (names and depth) else _NO_NAMES
    cleaned = {}
    for name, field in fields.items():
        spelled = _spelled(name)
        folded = _folded(spelled)
        if _is_empty_or_hidden(field) or folded in _NOT_READ or _is_schema(field):
            cleaned[name] = field
        elif folded in _NAMED_VALUES or (connection and folded in _OPTIONS_OF_A_CONNECTION and _is_mapping(field)):
            cleaned[name] = _hide_the_values(field)
        elif (
            folded in _AUTHENTICATION
            or (folded == "auth" and isinstance(field, dict) and field.get("type") in _STORED_CREDENTIALS)
            or (names and _KEY_NAME.search(spelled))
            or (names >= _ALL_NAMES and _CREDENTIAL_WORD.search(spelled))
        ):
            cleaned[name] = _MARKER
        elif connection == _SERVER and folded in ("serverurl", "url") and isinstance(field, str):
            address = _server_address.without_credentials(field)
            cleaned[name] = field if address == field else address
        elif folded == "mcpservers" and isinstance(field, dict) and all(isinstance(server, dict) for server in field.values()):
            # The servers by the name the application gave them.
            servers = list(field.values())
            hidden = _clean(servers, _ALL_LEVELS, _SERVER, depth + 1)
            cleaned[name] = field if hidden is servers else dict(zip(field, hidden))
        elif folded in _CONNECTIONS or (names and folded == "headers") or (names >= _ALL_NAMES and folded == "datasources"):
            cleaned[name] = _clean(field, _ALL_LEVELS, _connection_in(folded), depth + 1)
        elif folded == "kwargs":
            # More arguments of the same call, or all of them.
            request = _names_of(field) == _ALL_NAMES
            cleaned[name] = _clean(field, _ALL_NAMES if request else names, connection or int(request), depth + 1)
        elif folded == "tools":
            # A tool can take a parameter with any name. Only a tool server among them is read.
            cleaned[name] = _clean(field, _NO_NAMES, _DATA, depth + 1)
        else:
            cleaned[name] = _clean(field, nested, _DATA, depth + 1)
    return None if all(cleaned[name] is field for name, field in fields.items()) else cleaned


def _hide_the_values(field: Any) -> Any:
    """The names with a marker for each value, or only the marker when the field is not an object."""
    if not isinstance(field, dict):
        return _MARKER
    hidden = {
        name: value if value is None or (isinstance(value, str) and _is_empty_or_hidden(value)) else _MARKER
        for name, value in field.items()
    }
    return field if all(hidden[name] is value for name, value in field.items()) else hidden


def _is_mapping(field: Any) -> bool:
    """An object, also as text such as ``Headers({...})``, or a list of pairs, but not the header row of a table."""
    if isinstance(field, str):
        return field[-1] in ")]}>"
    return isinstance(field, dict) or (isinstance(field, (list, tuple)) and isinstance(field[0], (list, tuple)))


def _is_empty_or_hidden(field: Any) -> bool:
    if isinstance(field, str):
        return not field or _HIDDEN_ALREADY.match(field) is not None
    # An SDK can have a model of its own for a field that is not set, which is false like an empty list.
    return field is None or isinstance(field, (bool, int, float)) or ((isinstance(field, (dict, list, tuple)) or _is_model(field)) and not field)
