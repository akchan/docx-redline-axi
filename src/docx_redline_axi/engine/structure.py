"""Paragraph-level tracked changes: split, join, delete and move paragraphs.

Word records a paragraph change on the paragraph mark, in ``w:pPr/w:rPr``:

* ``<w:ins/>`` there means the mark was inserted.  Splitting ``AB`` into ``A``
  and ``B`` gives ``<w:p>A [mark inserted]</w:p><w:p>B [original mark]</w:p>``.
  Rejecting it joins the two again.
* ``<w:del/>`` there means the mark was deleted: on acceptance the paragraph
  joins the next one.  Deleting a whole paragraph is its content in ``w:del``
  plus a deleted mark.

A move is a deletion in place plus an inserted copy elsewhere.  The copy is
built from the untouched source paragraph with every earlier revision accepted,
so it holds exactly the text the editor saw.

Splits are made in one pass at the end.  While hunks are applied, a split is a
marker element (:data:`MARKER`) placed where the paragraph break goes; the
pass cuts every paragraph at its markers and removes them.
"""

from __future__ import annotations

import copy

import lxml.etree as ET

from .docx_text import SPLITTABLE_CONTAINERS, Paragraph, W, localname, namespace, q
from .objects import ObjectGroup

#: Placeholder for a paragraph break while hunks are applied.  Never written.
MARKER = "{urn:docx-redline:internal}split"

W14 = "http://schemas.microsoft.com/office/word/2010/wordml"
MATH = "http://schemas.openxmlformats.org/officeDocument/2006/math"

#: ``w:pPr`` children that must follow ``w:rPr``.
_PPR_AFTER_RPR = ("sectPr", "pPrChange")

#: Elements dropped from a moved copy: anchors that must stay unique, and
#: revision records that belong to the original.
_DROP_FROM_COPY = (
    "bookmarkStart",
    "bookmarkEnd",
    "commentRangeStart",
    "commentRangeEnd",
    "commentReference",
    "moveFromRangeStart",
    "moveFromRangeEnd",
    "moveToRangeStart",
    "moveToRangeEnd",
    "permStart",
    "permEnd",
    "proofErr",
    "rPrChange",
    "pPrChange",
)


# --- paragraph facts -----------------------------------------------------------


def container_kind(p) -> str:
    """``body``, ``tbl`` (a table cell) or ``box`` (a text box), else ``other``."""
    for ancestor in p.iterancestors():
        name = localname(ancestor)
        if name == "txbxContent":
            return "box"
        if name == "tc":
            return "tbl"
        if name == "body":
            return "body"
    return "other"


def direct_parent_ok(p) -> bool:
    """Structural edits only where a paragraph's parent is the body or a table cell."""
    parent = p.getparent()
    return parent is not None and localname(parent) in ("body", "tc") and namespace(parent) == W


def has_math(p) -> bool:
    return any(True for _ in p.iter(f"{{{MATH}}}oMath", f"{{{MATH}}}oMathPara"))


def has_sect_pr(p) -> bool:
    ppr = p.find(q("pPr"))
    return ppr is not None and ppr.find(q("sectPr")) is not None


def mark_deleted(p) -> bool:
    """True if the paragraph mark carries a deletion (any author)."""
    ppr = p.find(q("pPr"))
    rpr = None if ppr is None else ppr.find(q("rPr"))
    if rpr is None:
        return False
    return rpr.find(q("del")) is not None or rpr.find(q("moveFrom")) is not None


def next_is_paragraph(p) -> bool:
    """True if a deleted mark would join ``p`` to a following paragraph."""
    node = p.getnext()
    while node is not None and not isinstance(node.tag, str):
        node = node.getnext()
    return node is not None and node.tag == q("p")


def split_blocker(para: Paragraph, pos: int) -> str | None:
    """A container a paragraph break at ``pos`` would have to cut but must not."""
    piece = para.insert_anchor_piece(pos)
    if piece is None:
        return None
    node = piece.run.getparent()
    while node is not None and localname(node) != "p":
        name = localname(node)
        if name not in SPLITTABLE_CONTAINERS:
            prefix = node.prefix
            return f"{prefix}:{name}" if prefix else name
        node = node.getparent()
    return None


