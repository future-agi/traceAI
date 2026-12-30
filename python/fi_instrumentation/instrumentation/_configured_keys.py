"""The provider keys this process is configured with, replaced in recorded text.

A key is normally recognised by its shape. A key without a recognisable shape can still appear
in text a provider sends back, such as a 401 message. ``register()`` therefore remembers the
values of the usual key variables, and secret redaction replaces them wherever they are recorded.
The values stay in the memory of this process: they are never logged or exported.
"""

import os
from typing import Tuple

# Shorter values are ignored: they are test values or could be ordinary words.
MIN_KEY_LENGTH = 16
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


def remember_configured_keys() -> None:
    """Read the key variables; keys from an earlier call stay remembered."""
    global _keys
    values = (os.environ.get(name, "").strip() for name in KEY_VARIABLES)
    found = {value for value in values if len(value) >= MIN_KEY_LENGTH}
    # Longest first, so a key that contains another one is replaced whole.
    _keys = tuple(sorted(found.union(_keys), key=len, reverse=True))


def replace_configured_keys(text: str) -> str:
    """Replace every remembered key in *text*."""
    for key in _keys:
        if key in text:
            text = text.replace(key, "<API_KEY>")
    return text
