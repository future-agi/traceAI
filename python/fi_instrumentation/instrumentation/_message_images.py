"""Takes the images out of message content that is recorded as one value.

Some instrumentation packages write a list of content parts as it is, as JSON or with ``str()``
into the content attribute of a message. The TypeScript SDK does the same in ``messageRedaction.ts``.
"""

import ast
import json
import re
from typing import Any

_IMAGE_TYPES = frozenset({"image", "image_url", "input_image"})
_MIME_KEYS = ("mime_type", "mimeType", "media_type", "mediaType")
_DATA_URL = re.compile(r"data:image/[^\s\"'<>)\\]*", re.IGNORECASE)
# Content parts in a string that cannot be read, such as one with an object's repr or a cut end.
_SERIALIZED_IMAGE = re.compile(
    r"""['"](?:image_url|input_image)['"]|['"]type['"]\s*:\s*['"]image['"]|['"]image/[a-z+.-]+['"]""",
    re.IGNORECASE,
)


def without_images(value: Any, marker: str) -> Any:
    """The content without its image parts; the marker when it holds images in a form that cannot be read."""
    if isinstance(value, (dict, list, tuple)):
        return _redacted(value, marker)
    if not isinstance(value, str) or "image" not in value.lower():
        return value
    if value.lstrip()[:1] in ("[", "{", "("):
        for read, write in ((json.loads, _to_json), (ast.literal_eval, str)):
            try:
                return write(_redacted(read(value), marker))
            except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
                continue
    if _SERIALIZED_IMAGE.search(value):
        return marker
    return _DATA_URL.sub(marker, value)


def _to_json(content: Any) -> str:
    return json.dumps(content, ensure_ascii=False)


def _redacted(content: Any, marker: str) -> Any:
    if isinstance(content, str):
        return _DATA_URL.sub(marker, content)
    if isinstance(content, (list, tuple)):
        return [_redacted(part, marker) for part in content if not _is_image(part)]
    if isinstance(content, dict):
        if _is_image(content):
            return marker
        return {
            key: marker if key in _IMAGE_TYPES or _is_image(field) else _redacted(field, marker)
            for key, field in content.items()
        }
    return content


def _is_image(part: Any) -> bool:
    if not isinstance(part, dict):
        return False
    if str(part.get("type")) in _IMAGE_TYPES or part.get("modality") == "image" or "image_url" in part:
        return True
    return any(str(part.get(key, "")).lower().startswith("image/") for key in _MIME_KEYS)
