"""The text form of a paragraph used by ``extract``, ``diff`` and paragraph-level records.

A paragraph is written as plain text with three kinds of markup:

* ``⟦o12:[1,2]⟧``    a protected inline object (see ``objects.py``).  Keep it
                      verbatim, delete it whole, or move it whole.  The label
                      after the colon is checked, so a citation cannot be edited
                      by accident.
* ``<sup>`` ``<sub>`` superscript and subscript.  Untagged text is baseline.
* a line break        (records only) a paragraph break: the paragraph is split.

An extract file adds a header line and one ``⟦p12⟧`` marker per paragraph.
"""

from __future__ import annotations

import itertools
import re

from .docx_text import BASELINE, SUBSCRIPT, SUPERSCRIPT, Paragraph, locator
from .objects import ObjectGroup

OBJECT_TOKEN = re.compile(r"⟦o(\d+)(?::([^⟦⟧\n]*))?⟧")
PARA_MARK = re.compile(r"⟦p(\d+)(?:\|[a-z]+)?⟧")
NEW_MARK = "⟦+⟧"
HEADER = re.compile(r"\A⟦docx-redline sha256=([0-9a-f]{64})⟧\Z")
_TAG = re.compile(r"</?(sup|sub|plain)>")
_KIND = {"sup": SUPERSCRIPT, "sub": SUBSCRIPT, "plain": BASELINE}
TAG_OF = {SUPERSCRIPT: "sup", SUBSCRIPT: "sub"}

#: Characters the markup itself uses; a document holding them cannot be extracted.
RESERVED = ("⟦", "⟧")


class RichTextError(ValueError):
    pass


def header(sha256: str) -> str:
    return f"⟦docx-redline sha256={sha256}⟧"


def render(para: Paragraph, groups: list[ObjectGroup]) -> str:
    """The paragraph's text with object tokens and ``<sup>``/``<sub>`` tags."""
    by_start = {g.start: g for g in groups}
    parts: list[str] = []
    chars: list[tuple[str, str]] = []

    def flush() -> None:
        for fmt, group in itertools.groupby(chars, key=lambda pair: pair[1]):
            chunk = "".join(char for char, _ in group)
            tag = TAG_OF.get(fmt)
            parts.append(f"<{tag}>{chunk}</{tag}>" if tag else chunk)
        chars.clear()

    pos = 0
    while pos < len(para.text):
        group = by_start.get(pos)
        if group is not None:
            flush()
            parts.append(group.token())
            pos = group.end
            continue
        chars.append((para.text[pos], para.formats[pos]))
        pos += 1
    flush()
    return "".join(parts)


def reserved_in(text: str) -> bool:
    return any(mark in text for mark in RESERVED)


def parse(text: str) -> list[tuple]:
    """Parse rich text into diff items.

    Returns ``("c", char, alignment)``, ``("o", id, label_or_None)`` and
    ``("n",)`` items.  Raises :class:`RichTextError` for a broken tag or token.
    """
    items: list[tuple] = []
    fmt = BASELINE
    open_tag: str | None = None
    pos = 0
    pattern = re.compile(f"{OBJECT_TOKEN.pattern}|{_TAG.pattern}|\n")
    for match in pattern.finditer(text):
        chunk = text[pos : match.start()]
        _plain(chunk, fmt, items)
        pos = match.end()
        token = match.group(0)
        if token == "\n":
            if open_tag is not None:
                raise RichTextError(f"<{open_tag}> is still open at a paragraph break")
            items.append(("n",))
        elif token.startswith("⟦"):
            items.append(("o", int(match.group(1)), match.group(2)))
        elif token.startswith("</"):
            name = match.group(3)
            if open_tag != name:
                raise RichTextError(f"unmatched closing tag </{name}>")
            open_tag, fmt = None, BASELINE
        else:
            name = match.group(3)
            if open_tag is not None:
                raise RichTextError(f"<{name}> opened inside <{open_tag}> (nesting is not supported)")
            open_tag, fmt = name, _KIND[name]
    _plain(text[pos:], fmt, items)
    if open_tag is not None:
        raise RichTextError(f"unclosed tag <{open_tag}>")
    return items


def _plain(chunk: str, fmt: str, items: list[tuple]) -> None:
    for char in chunk:
        if char in RESERVED:
            raise RichTextError(
                "a stray '⟦' or '⟧': an object token was edited; restore it as ⟦o<id>:<label>⟧ or delete it whole"
            )
        if char == "\r" or char == "\t" or ord(char) < 0x20:
            raise RichTextError(f"control character U+{ord(char):04X} is not allowed")
        items.append(("c", char, fmt))


def paragraph_line(para: Paragraph, groups: list[ObjectGroup], kind: str) -> str:
    suffix = "" if kind == "body" else f"|{kind}"
    return f"⟦{locator(para.index)}{suffix}⟧ {render(para, groups)}"
