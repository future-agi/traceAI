"""Content-boundary privacy for the Node-free Hermes observer."""
from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Mapping
from typing import Any

_REDACTED = "[REDACTED]"
_MAX_CONTENT = 1024 * 1024
_CREDENTIAL = re.compile(r"\b(?:sk-|ghp_|github_pat_)[a-zA-Z0-9_-]{8,}")
_SENSITIVE = re.compile(r"secret|token|password|passwd|apikey|privatekey|accesskey|credential|authorization|cookie|signingkey|passphrase|^pwd$", re.I)
_SAFE_KEYS = {"inputtokens", "outputtokens", "totaltokens", "tokencount", "tokenizer", "publickey", "nonsecretkey"}

# The rules for free text follow `redact` of the TypeScript package @traceai/agent-core. Every scan is
# one forward pass, because it runs inside the host's hooks on tool output of up to `_MAX_CONTENT`.
# A private key from its BEGIN line to its END line or, without one, to the end of the text.
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]{0,32}PRIVATE KEY(?: BLOCK)?-----[\s\S]*?"
    r"(?:-----END [A-Z0-9 ]{0,32}PRIVATE KEY(?: BLOCK)?-----|\Z)")
_ESCAPED_CHAR = re.compile(r"\\u([a-f0-9]{4})", re.I)
_ASSIGNMENT = re.compile(
    r"""(^|[^a-z0-9_.\\-])((?:\\*["'])?((?:[a-z_]|\\u[a-f0-9]{4})(?:[a-z0-9_.-]|\\u[a-f0-9]{4})*)"""
    r"""(?:\\*["'])?\s*[:=]\s*)(\\*["'])?""", re.I)
_MARKER = re.compile(r"\[REDACTED(?:_[A-Z]+)*\](?=\Z|[\s,;])")
_AUTH_VALUE = re.compile(r"""(?:Basic|Bearer|Digest|Token)\s+[^\s,;"']+""", re.I)
# The indicator comment of a YAML block is capped, so that it is not read again for every key in it.
_BLOCK = re.compile(r"[|>][0-9+-]{0,3}[ \t]*(?:#[^\r\n\\]{0,200})?(\r?\n|(?:\\+r)?\\+n)")
_LONG_COMMENT = re.compile(r"[|>][0-9+-]{0,3}[ \t]*#[^\r\n\\]{201}")
_FIRST_LINE = re.compile(r"[^\r\n]*(\r?\n)")
_PLAIN_VALUE = re.compile(r"""[^\s,;"'}\]]*""")
_ESCAPED_SEPARATOR = re.compile(r"\\u003[ad]|%3[ad]", re.I)
_JSON_OPEN = re.compile(r"[{\[]")
_JSON_FRAME = re.compile(r'[{}\[\]"]')
_JSON_STRING_REST = re.compile(r'(?:[^"\\]|\\.)*+"', re.S)
_USERINFO = re.compile(r"""://[^\s/"'<>]*@""")
_SCHEME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789+.-")
_SCHEME_START = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]")
_AUTH_HEADER = re.compile(r"""(?<![A-Za-z0-9_])(?:bearer|basic)\s+[^\s,;"']+""", re.I)
_LOCAL_PART_CHARS = _SCHEME_CHARS | frozenset("_%")
_LOCAL_PART_START = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z0-9_]|(?<=[A-Za-z0-9_])[%+.-]")
_MAIL_DOMAIN = re.compile(r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z0-9_])")
_LINK = re.compile(r"""https?://[^\s"'<>]+""")
_CREDENTIAL_FLAG = re.compile(
    r"""(^|[\s"',]|\\[nrt"'])(-{1,3})([a-z][a-z0-9_.-]{0,63})(?:([=:])|([ \t]+)(?![ \t-]))([^\s"',;\\]+)""", re.I)
_WORD = re.compile(r"""[^\s"'`,;<>()\[\]{}=:&?@/\\|]+""")
_MARKER_WORD = re.compile(r"REDACTED(?:_[A-Z]+)*")

