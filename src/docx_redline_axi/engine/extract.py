"""``extract`` and ``diff``: edit a manuscript as text, get the edit back as records.

``extract`` writes the accepted-view text of a .docx, one paragraph per line::

    ⟦docx-redline sha256=…⟧

    ⟦p0⟧ Title of the paper

    ⟦p1⟧ Liver MRI is widely used ⟦o1:[1,2]⟧.

    ⟦p2|tbl⟧ a paragraph in a table cell

Edit it freely as text, then ``diff`` it against the same .docx.  ``diff``
writes the findings JSONL that reproduces the edit as tracked changes:

* text changed in a line                       -> ``rewrite``
* a line split into two lines                  -> ``rewrite`` with a line break
* a new line with no marker                    -> a new paragraph (a split)
* a marker moved into the previous line        -> ``rewrite`` with ``join_next``
* a whole line removed                         -> ``delete``
* a line moved elsewhere                       -> ``move``

Blank lines are only separators.  Write ``⟦+⟧`` to insert an empty paragraph.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .docx_text import Paragraph, locator
from .objects import ObjectGroup, all_groups, build_groups, source_items
from .richtext import HEADER, NEW_MARK, PARA_MARK, RichTextError, header, paragraph_line, parse, reserved_in
from .structure import container_kind, direct_parent_ok, has_math
from .tokens import resolve_split


class ExtractError(Exception):
    pass


def extract_text(paragraphs: list[Paragraph], sha256: str) -> tuple[str, dict]:
    groups = build_groups(paragraphs)
    bad = [locator(p.index) for p in paragraphs if reserved_in(p.text)]
    if bad:
        raise ExtractError(
            "the document itself contains '⟦' or '⟧' (in " + ", ".join(bad[:10]) + "); it cannot be extracted"
        )
    lines = [header(sha256), ""]
    for para in paragraphs:
        lines.append(paragraph_line(para, groups.get(para.index, []), container_kind(para.element)))
        lines.append("")
    objects = all_groups(groups)
    locked = sum(1 for g in objects.values() if not g.delete_ok)
    stats = {"paragraph_count": len(paragraphs), "objects": len(objects), "locked_objects": locked}
    return "\n".join(lines), stats


# --- reading an edited extract ---------------------------------------------------


@dataclass
class Piece:
    paragraph: int | None  # None: lines before the first marker
    lines: list[str] = field(default_factory=list)
    join_next: bool = False
    line_no: int = 0

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def _strip_one_space(text: str) -> str:
    return text[1:] if text.startswith(" ") else text


def read_pieces(edited: str) -> tuple[str | None, list[Piece], list[str]]:
    """Split an edited extract into one piece per paragraph marker."""
    errors: list[str] = []
    lines = edited.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    sha = None
    first = next((i for i, line in enumerate(lines) if line.strip()), None)
    if first is not None and HEADER.match(lines[first].strip()):
        sha = HEADER.match(lines[first].strip()).group(1)
        lines[first] = ""
    else:
        errors.append("the header line ⟦docx-redline sha256=…⟧ is missing; it must stay the first line")

    current = Piece(None)
    pieces = [current]
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        marks = list(PARA_MARK.finditer(line))
        head_end = marks[0].start() if marks else len(line)
        head = line[:head_end]
        if not marks or head_end > 0:
            if head.startswith(NEW_MARK):
                head = _strip_one_space(head[len(NEW_MARK) :])
            current.lines.append(head)
            if marks:
                current.join_next = True
        for k, mark in enumerate(marks):
            if k > 0:
                current.join_next = True
            end = marks[k + 1].start() if k + 1 < len(marks) else len(line)
            current = Piece(int(mark.group(1)), [_strip_one_space(line[mark.end() : end])], line_no=number)
            pieces.append(current)
    return sha, pieces, errors


def _longest_increasing(values: list[int]) -> set[int]:
    """Positions of one longest strictly increasing subsequence of ``values``."""
    import bisect

    tails: list[int] = []
    tails_at: list[int] = []
    previous = [-1] * len(values)
    for position, value in enumerate(values):
        slot = bisect.bisect_left(tails, value)
        if slot == len(tails):
            tails.append(value)
            tails_at.append(position)
        else:
            tails[slot] = value
            tails_at[slot] = position
        previous[position] = tails_at[slot - 1] if slot else -1
    keep: set[int] = set()
    position = tails_at[-1] if tails_at else -1
    while position >= 0:
        keep.add(position)
        position = previous[position]
    return keep


def diff_records(
    paragraphs: list[Paragraph], sha256: str, edited: str, split: str = "word"
) -> tuple[list[dict], list[str], dict]:
    """Records reproducing ``edited`` against the document, errors, and counts."""
    groups = build_groups(paragraphs)
    by_id: dict[int, ObjectGroup] = all_groups(groups)
    sha, pieces, errors = read_pieces(edited)
    if sha is not None and sha != sha256:
        errors.append(
            "the extract was made from a different version of the .docx (sha256 differs); "
            "extract again and redo the edit"
        )

    leading, pieces = pieces[0], pieces[1:]
    if not pieces:
        errors.append("no ⟦pN⟧ marker is left; at least one paragraph must stay")
        return [], errors, {}
    if leading.lines:
        first = pieces[0]
        if leading.join_next:
            first.lines = leading.lines[:-1] + [leading.lines[-1] + first.lines[0]] + first.lines[1:]
        else:
            first.lines = leading.lines + first.lines

    seen: dict[int, int] = {}
    for piece in pieces:
        if piece.paragraph >= len(paragraphs):
            errors.append(f"line {piece.line_no}: ⟦p{piece.paragraph}⟧ is not a paragraph of the document")
        elif piece.paragraph in seen:
            errors.append(
                f"line {piece.line_no}: ⟦p{piece.paragraph}⟧ appears twice (also line {seen[piece.paragraph]}); "
                "a marker must not be copied -- write the copy as a new line without a marker"
            )
        else:
            seen[piece.paragraph] = piece.line_no
    if errors:
        return [], errors, {}

    order = [piece.paragraph for piece in pieces]
    in_place = {order[i] for i in _longest_increasing(order)}

    records: list[dict] = [{"op": "require_source", "sha256": sha256}]
    counts = {"rewrite": 0, "split": 0, "join": 0, "move": 0, "delete": 0, "unchanged": 0}
    previous: int | None = None
    for piece in pieces:
        para = paragraphs[piece.paragraph]
        src, _ = source_items(para, groups.get(para.index, []))
        try:
            parsed = parse(piece.text)
        except RichTextError as exc:
            errors.append(f"line {piece.line_no} ({locator(para.index)}): {exc}")
            previous = piece.paragraph
            continue
        target = []
        for item in parsed:
            if item[0] != "o":
                target.append(item)
                continue
            group = by_id.get(item[1])
            if group is None:
                errors.append(f"line {piece.line_no}: ⟦o{item[1]}⟧ is not an object of this document")
            elif item[2] is not None and item[2] != group.label:
                errors.append(
                    f"line {piece.line_no}: the token {group.token()} was edited to ⟦o{item[1]}:{item[2]}⟧; "
                    "restore it (objects such as citations cannot be edited here)"
                )
            target.append(("o", item[1]))
        splits = sum(1 for item in target if item[0] == "n")
        record_split = resolve_split(split, para.text, piece.text)

        if piece.paragraph not in in_place:
            if not direct_parent_ok(para.element) or has_math(para.element):
                errors.append(
                    f"line {piece.line_no}: {locator(para.index)} was moved, but a paragraph in a table "
                    "cell's place, a text box or with an equation cannot be moved; put it back"
                )
            if piece.join_next:
                errors.append(
                    f"line {piece.line_no}: {locator(para.index)} was moved and joined to the next paragraph; "
                    "move it, or join it, but not both in one pass"
                )
            records.append(
                {
                    "op": "move",
                    "paragraph": locator(para.index),
                    "after": "start" if previous is None else locator(previous),
                    "text": piece.text,
                    "split": record_split,
                }
            )
            counts["move"] += 1
            counts["split"] += splits
        elif target != src or piece.join_next:
            record = {"op": "rewrite", "paragraph": locator(para.index)}
            if target != src:
                record["text"] = piece.text
                record["split"] = record_split
            if piece.join_next:
                record["join_next"] = True
                counts["join"] += 1
            records.append(record)
            counts["rewrite"] += 1 if target != src else 0
            counts["split"] += splits
        else:
            counts["unchanged"] += 1
        previous = piece.paragraph

    for para in paragraphs:
        if para.index not in seen:
            records.append({"op": "delete", "paragraph": locator(para.index)})
            counts["delete"] += 1
    return records, errors, counts
