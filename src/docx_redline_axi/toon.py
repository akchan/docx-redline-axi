"""A small TOON encoder (https://toonformat.dev), comma-delimited, two-space indent.

Covers the shapes this CLI prints: objects, primitive arrays, uniform arrays of
flat objects (tabular form) and, for anything else, list form.  The tests
decode its output with the independent ``toon-format`` package.
"""

from __future__ import annotations

import re

_KEY = re.compile(r"\A[A-Za-z_][A-Za-z0-9_.]*\Z")
_NUMERIC = re.compile(r"\A[+-]?[0-9]+(?:\.[0-9]+)?(?:e[+-]?[0-9]+)?\Z", re.IGNORECASE)
_SPECIAL = re.compile(r'[:"\\\[\]{},\x00-\x1f]')
_NAMED = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def _quoted(text: str) -> str:
    return '"' + "".join(_NAMED.get(c) or (f"\\u{ord(c):04x}" if c < " " else c) for c in text) + '"'


def _string(text: str) -> str:
    # A lone surrogate (JSON input can carry one) cannot be written as UTF-8.
    text = text.encode("utf-8", "replace").decode("utf-8")
    if (
        not text
        or text != text.strip()
        or text in ("true", "false", "null")
        or text[0] in "-#\ufeff"
        or _NUMERIC.match(text)
        or _SPECIAL.search(text)
    ):
        return _quoted(text)
    return text


def _key(text: str) -> str:
    return text if _KEY.match(text) else _quoted(text)


def _is_primitive(value) -> bool:
    return value is None or isinstance(value, (bool, int, str))


def _primitive(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return _string(value)
    raise TypeError(f"cannot encode {type(value).__name__}")


def _is_table(rows: list) -> bool:
    return all(
        isinstance(row, dict) and row and row.keys() == rows[0].keys() and all(map(_is_primitive, row.values()))
        for row in rows
    )


def _field(key: str, value, depth: int) -> list[str]:
    """``key: value`` at ``depth``; ``key`` is already encoded."""
    pad = "  " * depth
    if _is_primitive(value):
        return [f"{pad}{key}: {_primitive(value)}"]
    if isinstance(value, dict):
        return [f"{pad}{key}:", *_object(value, depth + 1)]
    if not value:
        return [f"{pad}{key}: []"]
    if all(map(_is_primitive, value)):
        return [f"{pad}{key}[{len(value)}]: " + ",".join(map(_primitive, value))]
    if _is_table(value):
        names = list(value[0])
        head = f"{pad}{key}[{len(value)}]{{{','.join(map(_key, names))}}}:"
        return [head, *(f"{pad}  " + ",".join(_primitive(row[name]) for name in names) for row in value)]
    lines = [f"{pad}{key}[{len(value)}]:"]
    for item in value:
        if _is_primitive(item):
            lines.append(f"{pad}  - {_primitive(item)}")
        elif isinstance(item, dict):
            # Encoded one level deeper, then the hyphen replaces the first indent.
            body = _object(item, depth + 2)
            lines.append(f"{pad}  - {body[0].lstrip(' ')}" if body else f"{pad}  -")
            lines.extend(body[1:])
        else:
            raise TypeError("nested arrays are not supported")
    return lines


def _object(value: dict, depth: int) -> list[str]:
    return [line for key, item in value.items() for line in _field(_key(key), item, depth)]


def encode(document: dict) -> str:
    return "\n".join(_object(document, 0))
