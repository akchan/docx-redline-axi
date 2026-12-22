"""Diff granularity: by word or by character.

Both the old_text/new_text records and the paragraph-level ``rewrite``/``move``
records diff two sequences of *items*:

* ``("c", char, alignment)``  one character and its vertical alignment
* ``("o", group_id)``         one protected inline object (field, tab, image ...)
* ``("n",)``                  a paragraph break (only on the target side)

``char`` compares item by item, so a one-character fix is a one-character
revision.  ``word`` first groups characters into words, runs of whitespace and
single punctuation marks, so rewriting ``show`` as ``demonstrate`` is one
deletion and one insertion instead of ``[demon]s[how->trate]``.  CJK characters
stay one unit each in ``word`` too, since those scripts put no spaces between
words.  The two differ in CJK text only on the Latin words and numbers in it.
"""

from __future__ import annotations

import difflib
import re

#: What a findings record can ask for.
SPLITS = ("word", "char")

#: ``--split``.  ``cjk`` is ``char`` for a record with CJK text and ``word`` for any other.
SPLIT_MODES = (*SPLITS, "cjk")

#: A word: letters/digits, with inner apostrophes (``don't``, ``Crohn’s``).
#: Whitespace runs and every other character are units of their own.
_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)*|\s+|.", re.DOTALL)

#: Characters that ``[^\W_]`` would glue into one "word" but that are written
#: without spaces: CJK ideographs, kana, hangul and full-width forms.
_CJK = re.compile(
    "[぀-ヿ㐀-䶿一-鿿豈-﫿＀-￯가-힯]"
)


def has_cjk(text: str) -> bool:
    return bool(_CJK.search(text))


def resolve_split(mode: str, *texts: str) -> str:
    """The granularity ``mode`` gives a record with these texts."""
    if mode != "cjk":
        return mode
    return "char" if any(has_cjk(text) for text in texts) else "word"


def _word_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for match in _WORD.finditer(text):
        start, end = match.span()
        chunk = match.group(0)
        if end - start > 1 and has_cjk(chunk):
            # Split a "word" at every CJK character, which is a unit by itself.
            cursor = start
            for offset, char in enumerate(chunk):
                if _CJK.match(char):
                    if cursor < start + offset:
                        spans.append((cursor, start + offset))
                    spans.append((start + offset, start + offset + 1))
                    cursor = start + offset + 1
            if cursor < end:
                spans.append((cursor, end))
        else:
            spans.append((start, end))
    return spans


def units(items: list[tuple], split: str) -> list[tuple[int, int]]:
    """Group ``items`` into diff units, as ``(first, last + 1)`` index ranges."""
    if split == "char":
        return [(i, i + 1) for i in range(len(items))]
    out: list[tuple[int, int]] = []
    i = 0
    while i < len(items):
        if items[i][0] != "c":
            out.append((i, i + 1))
            i += 1
            continue
        j = i
        while j < len(items) and items[j][0] == "c":
            j += 1
        text = "".join(item[1] for item in items[i:j])
        for start, end in _word_spans(text):
            # A change of vertical alignment inside a word ("mm" + sup "3")
            # is a unit boundary too.
            cursor = start
            for k in range(start + 1, end):
                if items[i + k][2] != items[i + k - 1][2]:
                    out.append((i + cursor, i + k))
                    cursor = k
            out.append((i + cursor, i + end))
        i = j
    return out


def _is_space_unit(items: list[tuple], span: tuple[int, int]) -> bool:
    return all(item[0] == "c" and item[1].isspace() for item in items[span[0] : span[1]])


def diff_regions(source: list[tuple], target: list[tuple], split: str) -> list[tuple[int, int, int, int]]:
    """Non-equal regions as ``(i1, i2, j1, j2)`` item index ranges.

    ``autojunk=False`` matters: with it on, difflib treats characters that are
    frequent in Japanese text as junk and the edits stop being minimal.

    In ``word``, two changes separated only by whitespace are merged, so
    replacing three words reads as one deletion and one insertion rather than
    three interleaved pairs.
    """
    src_units = units(source, split)
    tgt_units = units(target, split)
    src_keys = [tuple(source[a:b]) for a, b in src_units]
    tgt_keys = [tuple(target[a:b]) for a, b in tgt_units]
    matcher = difflib.SequenceMatcher(None, src_keys, tgt_keys, autojunk=False)
    regions: list[list[int]] = []
    opcodes = matcher.get_opcodes()
    for index, (op, i1, i2, j1, j2) in enumerate(opcodes):
        if op == "equal":
            continue
        if (
            split == "word"
            and regions
            and index >= 2
            and opcodes[index - 1][0] == "equal"
            and regions[-1][1] == opcodes[index - 1][1]
            and all(_is_space_unit(source, src_units[k]) for k in range(opcodes[index - 1][1], opcodes[index - 1][2]))
        ):
            regions[-1][1] = i2
            regions[-1][3] = j2
            continue
        regions.append([i1, i2, j1, j2])

    def item_range(unit_spans, u1, u2, total):
        if u1 < u2:
            return unit_spans[u1][0], unit_spans[u2 - 1][1]
        position = unit_spans[u1][0] if u1 < len(unit_spans) else total
        return position, position

    out = []
    for u1, u2, v1, v2 in regions:
        a, b = item_range(src_units, u1, u2, len(source))
        c, d = item_range(tgt_units, v1, v2, len(target))
        out.append((a, b, c, d))
    return out
