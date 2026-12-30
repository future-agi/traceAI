"""Leaves the values of a request that can be a credential out of what is recorded.

Connection options are left out whole; a member that is a credential by its name keeps its name.
Integrations record a request as JSON: the call's arguments, its parameters and its tools. Next to
the model and the messages, an SDK also takes connection options there, such as extra headers or the
key of a tool server. The core calls this module for every attribute that holds a request and for
every object it writes as text, so an integration does not have to know these fields.

Names are compared without case, ``_`` and ``-``. Messages, prompts and JSON schemas are not read.
"""

import json
import re
from typing import Any, Dict, Optional

# Attributes that always describe a request or its tools. ``input.value`` can also be text or data of the application.
_REQUEST_KEYS = ("gen_ai.request.parameters", "llm.invocation_parameters", "gen_ai.tool.definitions", "huggingface.tools")
_INPUT_KEYS = ("input.value", "raw.input")

# Connection options: left out wherever they are.
_OPTIONS = frozenset({
    "extraheaders", "extraquery", "defaultheaders", "defaultquery", "httpheaders", "additionalheaders",
    "additionalqueryparameters", "authconfig", "apiauth",
})
# Left out only inside a request, a tool server or one of _CONTAINERS: elsewhere they are ordinary words.
_OPTIONS_OF_A_REQUEST = frozenset({"headers", "cookies", "env"})
_CONTAINERS = frozenset({
    "additionalbodyparameters", "asyncclientargs", "clientargs", "clientkwargs", "extrabody", "httpoptions",
    "mcpservers", "requestoptions", "streamablehttptransport",
})
_CREDENTIAL = re.compile(
    r"(?:api_?key(?:string|secret)?|accesskey|accesskeyid|secretkey|privatekey|clientsecret|"
    r"(?:access|ad|api|auth|authorization|bearer|hf|id|refresh|session)token|credentials?)$"
    r"|^(?:authorization|token|secret|password|passwd)$"
)
# In the place of a member that is a credential by its name: the marker zero-code start already writes there.
_MARKER = "<redacted>"
# A SecretStr writes stars, and some integrations write a marker of their own. Both stay.
_HIDDEN_ALREADY = re.compile(r"(?:\*+|[\[<_*]*redacted[\]>_*]*|<API_KEY>)$", re.IGNORECASE)
# What the model reads, and descriptions of data: a member called api_key in there is not a key.
_NOT_READ = frozenset({
    "content", "contents", "documents", "input", "inputs", "instructions", "messages", "prompt", "system",
    "systeminstruction", "text", "texts",
    "defs", "inputschema", "jsonschema", "parameters", "parametersjsonschema", "properties", "responseformat",
    "responsejsonschema", "responseschema", "schema",
})
_MAY_HOLD_ONE = re.compile(
    r'"[\w.\- ]{0,40}(?:headers|query|key(?!s|w)|token(?!s)|secret|passw|auth|credential|env|cookies)[\w\- ]{0,24}"\s*:',
    re.IGNORECASE,
)
_MAX_DEPTH = 40


def without_request_credentials(key: Optional[str], value: Any) -> Any:
    """The JSON *value* of the attribute *key* without these fields, or the same object when it has none."""
    if key is None or not isinstance(value, str) or value.lstrip()[:1] not in ("{", "["):
        return value
    request = key.startswith(_REQUEST_KEYS)
    if not (request or key in _INPUT_KEYS) or _MAY_HOLD_ONE.search(value) is None:
        return value
    try:
        recorded = json.loads(value)
        cleaned = _clean(recorded, request or _is_request(recorded), 0)
        if cleaned is recorded:
            return value
        # Half of a surrogate pair cannot be exported, so it goes back to its JSON escape.
        return json.dumps(cleaned, ensure_ascii=False).encode("utf-8", "backslashreplace").decode("utf-8")
    except (ValueError, RecursionError):
        return value


def as_text(value: Any) -> str:
    """``str(value)`` for an object that JSON cannot hold, without these fields when it is an SDK's model."""
    try:
        if _is_model(value):
            value = _clean(value, False, 0)
    except Exception:
        # The class cannot be copied, so its fields cannot be left out.
        return f"<{type(value).__name__}>"
    return str(value)


def _fold(name: Any) -> str:
    return str(name).replace("_", "").replace("-", "").lower()


def _is_model(value: Any) -> bool:
    return hasattr(type(value), "model_fields") and hasattr(type(value), "model_copy")


def _is_request(value: Any) -> bool:
    return isinstance(value, dict) and (
        any(name in value for name in ("messages", "contents", "prompt"))
        or ("model" in value and any(name in value for name in ("input", "inputs", "texts")))
    )


def _is_tool_server(fields: Dict[str, Any]) -> bool:
    return fields.get("type") == "mcp" or "server_url" in fields


def _clean(value: Any, request: bool, depth: int) -> Any:
    if depth > _MAX_DEPTH:
        return value
    if isinstance(value, (list, tuple)):
        items = [_clean(item, request, depth + 1) for item in value]
        return value if all(a is b for a, b in zip(items, value)) else items
    if isinstance(value, dict):
        kept = _clean_fields(value, request, depth)
        return value if kept is None else {name: field for name, field in kept.items() if field is not _LEFT_OUT}
    if _is_model(value):
        kept = _clean_fields(dict(value.__dict__), request, depth)
        if kept is None:
            return value
        changed = {name: None if field is _LEFT_OUT else field for name, field in kept.items() if field is not value.__dict__[name]}
        return value.model_copy(update=changed)
    return value


_LEFT_OUT = object()


def _clean_fields(fields: Dict[str, Any], request: bool, depth: int) -> Optional[Dict[str, Any]]:
    """The fields with ``_LEFT_OUT`` or the marker in the place of these, or None when nothing changes."""
    request = request or _is_tool_server(fields)
    kept = {}
    for name, field in fields.items():
        folded = _fold(name)
        if _is_empty_or_hidden(field):
            kept[name] = field
        elif folded in _OPTIONS or (request and folded in _OPTIONS_OF_A_REQUEST and not isinstance(field, str)):
            kept[name] = _LEFT_OUT
        elif request and _CREDENTIAL.search(folded):
            kept[name] = _MARKER
        elif folded in _NOT_READ or field is None or isinstance(field, (str, int, float)):
            kept[name] = field
        else:
            kept[name] = _clean(field, request or folded in _CONTAINERS, depth + 1)
    return None if all(kept[name] is field for name, field in fields.items()) else kept


def _is_empty_or_hidden(field: Any) -> bool:
    if isinstance(field, str):
        return not field or _HIDDEN_ALREADY.match(field) is not None
    return field is None or isinstance(field, (bool, int, float)) or (isinstance(field, (dict, list, tuple)) and not field)
