"""Which arguments of a Portkey call are recorded, and in what form."""

import re
from typing import Any, Dict, Iterator, Mapping

# Recorded as they are given.
_INFERENCE_PARAMETERS = frozenset({
    "model", "messages", "prompt_id", "variables", "stream", "temperature", "max_tokens",
    "max_completion_tokens", "top_k", "top_p", "tools", "tool_choice", "functions", "function_call",
    "response_format", "seed", "stop", "frequency_penalty", "presence_penalty", "n", "stream_options",
})
# Other settings of a request that do not hold what the user wrote to the model.
_REQUEST_SETTINGS = frozenset({
    "audio", "logit_bias", "logprobs", "metadata", "modalities", "parallel_tool_calls",
    "reasoning_effort", "service_tier", "store", "timeout", "top_logprobs", "user", "verbosity",
})
# Routing and transport: these carry credentials, never inference settings.
_TRANSPORT_OPTIONS = frozenset({"config", "extra_headers", "extra_query"})

_CREDENTIAL_NAME = re.compile(
    r"api_?key|access_?key|private_?key|virtual_?key|secret(?!ar[iy])|passw|passphrase|credential"
    r"|authori[sz]ation|bearer|cookie|signature(_?v?\d+)?$|token$|headers?$|^(auth|sig|jwt|pwd)$"
)
# Tokens a model reads and marks of a position in a list, such as eos_token, nextPageToken and sync_token.
_PLAIN_TOKEN = re.compile(
    r"(?:^|[^A-Za-z]|(?<=[a-z])(?=[A-Z]))"
    r"(?i:bos|cls|continuation|cursor|end|eos|input|mask|max|next|output|pad|page|prev|previous|sep|start|stop|sync|unk)"
    r"[\W_]?(?i:token)$"
)
_CREDENTIAL_URL = re.compile(r"://[^/\s?#]*@")
_LEFT_OUT = object()
_MAX_DEPTH = 16


def _is_credential_name(name: str) -> bool:
    found = _CREDENTIAL_NAME.search(name.lower().replace("-", "_"))
    return found is not None and not (found.group() == "token" and _PLAIN_TOKEN.search(name))


def _plain(value: Any, depth: int = 0) -> Any:
    """A copy with JSON data only: no client or SDK objects, no credentials by name."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _LEFT_OUT if _CREDENTIAL_URL.search(value) else value
    if depth < _MAX_DEPTH and isinstance(value, Mapping):
        members = (
            (name, _plain(member, depth + 1))
            for name, member in value.items()
            if isinstance(name, str) and not _is_credential_name(name)
        )
        return {name: member for name, member in members if member is not _LEFT_OUT}
    if depth < _MAX_DEPTH and isinstance(value, (list, tuple)):
        items = (_plain(item, depth + 1) for item in value)
        return [item for item in items if item is not _LEFT_OUT]
    return _LEFT_OUT


def recorded_parameters(arguments: Mapping[str, Any]) -> Dict[str, Any]:
    """The arguments the caller set, without transport options and credentials.

    Arguments the caller did not set are not in *arguments*, and the SDK's markers for them are
    objects, so they are left out too.
    """
    recorded = {}
    for name, value in arguments.items():
        if name in _INFERENCE_PARAMETERS:
            # One-shot iterables stay untouched for the SDK: tracing must not consume them.
            if not isinstance(value, Iterator):
                recorded[name] = value
        elif name not in _TRANSPORT_OPTIONS and not _is_credential_name(name):
            value = _plain(value)
            if value is not _LEFT_OUT:
                recorded[name] = value
    return recorded


def without_content(parameters: Mapping[str, Any]) -> Dict[str, Any]:
    """The members that cannot hold prompt text, for the settings that hide input text."""
    known = _INFERENCE_PARAMETERS | _REQUEST_SETTINGS
    return {name: value for name, value in parameters.items() if name in known}
