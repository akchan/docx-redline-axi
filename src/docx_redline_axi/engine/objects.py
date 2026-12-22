"""Protected inline objects: fields, tabs, breaks, images, note marks.

Paragraph-level records (``rewrite``/``move``) and ``extract`` never let an
editor touch these from the inside.  Each becomes one *group* with a
document-wide id, shown as ``⟦o12:[1,2]⟧`` in an extract.  A group can be kept,
deleted or (for some kinds) copied, but its content is never rewritten.

A complex field (``w:fldChar`` begin ... end) is one group with its result text,
so an EndNote citation ``[1,2]`` is protected as a whole.  A field that spans
paragraphs (an EndNote bibliography) is cut into one group per paragraph and
locked: it can be neither deleted nor copied.  So is a ``w:fldSimple``, which
cannot sit inside ``w:ins`` or ``w:del``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .docx_text import MC, Paragraph, Piece, W, localname, namespace, q

#: Longest label shown inside a token.
LABEL_MAX = 40

#: Kind, label, may be deleted, may be copied -- by element local name.
_SINGLE = {
    "tab": ("tab", "TAB", True, True),
    "ptab": ("tab", "TAB", True, True),
    "noBreakHyphen": ("hyphen", "NBH", True, True),
    "softHyphen": ("hyphen", "SHY", True, True),
    "br": ("break", "BR", True, True),
    "cr": ("break", "BR", True, True),
    "sym": ("symbol", "SYM", True, True),
    "drawing": ("image", "IMG", True, False),
    "pict": ("image", "IMG", True, False),
    "object": ("image", "OBJ", True, False),
    "footnoteReference": ("note", "FOOTNOTE", False, False),
    "endnoteReference": ("note", "ENDNOTE", False, False),
}


@dataclass
class ObjectGroup:
    id: int
    paragraph: int
    start: int
    end: int
    kind: str
    label: str
    delete_ok: bool
    copy_ok: bool
    pieces: list[Piece] = field(default_factory=list)

    def token(self) -> str:
        return f"⟦o{self.id}:{self.label}⟧"


def _clean_label(text: str) -> str:
    text = text.replace("\x00", "")
    for bad, good in (("⟦", "["), ("⟧", "]"), ("\n", " "), ("\r", " "), ("\t", " ")):
        text = text.replace(bad, good)
    text = " ".join(text.split())
    if len(text) > LABEL_MAX:
        text = text[: LABEL_MAX - 1] + "…"
    return text


def _fld_simple_of(run):
    node = run.getparent()
    while node is not None and localname(node) != "p":
        if localname(node) == "fldSimple":
            return node
        node = node.getparent()
    return None


def _lone_spec(piece: Piece) -> tuple[str, str, bool, bool]:
    node = piece.node
    name = localname(node)
    if namespace(node) == MC:
        return ("image", "IMG", True, False)
    if namespace(node) != W:
        return ("math", "MATH", False, False)
    if name in ("fldChar", "instrText"):
        # A stray field character with no begin: leave it alone.
        return ("field", "FIELD", False, False)
    return _SINGLE.get(name, ("object", name.upper() or "OBJ", False, False))


class _Builder:
    def __init__(self) -> None:
        self.next_id = 1
        self.depth = 0  # complex-field nesting, carried across paragraphs

    def paragraph(self, para: Paragraph) -> list[ObjectGroup]:
        groups: list[ObjectGroup] = []

        def new_group(start: int, kind: str, delete_ok: bool, copy_ok: bool, label: str = "") -> ObjectGroup:
            group = ObjectGroup(self.next_id, para.index, start, start, kind, label, delete_ok, copy_ok)
            self.next_id += 1
            return group

        def close(group: ObjectGroup, end: int) -> None:
            group.end = end
            if group.kind == "field":
                text = "".join(para.text[p.start : p.end] for p in group.pieces if p.kind == "text")
                group.label = _clean_label(text) or "FIELD"
            if group.end > group.start:
                groups.append(group)

        # Carried in from the previous paragraph: a locked slice.
        field_group = new_group(0, "field", False, False) if self.depth > 0 else None
        simple_group: ObjectGroup | None = None
        simple_elem = None

        for piece in para.pieces:
            simple = _fld_simple_of(piece.run) if self.depth == 0 else None
            if simple_group is not None and simple is not simple_elem:
                close(simple_group, piece.start)
                simple_group, simple_elem = None, None
            if simple is not None:
                if simple_group is None:
                    simple_group = new_group(piece.start, "field", False, False)
                    simple_elem = simple
                simple_group.pieces.append(piece)
                continue

            is_fld = (
                piece.kind == "object" and localname(piece.node) == "fldChar" and namespace(piece.node) == W
            )
            fld_type = piece.node.get(q("fldCharType")) if is_fld else None
            if fld_type == "begin":
                if self.depth == 0:
                    field_group = new_group(piece.start, "field", True, True)
                self.depth += 1
            if self.depth > 0 and field_group is not None:
                field_group.pieces.append(piece)
                if fld_type == "end":
                    self.depth -= 1
                    if self.depth == 0:
                        close(field_group, piece.end)
                        field_group = None
                continue
            if piece.kind == "text":
                continue
            kind, label, delete_ok, copy_ok = _lone_spec(piece)
            group = new_group(piece.start, kind, delete_ok, copy_ok, label)
            group.pieces.append(piece)
            close(group, piece.end)

        if simple_group is not None:
            close(simple_group, len(para.text))
        if field_group is not None:
            # The field goes on into the next paragraph: lock this slice.
            field_group.delete_ok = field_group.copy_ok = False
            close(field_group, len(para.text))
        return sorted(groups, key=lambda g: g.start)


def build_groups(paragraphs: list[Paragraph]) -> dict[int, list[ObjectGroup]]:
    """Object groups per paragraph index, ids numbered through the document."""
    builder = _Builder()
    return {para.index: builder.paragraph(para) for para in paragraphs}


def all_groups(groups: dict[int, list[ObjectGroup]]) -> dict[int, ObjectGroup]:
    return {g.id: g for gs in groups.values() for g in gs}


def source_items(para: Paragraph, groups: list[ObjectGroup]) -> tuple[list[tuple], list[tuple[int, int]]]:
    """The paragraph as diff items, and each item's ``[start, end)`` in its text."""
    by_start = {g.start: g for g in groups}
    items: list[tuple] = []
    spans: list[tuple[int, int]] = []
    pos = 0
    while pos < len(para.text):
        group = by_start.get(pos)
        if group is not None:
            items.append(("o", group.id))
            spans.append((group.start, group.end))
            pos = group.end
            continue
        items.append(("c", para.text[pos], para.formats[pos]))
        spans.append((pos, pos + 1))
        pos += 1
    return items, spans