# Name/value pairs carry the credential name as a value: container environments, tags, stack parameters.
_PAIR_NAMES = {"name", "Name", "key", "Key", "ParameterKey", "OutputKey"}
_PAIR_VALUES = {"value", "Value", "ParameterValue", "ResolvedValue", "OutputValue"}
_TOKEN_COUNTS = re.compile(
    r"(?<![a-z0-9])(?:(?:input|output|prompt|completion|total|cached|reasoning|max|num)[^a-z0-9]*tokens"
    r"|cache[^a-z0-9]*(?:read|write|creation)[^a-z0-9]*tokens|token[^a-z0-9]*(?:count|usage)|tokenizer)(?![a-z0-9])")


def _sensitive(name: Any) -> bool:
    name = _ESCAPED_CHAR.sub(lambda match: chr(int(match[1], 16)), str(name))
    normalized = re.sub(r"[^a-z0-9]", "", name.lower())
    return normalized not in _SAFE_KEYS and _SENSITIVE.search(normalized) is not None


def _credential_name(name: Any) -> bool:
    """`max_tokens` names a count, while `TOKENIZER_API_KEY` and `secret_max_tokens` name a credential."""
    if not isinstance(name, str) or not _sensitive(name):
        return False
    words = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name))
    return _sensitive(_TOKEN_COUNTS.sub(" ", words.lower()))


def _block_end(text: str, key_at: int, value_at: int, first: re.Match) -> int:
    """End of a YAML value that goes on in the more-indented lines after `first`."""
    escaped = first[1].startswith("\\")
    separator = "\\n" if escaped else "\n"

    def indent(line: str) -> int:
        return len(line) - len(line.lstrip(" \t"))

    previous = text.rfind(separator, 0, key_at + len(separator))
    key_indent = indent(text[0 if previous < 0 else previous + len(separator):key_at + 1])
    end, position = first.end() - len(first[1]), first.end()
    while position <= len(text):
        following = text.find(separator, position)
        line = text[position:len(text) if following < 0 else following].removesuffix("\\r" if escaped else "\r")
        if line.strip():
            if indent(line) <= key_indent:
                break
            end = position + len(line)  # leaves the line separator outside the value
        if following < 0:
            break
        position = following + len(separator)
    return end


def _quoted_end(text: str, position: int, delimiter: str) -> int:
    """End of a quoted value. A quote inside it stands at another escape depth."""
    depth = len(delimiter) - 1
    for match in re.compile(r"(?<!\\)(\\*+)" + delimiter[-1]).finditer(text, position):
        if len(match[1]) % (2 * (depth + 1)) == depth:
            return match.end()
    return len(text)


def _redact_assignments(text: str) -> str:
    """Values of credential names: `name: value`, `name=value`, `"name": "value"`, YAML blocks."""
    last_separator: list[int] = []

    def separator_after(position: int) -> bool:
        if not last_separator:
            escaped = [match.start() for match in _ESCAPED_SEPARATOR.finditer(text)]
            last_separator.append(max([text.rfind(":"), text.rfind("="), *escaped]))
        return last_separator[0] >= position

    result, offset, position = [], 0, 0
    while match := _ASSIGNMENT.search(text, position):
        lead, name, field, delimiter = match.groups()
        if not _credential_name(field):
            # Give back the space after the separator: the next name can start there.
            position = match.start(2) + len(name.rstrip())
            continue
        value_at = match.end()
        if delimiter:
            end = _quoted_end(text, value_at, delimiter)
        else:
            # A marker of an earlier rule is a complete value, unless a name could follow it unseen.
            marker = _MARKER.match(text, value_at)
            if marker and separator_after(marker.end()):
                marker = None
            auth = _AUTH_VALUE.match(text, value_at)
            if block := _BLOCK.match(text, value_at):
                end = _block_end(text, match.start(), value_at, block)
            elif _LONG_COMMENT.match(text, value_at):
                end = len(text)
            elif not marker and text.startswith(("{", "["), value_at):
                end = len(text)  # an incomplete structure: nothing tells where it ends
            elif name.rstrip().endswith(":"):
                first = _FIRST_LINE.match(text, value_at)
                end = _block_end(text, match.start(), value_at, first) if first else len(text)
            elif auth or marker:
                end = (auth or marker).end()
            else:
                end = _PLAIN_VALUE.match(text, value_at).end()
        result += [text[offset:match.start()], lead,
                   name + delimiter + _REDACTED + delimiter if delimiter else _REDACTED]
        offset = position = end
    return "".join(result) + text[offset:]


