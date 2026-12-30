"""Takes image parts out of message content that is recorded as one value.

Some instrumentation packages write a list of content parts as it is, as JSON or with ``str()``
into the content attribute of a message. The image cap already replaces embedded images there and
runs first. What is left are parts that name an image by its address or file.
"""

import ast
import json
import re
from typing import Any

_TYPES = ("image", "image_url", "input_image", "image_file", "imageUrl")
_MIME_KEYS = ("mime_type", "mimeType", "media_type", "mediaType")
# Where a part keeps its image. A part without any of them only talks about images.
_SOURCES = ("image_url", "imageUrl", "source", "url", "data", "bytes", "image", "image_file", "file_id", "file_uri", "fileUri", "uri")
_ADDRESS = re.compile(r"(?:https?|data|file|gs|s3):|\[image-redacted\]", re.IGNORECASE)
# Content that starts like parts but cannot be read, such as one with an object's repr or a cut end.
_LIKE_PARTS = re.compile(r"\s*(?:[\[(]\s*)?(?:\{\s*['\"]|<|[A-Za-z_][\w.]*\()")
_IMAGE_PART = re.compile(
    r"""\b(?:block_)?type['"]?\s*[:=]\s*['"](?:image|image_url|input_image|image_file)['"]"""
    r"""|\bimage_url['"]?\s*[:=]\s*[\w'"{\[]|\b(?:mime|media)_?type['"]?\s*[:=]\s*['"]image/""",
    re.IGNORECASE,
)
_IMAGE_SOURCE = re.compile(r"""(?:https?|file|gs|s3)://|\[image-redacted\]|\b(?:data|bytes|file_id)['"]?\s*[:=]""", re.IGNORECASE)
# The escapes that repr() writes. Another one makes Python warn when it reads the text.
_REPR_ESCAPES = frozenset("\\'\"nrtxuU")


def without_images(value: Any, marker: str) -> Any:
    """The content without its image parts, or the same object when it has none."""
    if isinstance(value, str):
        return _text_without_images(value, marker)
    if isinstance(value, (list, tuple)) and any(isinstance(item, str) for item in value):
        items = [_text_without_images(item, marker) if isinstance(item, str) else item for item in value]
        value = value if _same(items, value) else type(value)(items)
    return _clean(value, marker)


def _text_without_images(text: str, marker: str) -> str:
    if text.lstrip()[:1] not in ("[", "{", "(") or "image" not in text.lower():
        return text
    for read, write in ((json.loads, _to_json), (_read_repr, str)):
        try:
            content = read(text)
            cleaned = _clean(content, marker)
            if cleaned is content or cleaned is marker:
                return text if cleaned is content else marker
            return write(cleaned)
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
            continue
    if _LIKE_PARTS.match(text) and _IMAGE_PART.search(text) and _IMAGE_SOURCE.search(text):
        return marker
    return text


def _read_repr(text: str) -> Any:
    if any(escape[1] not in _REPR_ESCAPES for escape in re.findall(r"\\.", text, re.DOTALL)):
        raise ValueError("not written by repr()")
    return ast.literal_eval(text)


def _to_json(content: Any) -> str:
    # Half of a surrogate pair cannot be exported, so it goes back to its JSON escape.
    return json.dumps(content, ensure_ascii=False).encode("utf-8", "backslashreplace").decode("utf-8")


def _same(items: list, original: Any) -> bool:
    return len(items) == len(original) and all(a is b for a, b in zip(items, original))


def _clean(content: Any, marker: str) -> Any:
    if _is_image(content):
        return marker
    if isinstance(content, (list, tuple)):
        items = [_clean(part, marker) for part in content if not _is_image(part)]
        return content if _same(items, content) else type(content)(items)
    if isinstance(content, dict):
        fields = {
            key: marker if key == "image" and _holds_image(field) else _clean(field, marker)
            for key, field in content.items()
        }
        return content if _same(list(fields.values()), list(content.values())) else fields
    return content


def _is_image(part: Any) -> bool:
    if not isinstance(part, dict):
        return False
    kind = part.get("type")
    if isinstance(kind, str) and kind in _TYPES or part.get("modality") == "image" or any(
        str(part.get(key, "")).lower().startswith("image/") for key in _MIME_KEYS
    ):
        return any(part.get(source) for source in _SOURCES)
    return any(_holds_image(part.get(key)) for key in ("image_url", "imageUrl"))


def _holds_image(field: Any) -> bool:
    """Whether the value of an image field is an image and not, say, the name of a container image."""
    if isinstance(field, dict):
        return any(_holds_image(field.get(key)) for key in ("url", "uri", "data")) or bool(field.get("source") or field.get("bytes"))
    return isinstance(field, bytes) or isinstance(field, str) and _ADDRESS.match(field) is not None
