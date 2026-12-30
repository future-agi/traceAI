"""The prompts inside the recorded request parameters, for the settings that hide input text."""

import json
from typing import Any

# The members of a request that hold the user's content, in the APIs of the supported providers.
_PROMPT_FIELDS = frozenset({
    "additional_instructions", "additional_messages", "chat_history", "content", "contents", "documents", "input",
    "inputPrompt", "inputText", "inputs", "instructions", "message", "messages", "preamble", "prediction", "prompt",
    "query", "suffix", "system", "system_instruction", "systemInstruction", "text_prompts", "texts", "variables",
    # Objects and lists of a request that carry messages, instructions or the text to judge.
    "agent", "data_source", "events", "grader", "item", "items", "live_connect_constraints", "model_sample",
    "questions", "requests", "session", "testing_criteria", "thread", "tool_outputs", "workflow",
    # Transcription: words and voices to expect.
    "keywords", "known_speaker_names", "known_speaker_references",
    # Image and video requests.
    "image", "images", "init_image", "inputImage", "input_reference", "last_frame", "lastFrame", "markup", "mask",
    "mask_image", "mediaSource", "negative_prompt", "negativePrompt", "reference_images", "referenceImages",
    "search_prompt", "svg",
    # Bedrock image and embedding requests: one object per task type.
    "backgroundRemovalParams", "colorGuidedGenerationParams", "imageVariationParams", "inPaintingParams",
    "outPaintingParams", "segmentedEmbeddingParams", "singleEmbeddingParams", "textToImageParams", "virtualTryOnParams",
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
