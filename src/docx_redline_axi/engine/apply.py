"""Apply a findings file to a .docx and verify the result before anything is written."""

from __future__ import annotations

import copy
import hashlib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .checks import (
    accepted_paragraphs,
    added_revision_problems,
    insertions_independent,
    is_reversible,
    revision_fingerprint,
)
from .docx_text import build_paragraphs, fallback_mirrors
from .findings import OpRecord, load_findings
from .objects import all_groups, build_groups
from .package import entry_names, package_bytes, read_package
from .paragraph_ops import Doc, execute, expected_paragraphs
from .planner import plan_records
from .revisions import apply_hunk, apply_plan, make_context
from .structure import MARKER, split_all

#: ``w:date`` is an ``xsd:dateTime``; this is the shape Word itself writes.
DATE_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

#: 10: replaces split (ja, en) with split (char, word).
SCHEMA_VERSION = 10


class SourceMismatch(Exception):
    """The findings were made from another version of the .docx."""


@dataclass
class Redline:
    #: The finished package, or ``None`` when a verification check failed.
    data: bytes | None
    report: dict


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha256(path: Path) -> str:
    return sha256(path.read_bytes())


def redline(source: Path, findings: Path, *, author: str, date: str, split: str) -> Redline:
    """Plan, apply and verify.  Reads the two inputs and writes nothing."""
    source_sha = file_sha256(source)
    records = load_findings(findings)
    for record in records:
        if isinstance(record, OpRecord) and record.op == "require_source" and record.sha256 != source_sha:
            raise SourceMismatch
    package = read_package(source)
    root = package.root
    source_root = copy.deepcopy(root)
    paragraphs = build_paragraphs(root)
    groups = build_groups(paragraphs)
    mirrors = fallback_mirrors(root, paragraphs)
    doc = Doc(paragraphs, groups, all_groups(groups), mirrors)
    pristine = build_paragraphs(source_root)
    pristine_groups = all_groups(build_groups(pristine))
    plans = plan_records(paragraphs, records, doc, split)
    expected = expected_paragraphs(doc, plans, _text_record_results(paragraphs, plans))

    # The reversibility check cannot see another author's revision being
    # rewritten, so their revisions are fingerprinted before the first edit.
    revisions_before = revision_fingerprint(root, author)
    ctx = make_context(root, author, date)
    _, mirror_notes = apply_plan(paragraphs, plans, ctx, mirrors=mirrors, group_for=pristine_groups.__getitem__)
    execute(root, doc, plans, ctx, pristine, pristine_groups.__getitem__, apply_hunk)
    split_all(root, ctx)
    if next(root.iter(MARKER), None) is not None:  # pragma: no cover - split_all removes them all
        raise RuntimeError("a paragraph-break marker was left in the document")

    notes = _ignored_key_notes(plans) + mirror_notes + [note for plan in plans for note in plan.notes]

    data = package_bytes(package)
    # Faults the source already had are not counted.
    added = added_revision_problems(source_root, root)
    notes.extend(f"revision markup fault added by this run: {line}" for line in added)
    accepted = accepted_paragraphs(root)
    verification = {
        "reversible": is_reversible(source_root, root, author),
        "insertions_independent": insertions_independent(root, ctx.created_insertion_ids()),
        "other_revisions_preserved": revision_fingerprint(root, author) == revisions_before,
        "revisions_wellformed": not added,
        "media_preserved": entry_names(data) == sorted(package.names()),
        "matches_intent": accepted == expected,
        "source_unchanged": file_sha256(source) == source_sha,
    }
    if not verification["matches_intent"]:
        notes.append(_intent_mismatch(accepted, expected))
    ok = all(verification.values())
    report = {
        "schema_version": SCHEMA_VERSION,
        "tool": "docx-redline-axi",
        "source": str(source),
        "source_sha256": source_sha,
        "findings": str(findings),
        "findings_sha256": file_sha256(findings),
        "out": None,
        "out_sha256": sha256(data) if ok else None,
        "author": author,
        "date": date,
        "split": split,
        "counts": _counts(plans),
        "verification": verification,
        "notes": notes,
        "records": [plan.to_json() for plan in plans],
    }
    return Redline(data if ok else None, report)


def _counts(plans) -> dict:
    # require_source is a guard, not an edit.
    plans = [plan for plan in plans if plan.op != "require_source"]
    reasons = Counter(plan.reason for plan in plans if plan.status == "skipped")
    applied = [plan for plan in plans if plan.status == "applied"]
    return {
        "records": len(plans),
        "applied": len(applied),
        "skipped": sum(reasons.values()),
        "hunks": sum(len(plan.hunks) for plan in applied),
        "by_reason": dict(sorted(reasons.items())),
    }


def _ignored_key_notes(plans) -> list[str]:
    """One note naming the keys the findings carried but this tool never reads.

    Unknown keys are allowed, since a producer may add its own bookkeeping.
    Naming them makes a misspelled key such as ``replace_al`` visible.
    """
    seen: dict[str, list[int]] = {}
    for plan in plans:
        for key in plan.ignored_keys:
            seen.setdefault(key, []).append(plan.index)
    if not seen:
        return []
    return [
        "key(s) not in the contract were carried through unread: "
        + "; ".join(
            f"{key!r} on record(s) " + ", ".join(str(i) for i in indexes) for key, indexes in sorted(seen.items())
        )
    ]


def _text_record_results(paragraphs, plans) -> dict[int, str]:
    """Paragraph texts after the old_text/new_text records, for the intent check."""
    by_paragraph: dict[int, list] = {}
    for plan in plans:
        if plan.status == "applied" and plan.op is None:
            for hunk in plan.hunks:
                by_paragraph.setdefault(hunk.paragraph, []).append(hunk)
    out = {}
    for index, hunks in by_paragraph.items():
        text = paragraphs[index].text
        for hunk in sorted(hunks, key=lambda h: (h.start, h.end), reverse=True):
            text = text[: hunk.start] + hunk.insert_text + text[hunk.end :]
        out[index] = text
    return out


def _intent_mismatch(actual, expected) -> str:
    for index, (got, want) in enumerate(zip(actual, expected, strict=False)):
        if got != want:
            return (
                f"accepted output paragraph {index} reads {got[0].replace(chr(0), '')!r} "
                f"(mark deleted: {got[1]}), expected {want[0].replace(chr(0), '')!r} (mark deleted: {want[1]})"
            )
    return f"the accepted output has {len(actual)} paragraphs, expected {len(expected)}"