def _redact_embedded_json(text: str, secrets: tuple, depth: int) -> str:
    """Apply the rules for keys to complete JSON inside a text. Harmless JSON stays as it is written."""
    result, offset, position, start = [], 0, 0, -1
    stack: list[str] = []
    while match := (_JSON_OPEN if start < 0 else _JSON_FRAME).search(text, position):
        char, position = match[0], match.end()
        if start < 0:
            start = match.start()
            stack.clear()
        if char == '"':
            rest = _JSON_STRING_REST.match(text, position)
            if not rest:
                break
            position = rest.end()
        elif char in "{[":
            stack.append(char)
            if len(stack) > 32:
                return "[REDACTED_DEPTH_LIMIT]"
        elif stack.pop() != ("{" if char == "}" else "["):
            start = -1
        elif not stack:
            try:
                parsed = json.loads(text[start:position])
                clean = redact(parsed, secrets, depth + 1)
                if clean != parsed:
                    result += [text[offset:start], json.dumps(clean, ensure_ascii=False, separators=(",", ":"))]
                    offset = position
            except (ValueError, RecursionError):
                pass  # code and other fragments still get the rules for text
            start = -1
    return "".join(result) + text[offset:]


def _redact_userinfo(text: str) -> str:
    """User name and password of an address, for every scheme."""
    result, offset = [], 0
    for match in _USERINFO.finditer(text):
        start = match.start()
        while start and text[start - 1] in _SCHEME_CHARS:
            start -= 1
        if _SCHEME_START.search(text, start, match.start()):
            result += [text[offset:match.start()], "://", _REDACTED, "@"]
            offset = match.end()
    return "".join(result) + text[offset:]


def _redact_emails(text: str) -> str:
    result, offset, at = [], 0, text.find("@")
    while at >= 0:
        start = at
        while start > offset and text[start - 1] in _LOCAL_PART_CHARS:
            start -= 1
        local, domain = _LOCAL_PART_START.search(text, start, at), _MAIL_DOMAIN.match(text, at + 1)
        if local and domain:
            result += [text[offset:local.start()], "[REDACTED_EMAIL]"]
            offset = domain.end()
            at = text.find("@", offset)
        else:
            at = text.find("@", at + 1)
    return "".join(result) + text[offset:]


def _redact_link(match: re.Match) -> str:
    # A query or fragment can hold a code. Other links, and local paths, are part of an ordinary answer.
    return "[REDACTED_LOCATION]" if "?" in match[0] or "#" in match[0] else match[0]


def _redact_flag(match: re.Match) -> str:
    lead, dashes, name, separator, blanks, value = match.groups()
    if not _credential_name(name) or re.search(r"[=:\[\]<>{}()`]", value) or value in ("^", "$"):
        return match[0]
    # A value that goes on after a comma, semicolon or quote is only a part: it stays with the other rules.
    after, following = match.string[match.end():match.end() + 1], match.string[match.end() + 1:match.end() + 2]
    if after and after in ",;" and following and not following.isspace():
        return match[0]
    if after and after in "\"'" and re.match(r"[A-Za-z0-9_$]", following):
        return match[0]
    return lead + dashes + name + (separator or blanks) + _REDACTED


def _only_words_of(text: str, reference: str) -> str:
    """`text` with every word replaced that `reference` does not show, or shows less often."""
    lines, references = text.split("\n"), reference.split("\n")
    if len(lines) > 1 and len(lines) == len(references):
        return "\n".join(map(_only_words_of, lines, references))
    shown, hidden = Counter(_WORD.findall(reference)), set()
    for word in _WORD.findall(text):
        shown[word] -= 1
        if shown[word] < 0 and not _MARKER_WORD.fullmatch(word):
            hidden.add(word)
    return _WORD.sub(lambda match: _REDACTED if match[0] in hidden else match[0], text) if hidden else text


def _replace_exact(text: str, secrets: tuple) -> str:
    for secret in secrets:
        if secret and secret in text:
            text = _REDACTED.join(part.replace(secret, _REDACTED) for part in text.split(_REDACTED))
    return text


