"""Planning and executing the paragraph-level records: rewrite, delete, move.

``rewrite``  replaces a paragraph's text with rich text (``richtext.py``).  A
             line break in it splits the paragraph; ``join_next`` deletes the
             paragraph mark so it joins the following paragraph.
``delete``   deletes a paragraph: its content and its mark.
``move``     deletes a paragraph in place and inserts an accepted copy after
             another paragraph (``after``), optionally rewritten by ``text``.

Every position refers to the source document: paragraph indexes are those of
``read``/``locate``, and ``after`` names where a paragraph ends up in the output
(after the last part of a split, after the copy of a moved paragraph).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .docx_text import Paragraph, build_paragraph, locator
from .objects import ObjectGroup, source_items
from .richtext import RichTextError, parse
from .structure import (
    accept_author,
    accepted_copy,
    direct_parent_ok,
    has_math,
    has_sect_pr,
    mark_deleted,
    next_is_paragraph,
    set_mark,
    split_blocker,
    wrap_runs,
)
from .tokens import diff_regions

REASON_INVALID = "invalid_record"
REASON_NOT_FOUND = "not_found"
REASON_NO_CHANGE = "no_change"
REASON_LOCKED = "locked_object"
REASON_STRUCTURE = "unsupported_structure"
REASON_UNSPLITTABLE = "unsplittable_container"
REASON_CONFLICT = "conflict"

#: Author of the scratch revisions made on a moved copy before it is wrapped.
_SCRATCH_AUTHOR = "docx-redline scratch"

_EMPTY_REMAINS = "{}: it is the last paragraph in its place, so its content is deleted and an empty paragraph remains"


@dataclass
class Doc:
    """What the planner needs to know about the source document."""

    paragraphs: list[Paragraph]
    groups: dict[int, list[ObjectGroup]]
    group_by_id: dict[int, ObjectGroup]
    mirrors: dict[int, list]

    def text_of(self, group_id: int) -> str:
        group = self.group_by_id[group_id]
        return self.paragraphs[group.paragraph].text[group.start : group.end]


@dataclass
class RichHunk:
    """One edit of a paragraph-level record, in source offsets."""

    paragraph: int
    start: int
    end: int
    delete_text: str
    insert_text: str
    insert_items: list = field(default_factory=list)
    insert_spans: list = field(default_factory=list)
    format_from: int | None = None

    def to_json(self) -> dict:
        return {
            "paragraph": self.paragraph,
            "locator": locator(self.paragraph, self.start, self.end),
            "start": self.start,
            "end": self.end,
            "delete": self.delete_text,
            "insert": self.insert_text,
        }


# --- helpers -------------------------------------------------------------------


def _segments(items: list[tuple]) -> list[tuple]:
    out: list[tuple] = []
    chars: list[tuple[str, str]] = []

    def flush() -> None:
        if not chars:
            return
        text = "".join(c for c, _ in chars)
        spans: list[tuple[int, int, str]] = []
        for index, (_, fmt) in enumerate(chars):
            if spans and spans[-1][2] == fmt:
                spans[-1] = (spans[-1][0], index + 1, fmt)
            else:
                spans.append((index, index + 1, fmt))
        out.append(("text", text, spans))
        chars.clear()

    for item in items:
        if item[0] == "c":
            chars.append((item[1], item[2]))
            continue
        flush()
        out.append(("object", item[1]) if item[0] == "o" else ("break",))
    flush()
    return out


def _display(items: list[tuple]) -> str:
    parts = []
    for item in items:
        if item[0] == "c":
            parts.append(item[1])
        elif item[0] == "o":
            parts.append(f"⟦o{item[1]}⟧")
        else:
            parts.append("\n")
    return "".join(parts)


def _format_source(para: Paragraph, covered: list[bool], start: int, end: int) -> int | None:
    """A plain-text character to borrow run properties from: before ``start``, else from ``end``."""
    for offset in range(start - 1, -1, -1):
        if not covered[offset]:
            return offset
    for offset in range(end, len(para.text)):
        if not covered[offset]:
            return offset
    return None


def parts_of(items: list[tuple], doc: Doc) -> list[str]:
    """The accepted-view text of each paragraph the items make, objects included."""
    parts = [""]
    for item in items:
        if item[0] == "c":
            parts[-1] += item[1]
        elif item[0] == "o":
            parts[-1] += doc.text_of(item[1])
        else:
            parts.append("")
    return parts


class PlanError(Exception):
    def __init__(self, reason: str, detail: str):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def target_items(text: str, doc: Doc) -> list[tuple]:
    """Parse rich text and check every object token against the document."""
    try:
        items = parse(text)
    except RichTextError as exc:
        raise PlanError(REASON_INVALID, str(exc)) from None
    out = []
    for item in items:
        if item[0] != "o":
            out.append(item)
            continue
        group = doc.group_by_id.get(item[1])
        if group is None:
            raise PlanError(REASON_INVALID, f"⟦o{item[1]}⟧ is not an object of this document")
        if item[2] is not None and item[2] != group.label:
            raise PlanError(
                REASON_INVALID,
                f"⟦o{item[1]}⟧ is labelled {item[2]!r} but the document has {group.label!r}; "
                "object content cannot be edited",
            )
        out.append(("o", item[1]))
    return out


def build_hunks(para: Paragraph, doc: Doc, target: list[tuple], split: str) -> list[RichHunk]:
    """Diff the paragraph against ``target`` and check what each edit may touch."""
    groups = doc.groups.get(para.index, [])
    src, spans = source_items(para, groups)
    covered = [False] * len(para.text)
    for group in groups:
        for offset in range(group.start, group.end):
            covered[offset] = True

    hunks = []
    for a, b, c, d in diff_regions(src, target, split):
        if a < b:
            start, end = spans[a][0], spans[b - 1][1]
        else:
            start = spans[a][0] if a < len(spans) else len(para.text)
            end = start
        inserted = target[c:d]
        for item in src[a:b]:
            if item[0] == "o" and not doc.group_by_id[item[1]].delete_ok:
                group = doc.group_by_id[item[1]]
                raise PlanError(REASON_LOCKED, f"{group.token()} ({group.kind}) cannot be deleted")
        for item in inserted:
            if item[0] == "o" and not doc.group_by_id[item[1]].copy_ok:
                group = doc.group_by_id[item[1]]
                raise PlanError(REASON_LOCKED, f"{group.token()} ({group.kind}) cannot be copied or moved")
        insert_text = _display(inserted)
        hunks.append(
            RichHunk(
                paragraph=para.index,
                start=start,
                end=end,
                delete_text=para.text[start:end],
                insert_text=insert_text,
                insert_items=_segments(inserted),
                format_from=_format_source(para, covered, start, end) if inserted else None,
            )
        )
    return hunks


def _structural_problem(para: Paragraph, doc: Doc) -> str | None:
    if not direct_parent_ok(para.element):
        return "only paragraphs directly in the body or in a table cell can be split, joined, deleted or moved"
    if para.index in doc.mirrors:
        return "the paragraph is in a text box"
    if has_math(para.element):
        return "the paragraph holds an equation"
    return None


def _check_splits(para: Paragraph, hunks: list[RichHunk]) -> None:
    for hunk in hunks:
        if any(item[0] == "break" for item in hunk.insert_items):
            blocker = split_blocker(para, hunk.end)
            if blocker:
                raise PlanError(
                    REASON_UNSPLITTABLE,
                    f"a paragraph break at {locator(para.index, hunk.end, hunk.end)} would cut {blocker}",
                )


# --- planning ------------------------------------------------------------------


def plan_op(plan, record, doc: Doc, split: str) -> None:
    """Fill ``plan`` for a paragraph-level ``record``, or mark it skipped."""
    plan.op = record.op
    plan.op_paragraph = record.paragraph
    plan.after = record.after
    plan.join_next = record.join_next
    plan.split = split
    try:
        _plan(plan, record, doc, split)
    except PlanError as exc:
        plan.skip(exc.reason, exc.detail)


def _plan(plan, record, doc: Doc, split: str) -> None:
    if record.paragraph >= len(doc.paragraphs):
        raise PlanError(REASON_NOT_FOUND, f"the document has {len(doc.paragraphs)} paragraphs")
    para = doc.paragraphs[record.paragraph]
    groups = doc.groups.get(para.index, [])
    src, _ = source_items(para, groups)

    if record.op == "rewrite":
        target = target_items(record.text, doc) if record.text is not None else src
        if target == src and not record.join_next:
            raise PlanError(REASON_NO_CHANGE, "the text and its formatting already match 'text'")
        hunks = build_hunks(para, doc, target, split)
        rich = any(item[0] != "text" for hunk in hunks for item in hunk.insert_items)
        deletes_object = any(
            group.start < hunk.end and hunk.start < group.end for hunk in hunks for group in groups
        )
        breaks = any(item[0] == "n" for item in target)
        if breaks or record.join_next:
            problem = _structural_problem(para, doc)
            if problem:
                raise PlanError(REASON_STRUCTURE, problem)
        elif para.index in doc.mirrors and (rich or deletes_object):
            raise PlanError(REASON_STRUCTURE, "objects in a text box cannot be inserted or deleted")
        if record.join_next:
            if has_sect_pr(para.element):
                raise PlanError(REASON_STRUCTURE, "the paragraph ends a section; joining would remove the section break")
            if not next_is_paragraph(para.element):
                raise PlanError(REASON_STRUCTURE, "no paragraph follows in the same place to join with")
        _check_splits(para, hunks)
        plan.hunks = hunks
        plan.mark_delete = record.join_next
        plan.parts = parts_of(target, doc)
        return

    # delete and move both remove the paragraph where it is.
    problem = _structural_problem(para, doc)
    if problem:
        raise PlanError(REASON_STRUCTURE, problem)
    if has_sect_pr(para.element):
        raise PlanError(REASON_STRUCTURE, "the paragraph ends a section; delete it in Word")
    for group in groups:
        if not group.delete_ok:
            raise PlanError(REASON_LOCKED, f"{group.token()} ({group.kind}) cannot be deleted")
    if para.text:
        plan.hunks = [RichHunk(para.index, 0, len(para.text), para.text, "", [])]
    plan.mark_delete = next_is_paragraph(para.element)
    if not plan.mark_delete:
        # The last paragraph in its place: as Word does, delete the mark of the
        # paragraph before it, so no empty paragraph is left behind.
        previous = para.element.getprevious()
        while previous is not None and not isinstance(previous.tag, str):
            previous = previous.getprevious()
        if para.index > 0 and previous is doc.paragraphs[para.index - 1].element and not has_sect_pr(previous):
            plan.mark_delete_previous = True
        else:
            plan.notes.append(_EMPTY_REMAINS.format(locator(para.index)))

    if record.op == "delete":
        plan.parts = [""]
        return

    if record.after >= len(doc.paragraphs):
        raise PlanError(REASON_NOT_FOUND, f"'after' names p{record.after}; the document has {len(doc.paragraphs)} paragraphs")
    if record.after >= 0:
        anchor = doc.paragraphs[record.after]
        anchor_problem = _structural_problem(anchor, doc)
        if anchor_problem:
            raise PlanError(REASON_STRUCTURE, f"cannot insert after {locator(anchor.index)}: {anchor_problem}")
    for group in groups:
        if not group.copy_ok:
            raise PlanError(REASON_LOCKED, f"{group.token()} ({group.kind}) cannot be copied or moved")
    copy = accepted_copy(para.element)
    if build_paragraph(copy, para.index).text != para.text:
        raise PlanError(REASON_STRUCTURE, "the paragraph could not be copied faithfully")
    target = target_items(record.text, doc) if record.text is not None else src
    plan.copy_hunks = build_hunks(para, doc, target, split) if target != src else []
    _check_splits(para, plan.copy_hunks)
    plan.parts = parts_of(target, doc)


def detect_op_conflicts(plans) -> None:
    """One paragraph-level record per paragraph; no text record inside one; no move cycles."""
    owners: dict[int, list] = {}
    for plan in plans:
        if plan.status == "applied" and plan.op in ("rewrite", "delete", "move"):
            owners.setdefault(plan.op_paragraph, []).append(plan)
    for paragraph, group in owners.items():
        if len(group) > 1:
            for plan in group:
                others = ", ".join(str(p.index) for p in group if p is not plan)
                plan.skip(REASON_CONFLICT, f"{locator(paragraph)} is also the target of record(s) {others}")
    claimed = {p.op_paragraph: p for p in plans if p.status == "applied" and p.op in ("rewrite", "delete", "move")}
    for plan in plans:
        if plan.status != "applied" or plan.op is not None:
            continue
        touched = sorted({h.paragraph for h in plan.hunks if h.paragraph in claimed})
        if touched:
            owner = claimed[touched[0]]
            plan.skip(REASON_CONFLICT, f"overlaps record {owner.index}, which rewrites {locator(touched[0])}")
            owner.skip(REASON_CONFLICT, f"overlaps record {plan.index}")
            claimed.pop(touched[0], None)

    live = [p for p in plans if p.status == "applied" and p.op in ("rewrite", "delete", "move")]
    for plan in live:
        if not plan.mark_delete_previous:
            continue
        before = plan.op_paragraph - 1
        if any(other.op == "move" and other.after == before for other in live):
            # A copy will sit right after the previous paragraph; joining would merge into it.
            plan.mark_delete_previous = False
            plan.notes.append(_EMPTY_REMAINS.format(locator(plan.op_paragraph)))
        elif any(other.op_paragraph == before and other.mark_delete for other in live):
            plan.mark_delete_previous = False  # already joined to it

    moves = {p.op_paragraph: p for p in plans if p.status == "applied" and p.op == "move"}
    for start, plan in list(moves.items()):
        seen = {start}
        anchor = plan.after
        while anchor in moves and moves[anchor].status == "applied":
            if anchor in seen:
                for node in seen:
                    if moves[node].status == "applied":
                        moves[node].skip(REASON_CONFLICT, "moves that name each other as 'after' form a cycle")
                break
            seen.add(anchor)
            anchor = moves[anchor].after


# --- execution -----------------------------------------------------------------


def move_order(plans) -> list:
    """Applied moves, each after the move its anchor depends on."""
    pending = [p for p in plans if p.status == "applied" and p.op == "move"]
    moved = {p.op_paragraph for p in pending}
    done: set[int] = set()
    ordered = []
    while pending:
        progress = False
        for plan in list(pending):
            if plan.after not in moved or plan.after in done:
                ordered.append(plan)
                done.add(plan.op_paragraph)
                pending.remove(plan)
                progress = True
        if not progress:  # pragma: no cover - cycles are skipped by the planner
            break
    return ordered


def execute(root, doc: Doc, plans, ctx, pristine: list[Paragraph], group_for, apply_hunk) -> None:
    """Paragraph marks and moved copies.  In-place hunks are applied before this."""
    for plan in plans:
        if plan.status != "applied" or plan.op not in ("rewrite", "delete", "move"):
            continue
        if plan.mark_delete:
            set_mark(doc.paragraphs[plan.op_paragraph].element, "del", ctx)
        if plan.mark_delete_previous:
            set_mark(doc.paragraphs[plan.op_paragraph - 1].element, "del", ctx)

    tails: dict[int, object] = {}
    start_tail = None
    for plan in move_order(plans):
        source = pristine[plan.op_paragraph].element
        copy = accepted_copy(source)
        if plan.after == -1:
            first = doc.paragraphs[0].element
            if start_tail is None:
                first.getparent().insert(first.getparent().index(first), copy)
            else:
                start_tail.addnext(copy)
            start_tail = copy
        else:
            anchor = tails.get(plan.after, doc.paragraphs[plan.after].element)
            anchor.addnext(copy)
            tails[plan.after] = copy
        tails.setdefault(plan.op_paragraph, copy)

        if plan.copy_hunks:
            scratch = type(ctx)(author=_SCRATCH_AUTHOR, date=ctx.date, next_id_value=ctx.next_id_value)
            para = build_paragraph(copy, plan.op_paragraph)
            for hunk in sorted(plan.copy_hunks, key=lambda h: (h.start, h.end), reverse=True):
                apply_hunk(para, hunk, scratch, group_for)
            ctx.next_id_value = scratch.next_id_value
            accept_author(copy, _SCRATCH_AUTHOR)
        wrap_runs(copy, ctx)
        set_mark(copy, "ins", ctx)


def expected_paragraphs(doc: Doc, plans, legacy_texts: dict[int, str]) -> list[tuple[str, bool]]:
    """What the output should read, paragraph by paragraph, once everything is accepted.

    Each entry is ``(text, mark_deleted)``.  ``legacy_texts`` holds the text of
    paragraphs changed by old_text/new_text records.
    """
    ops = {p.op_paragraph: p for p in plans if p.status == "applied" and p.op in ("rewrite", "delete", "move")}
    blocks: dict[object, list[tuple[str, bool]]] = {}
    order: list[object] = []
    for para in doc.paragraphs:
        own_flag = mark_deleted(para.element)
        plan = ops.get(para.index)
        if plan is None:
            block = [(legacy_texts.get(para.index, para.text), own_flag)]
        elif plan.op == "rewrite":
            parts = plan.parts
            block = [(text, False) for text in parts[:-1]]
            block.append((parts[-1], own_flag or plan.join_next))
        else:
            block = [("", own_flag or plan.mark_delete)]
        key = ("in", para.index)
        blocks[key] = block
        order.append(key)
    for plan in ops.values():
        if plan.mark_delete_previous:
            block = blocks[("in", plan.op_paragraph - 1)]
            block[-1] = (block[-1][0], True)

    tails: dict[int, object] = {}
    start_tail = None
    for plan in move_order(plans):
        key = ("copy", plan.op_paragraph)
        blocks[key] = [(text, False) for text in plan.parts]
        if plan.after == -1:
            position = 0 if start_tail is None else order.index(start_tail) + 1
            start_tail = key
        else:
            anchor = tails.get(plan.after, ("in", plan.after))
            position = order.index(anchor) + 1
            tails[plan.after] = key
        order.insert(position, key)
        tails.setdefault(plan.op_paragraph, key)

    out: list[tuple[str, bool]] = []
    for key in order:
        out.extend(blocks[key])
    return out
