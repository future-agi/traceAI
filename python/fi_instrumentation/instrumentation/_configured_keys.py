"""The provider keys this process is configured with, replaced in recorded text.

A key is normally recognised by its shape. A key without a recognisable shape can still appear
in text a provider sends back, such as a 401 message. ``register()`` therefore remembers the
values of the usual key variables, and secret redaction replaces them wherever they are recorded.
The values stay in the memory of this process: they are never logged or exported.
"""

import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator, Optional, Pattern, Tuple

# A local model server takes any value, so these variables also hold words, zeros, URLs and file
# names. Replacing one of those would cut ordinary text all over a trace.
MIN_KEY_LENGTH = 16
MIN_DIFFERENT_CHARACTERS = 8
_ADDRESS_OR_PATH = re.compile(r"[\w.+-]+://|~?/[\w.-]+/|\.{1,2}/|[A-Za-z]:[\\/]")
# A key ends where no letter or digit touches it. An escape such as "\n" or "%20" in front is not part of a word.
_START = r"(?:(?<![A-Za-z0-9])|(?<=\\[bfnrt])|(?<=\\x[0-9A-Fa-f]{2})|(?<=\\u[0-9A-Fa-f]{4})|(?<=%[0-9A-Fa-f]{2}))"
_END = r"(?![A-Za-z0-9])"
KEY_VARIABLES = (
    "FI_API_KEY", "FI_SECRET_KEY",
    "AA_TOKEN", "AI_GATEWAY_API_KEY", "ALEPH_ALPHA_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
    "AWS_BEARER_TOKEN_BEDROCK", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
    "AZURE_API_KEY", "AZURE_OPENAI_AD_TOKEN", "AZURE_OPENAI_API_KEY",
    "CEREBRAS_API_KEY", "COHERE_API_KEY", "CO_API_KEY", "DASHSCOPE_API_KEY", "DEEPSEEK_API_KEY",
    "FIREWORKS_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "GROQ_API_KEY",
    "HF_TOKEN", "HUGGINGFACEHUB_API_TOKEN", "HUGGING_FACE_HUB_TOKEN",
    "LITELLM_API_KEY", "LITELLM_MASTER_KEY", "MINIMAX_API_KEY", "MISTRAL_API_KEY", "OLLAMA_API_KEY",
    "OPENAI_API_KEY", "OPENROUTER_API_KEY", "PERPLEXITY_API_KEY", "PORTKEY_API_KEY",
    "REPLICATE_API_TOKEN", "TOGETHER_API_KEY", "VLLM_API_KEY", "VOYAGE_API_KEY",
    "WATSONX_API_KEY", "WATSONX_APIKEY", "WRITER_API_KEY", "XAI_API_KEY",
)

_keys: Tuple[str, ...] = ()
_pattern: Optional[Pattern[str]] = None


_zero_code_start: ContextVar[bool] = ContextVar("fi_zero_code_start", default=False)


@contextmanager
def zero_code_start() -> Iterator[None]:
    """For the ``register()`` call of zero-code start, which replaces these values itself, with ``<redacted>``."""
    token = _zero_code_start.set(True)
    try:
        yield
    finally:
        _zero_code_start.reset(token)


def _looks_like_a_key(value: str) -> bool:
    return (
        len(value) >= MIN_KEY_LENGTH
        and len(set(value)) >= MIN_DIFFERENT_CHARACTERS
        and re.search(r"[A-Za-z]", value) is not None
        and re.search(r"[0-9]", value) is not None
        and re.search(r"\s", value) is None
        and _ADDRESS_OR_PATH.match(value) is None
    )


def remember_configured_keys() -> None:
    """Read the key variables; keys from an earlier call stay remembered."""
    global _keys, _pattern
    if _zero_code_start.get():
        return
    values = (os.environ.get(name, "").strip() for name in KEY_VARIABLES)
    # Longest first, so a key that contains another one is replaced whole.
    _keys = tuple(sorted({value for value in values if _looks_like_a_key(value)}.union(_keys), key=len, reverse=True))
    _pattern = re.compile(f"{_START}(?:{'|'.join(map(re.escape, _keys))}){_END}") if _keys else None


def replace_configured_keys(text: str) -> str:
    """Replace every remembered key in *text*."""
    if _pattern is None or not any(key in text for key in _keys):
        return text
    return _pattern.sub("<API_KEY>", text)