# --- paragraph marks -----------------------------------------------------------


def _ppr(p, create: bool):
    ppr = p.find(q("pPr"))
    if ppr is None and create:
        ppr = ET.Element(q("pPr"))
        p.insert(0, ppr)
    return ppr


def _mark_rpr(ppr, create: bool):
    rpr = ppr.find(q("rPr"))
    if rpr is None and create:
        rpr = ET.Element(q("rPr"))
        index = len(ppr)
        for position, child in enumerate(ppr):
            if localname(child) in _PPR_AFTER_RPR:
                index = position
                break
        ppr.insert(index, rpr)
    return rpr


def clear_mark_revisions(p) -> None:
    ppr = p.find(q("pPr"))
    rpr = None if ppr is None else ppr.find(q("rPr"))
    if rpr is None:
        return
    for name in ("ins", "del", "moveFrom", "moveTo"):
        for node in rpr.findall(q(name)):
            rpr.remove(node)


def set_mark(p, kind: str, ctx) -> None:
    """Record the paragraph mark of ``p`` as inserted or deleted by ``ctx.author``."""
    rpr = _mark_rpr(_ppr(p, create=True), create=True)
    node = ET.Element(q(kind))
    ctx.stamp(node)
    if kind == "ins":
        rpr.insert(0, node)
    else:
        # w:del follows w:ins in CT_ParaRPr.
        index = 0
        for position, child in enumerate(rpr):
            if localname(child) == "ins":
                index = position + 1
        rpr.insert(index, node)


def mark_rpr_template(p):
    """The paragraph mark's run properties, minus revision records, or ``None``."""
    ppr = p.find(q("pPr"))
    rpr = None if ppr is None else ppr.find(q("rPr"))
    if rpr is None:
        return None
    rpr = copy.deepcopy(rpr)
    for name in ("ins", "del", "moveFrom", "moveTo", "rPrChange"):
        for node in rpr.findall(q(name)):
            rpr.remove(node)
    return rpr


# --- moved copies --------------------------------------------------------------


def _unwrap(elem) -> None:
    parent = elem.getparent()
    index = parent.index(elem)
    for child in list(elem):
        parent.insert(index, child)
        index += 1
    parent.remove(elem)


def accepted_copy(p):
    """A detached copy of ``p`` with every revision accepted and unique anchors dropped."""
    out = copy.deepcopy(p)
    for name in ("del", "moveFrom"):
        for node in list(out.iter(q(name))):
            if node.getparent() is not None:
                node.getparent().remove(node)
    for name in ("ins", "moveTo"):
        for node in list(out.iter(q(name))):
            parent = node.getparent()
            if parent is None:
                continue
            if localname(parent) == "rPr":
                parent.remove(node)
            else:
                _unwrap(node)
    for name in _DROP_FROM_COPY:
        for node in list(out.iter(q(name))):
            parent = node.getparent()
            if parent is None:
                continue
            parent.remove(node)
            if localname(parent) == "r" and not [c for c in parent if localname(c) != "rPr"]:
                parent.getparent().remove(parent)
    for attr in ("paraId", "textId"):
        out.attrib.pop(f"{{{W14}}}{attr}", None)
    ppr = out.find(q("pPr"))
    if ppr is not None:
        for node in ppr.findall(q("sectPr")):
            ppr.remove(node)
    return out


def accept_author(p, author: str) -> None:
    """Accept, in place, the revisions ``author`` made inside ``p``."""
    for node in list(p.iter(q("del"))):
        if node.get(q("author")) == author and node.getparent() is not None:
            node.getparent().remove(node)
    for node in list(p.iter(q("ins"))):
        if node.get(q("author")) == author and node.getparent() is not None:
            _unwrap(node)


_WRAP_INTO = ("hyperlink", "smartTag", "customXml", "dir", "bdo", "fldSimple")


