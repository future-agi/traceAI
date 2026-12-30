"""The prompts inside the recorded request parameters, for the settings that hide input text."""

import json
from typing import Any

# The members of a request that hold the user's content, in the APIs of the supported providers.
_PROMPT_FIELDS = frozenset({
    "additional_instructions", "additional_messages", "chat_history", "content", "contents", "documents", "image", "images", "init_image",
    "input", "inputImage", "inputPrompt", "inputText", "inputs", "instructions", "mask", "mask_image", "mediaSource",
    "message", "messages", "negative_prompt", "preamble", "prediction", "prompt", "query", "system",
    "system_instruction", "systemInstruction", "text_prompts", "texts", "thread", "variables",
    # Bedrock image and embedding requests: one object per task type.
    "backgroundRemovalParams", "colorGuidedGenerationParams", "imageVariationParams", "inPaintingParams",
    "outPaintingParams", "segmentedEmbeddingParams", "singleEmbeddingParams", "textToImageParams",
})


def without_prompts(value: Any, redacted: str) -> Any:
    """The parameters without the members that hold prompts; *redacted* for text that is not a JSON object."""
    if not isinstance(value, str):
        return value
    try:
        parameters = json.loads(value)
    except (ValueError, RecursionError):
        return redacted
    if not isinstance(parameters, dict):
        return redacted
    if _PROMPT_FIELDS.isdisjoint(parameters):
        return value
    kept = {name: member for name, member in parameters.items() if name not in _PROMPT_FIELDS}
    return json.dumps(kept, ensure_ascii=False)
