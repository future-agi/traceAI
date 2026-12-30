"""The prompts inside the recorded request parameters, for the settings that hide input text."""

import json
from typing import Any

# The members of a request that hold the user's content, in the APIs of the supported providers.
_PROMPT_FIELDS = frozenset({
    "chat_history", "contents", "documents", "init_image", "input", "inputImage", "inputPrompt", "inputText",
    "inputs", "mask", "mask_image", "mediaSource", "message", "messages", "negative_prompt", "preamble", "prompt",
    "query", "system", "system_instruction", "systemInstruction", "text_prompts", "texts", "image", "images",
    # Bedrock image and embedding requests: one object per task type.
    "backgroundRemovalParams", "colorGuidedGenerationParams", "imageVariationParams", "inPaintingParams",
    "outPaintingParams", "segmentedEmbeddingParams", "singleEmbeddingParams", "textToImageParams",
})


def without_prompts(value: Any, redacted: str) -> Any:
    """The parameters without the members that hold prompts; *redacted* for text that is not JSON."""
    if not isinstance(value, str):
        return value
    try:
        parameters = json.loads(value)
    except ValueError:
        return redacted
    if not isinstance(parameters, dict) or _PROMPT_FIELDS.isdisjoint(parameters):
        return value
    kept = {name: member for name, member in parameters.items() if name not in _PROMPT_FIELDS}
    return json.dumps(kept, ensure_ascii=False)