def wrap_runs(container, ctx) -> None:
    """Put every run under ``container`` inside a ``w:ins`` by ``ctx.author``."""
    group: list = []

    def flush() -> None:
        if not group:
            return
        ins = ctx.stamp(ET.Element(q("ins")))
        container.insert(container.index(group[0]), ins)
        for run in group:
            ins.append(run)
        group.clear()

    for child in list(container):
        name = localname(child)
        if child.tag == q("r"):
            group.append(child)
            continue
        flush()
        if name in _WRAP_INTO and namespace(child) == W:
            wrap_runs(child, ctx)
        elif name == "sdt":
            for sub in child:
                if localname(sub) == "sdtContent":
                    wrap_runs(sub, ctx)
    flush()


def copy_group_runs(group: ObjectGroup) -> list:
    """Fresh runs that reproduce ``group``: one run per piece, in order."""
    runs = []
    for piece in group.pieces:
        run = ET.Element(q("r"))
        rpr = piece.run.find(q("rPr"))
        if rpr is not None:
            rpr = copy.deepcopy(rpr)
            for mark in rpr.findall(q("rPrChange")):
                rpr.remove(mark)
            run.append(rpr)
        node = copy.deepcopy(piece.node)
        if node.tag == q("delInstrText"):
            node.tag = q("instrText")
        run.append(node)
        runs.append(run)
    return runs


# --- splitting -----------------------------------------------------------------


def _paragraph_of(node):
    for ancestor in node.iterancestors():
        if ancestor.tag == q("p"):
            return ancestor
    raise ValueError("split marker outside a paragraph")


def _clone_shell(container, ctx):
    shell = ET.Element(container.tag)
    for name, value in container.attrib.items():
        shell.set(name, value)
    if container.get(q("id")) is not None:
        shell.set(q("id"), ctx.next_id())
    for child in container:
        if not localname(child).endswith("Pr"):
            break
        shell.append(copy.deepcopy(child))
    return shell


def _has_content(container) -> bool:
    return any(not localname(child).endswith("Pr") for child in container)


def split_at(marker, ctx) -> None:
    """Cut the paragraph holding ``marker`` in two there; the left part's mark is inserted."""
    p = _paragraph_of(marker)
    while marker.getparent() is not p:
        parent = marker.getparent()
        if localname(parent) not in SPLITTABLE_CONTAINERS:
            raise ValueError(f"cannot split a paragraph inside {localname(parent)}")
        grandparent = parent.getparent()
        lead = 0
        for child in parent:
            if not localname(child).endswith("Pr"):
                break
            lead += 1
        index = parent.index(marker)
        before = list(parent)[lead:index]
        if before:
            shell = _clone_shell(parent, ctx)
            for node in before:
                shell.append(node)
            grandparent.insert(grandparent.index(parent), shell)
        grandparent.insert(grandparent.index(parent), marker)
        if not _has_content(parent):
            grandparent.remove(parent)

    left = ET.Element(q("p"))
    for name, value in p.attrib.items():
        if name not in (f"{{{W14}}}paraId", f"{{{W14}}}textId"):
            left.set(name, value)
    ppr = p.find(q("pPr"))
    if ppr is not None:
        left_ppr = copy.deepcopy(ppr)
        for node in left_ppr.findall(q("sectPr")) + left_ppr.findall(q("pPrChange")):
            left_ppr.remove(node)
        left.append(left_ppr)
    for node in list(p)[: p.index(marker)]:
        if node is ppr:
            continue
        left.append(node)
    p.getparent().insert(p.getparent().index(p), left)
    p.remove(marker)
    clear_mark_revisions(left)
    set_mark(left, "ins", ctx)


def split_all(root, ctx) -> int:
    """Split every paragraph at its markers, left to right.  Returns the number of splits."""
    count = 0
    while True:
        marker = next(root.iter(MARKER), None)
        if marker is None:
            return count
        split_at(marker, ctx)
        count += 1