def _apply_rules(text: str, secrets: tuple, depth: int) -> str:
    text = _redact_assignments(_redact_embedded_json(text, secrets, depth))
    text = _CREDENTIAL.sub(_REDACTED, _AUTH_HEADER.sub(_REDACTED, _redact_userinfo(text)))
    return _LINK.sub(_redact_link, _redact_emails(text))


def _redact_text(text: str, secrets: tuple, depth: int) -> str:
    """The rules on the text without the known credentials, so that no rule cuts one in two. A credential
    can also be a word that a rule looks for, so nothing is shown that the rules hide in the whole text."""
    # First: behind a name, the rule for names would take the BEGIN line. A bracket would read as a structure there.
    text = _PRIVATE_KEY.sub("<redacted>", text)
    without = _replace_exact(text, secrets)
    if without == text:
        return _apply_rules(text, secrets, depth)
    whole = _CREDENTIAL_FLAG.sub(_redact_flag, _apply_rules(text, (), depth))
    return _only_words_of(_apply_rules(without, secrets, depth), _replace_exact(whole, secrets))


def redact(value: Any, secrets: tuple = (), depth: int = 0) -> Any:
    """Redact before display truncation, including JSON-encoded tool arguments.

    Known exporter credentials are replaced in both raw and decoded text; a
    recognizable credential must not require an assignment/key to be private.
    """
    if depth > 16:
        return "[REDACTED_DEPTH_LIMIT]"
    if isinstance(value, Mapping):
        result = {}
        pair = any(key in _PAIR_NAMES and _credential_name(item) for key, item in value.items())
        for key, item in value.items():
            hidden = _sensitive(key) or (pair and key in _PAIR_VALUES)
            result[key] = _REDACTED if hidden else redact(item, secrets, depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [redact(item, secrets, depth + 1) for item in value]
    if not isinstance(value, str):
        return value
    if len(value) > _MAX_CONTENT:
        return "[REDACTED_SIZE_LIMIT]"
    if value.lstrip().startswith(("{", "[", '"')):
        try:
            value = json.dumps(redact(json.loads(value), secrets, depth + 1), ensure_ascii=False)
        except (ValueError, RecursionError):
            value = _redact_text(value, secrets, depth)
    else:
        value = _redact_text(value, secrets, depth)
    # Command options are read once, in the finished text, so that the other rules see it unchanged.
    return _CREDENTIAL_FLAG.sub(_redact_flag, value) if depth == 0 else value


def private_history(value: Any, *, hide_outputs: bool, hide_errors: bool, depth: int = 0) -> Any:
    """Apply output/error policy to history before it becomes generation input.

    Hermes can expose chat messages, Responses items or nested tool-result
    blocks. Never mutate the host's request. Error-bearing JSON tool results
    are inspected too, not just their outer message envelope.
    """
    if depth > 16:
        return None
    if isinstance(value, list):
        return [clean for item in value if (clean := private_history(
            item, hide_outputs=hide_outputs, hide_errors=hide_errors, depth=depth + 1)) is not None]
    if not isinstance(value, Mapping):
        return value
    if hide_outputs and (value.get("role") in {"assistant", "tool", "function"}
                         or value.get("type") in {"function_call", "function_call_output", "tool_result", "tool_use"}):
        return None
    if hide_errors and (value.get("isError") or value.get("is_error") or value.get("error")
                        or value.get("status") in {"error", "failed", "blocked", "timeout", "cancelled"}):
        return None
    result = dict(value)
    for key in ("content", "output"):
        content = result.get(key)
        if hide_errors and isinstance(content, str) and content.lstrip().startswith(("{", "[")):
            try:
                decoded = json.loads(content)
                clean = private_history(decoded, hide_outputs=hide_outputs, hide_errors=hide_errors, depth=depth + 1)
                if clean is None:
                    return None
                if clean != decoded:
                    result[key] = json.dumps(clean, ensure_ascii=False)
            except (ValueError, RecursionError):
                pass
        elif isinstance(content, (list, Mapping)):
            result[key] = private_history(content, hide_outputs=hide_outputs, hide_errors=hide_errors, depth=depth + 1)
    return result
