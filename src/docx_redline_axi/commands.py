"""The document commands: read, locate, extract, diff, apply.  Each returns a TOON document."""

from __future__ import annotations

import json
import os
import re
import shlex
from datetime import UTC, datetime
from pathlib import Path

from .argspec import PROG, Command, Flag, integer
from .engine.apply import DATE_FORMAT, SourceMismatch, file_sha256, redline
from .engine.docx_text import BASELINE, SUBSCRIPT, SUPERSCRIPT, build_paragraphs, locator
from .engine.extract import ExtractError, diff_records, extract_text
from .engine.findings import Scope, ScopeError
from .engine.objects import build_groups
from .engine.package import PackageError, read_package, write_atomically
from .engine.planner import find_occurrences
from .engine.structure import container_kind
from .engine.tokens import SPLIT_MODES
from .errors import AxiError, usage

#: Longest text shown per row before it is cut, unless --full is given.
PREVIEW_CHARS = 500
READ_LIMIT = "50"
READ_FIELDS = "p,text"
CONTEXT_CHARS = 30
MAX_SKIPPED = 20
MAX_ERRORS = 20
MAX_PLACES = 5

TAGS = {SUPERSCRIPT: "sup", SUBSCRIPT: "sub", BASELINE: None}


# --- shared ------------------------------------------------------------------


def short_path(path: Path) -> str:
    """``path`` relative to the working directory, or with the home directory as ``~``."""
    path = Path(path)
    for base, prefix in ((Path.cwd(), ""), (Path.home(), "~/")):
        try:
            return prefix + str(path.relative_to(base.resolve()))
        except ValueError:
            continue
    return str(path)


def shell_path(path: Path) -> str:
    """``short_path`` as it has to be typed in a shell, for the commands in ``help``."""
    text = short_path(path)
    if text.startswith("~/"):
        return "~/" + shlex.quote(text[2:])  # a quoted ~ would not expand
    return shlex.quote(f"./{text}" if text.startswith("-") else text)


def input_file(value: str, what: str, help: list[str] | None = None) -> Path:
    path = Path(value).expanduser().resolve()
    if not path.is_file():
        raise AxiError(f"{what} {value} does not exist", "NOT_FOUND", help or [f"{PROG}"])
    return path


def source_file(value: str) -> Path:
    path = input_file(value, "document", [f"run `{PROG}` in the folder that holds the manuscript to list its .docx files"])
    if path.suffix.lower() != ".docx":
        raise usage(f"{value} is not a .docx", ["save it as .docx in Word first"])
    return path


def load(path: Path):
    """The paragraphs of ``path`` in the accepted view, with paragraph numbers."""
    try:
        return build_paragraphs(read_package(path).root)
    except PackageError as exc:
        raise unreadable(path, exc) from exc


def unreadable(path: Path, exc: Exception) -> AxiError:
    return AxiError(
        f"{short_path(path)} cannot be read as a Word document: {exc}",
        "INVALID_DOCUMENT",
        ["open it in Word, save it again as .docx, then rerun the command"],
    )


def parse_scope(value: str | None) -> Scope | None:
    if value is None:
        return None
    try:
        return Scope.parse(value)
    except ScopeError as exc:
        raise usage(f"--paragraphs: {exc}", ["write --paragraphs p10-20, p3,p10-12 or p120-"]) from exc


def refuse_shared_paths(paths: dict[str, Path]) -> None:
    """Inputs are never written to, and one output never overwrites another."""
    named = list(paths.items())
    for index, (name, path) in enumerate(named):
        for other_name, other in named[index + 1 :]:
            if _same_file(path, other):
                raise usage(f"{name} and {other_name} are the same file ({path})", [f"give {other_name} its own path"])


def _same_file(left: Path, right: Path) -> bool:
    # samefile sees through symlinks, hard links and case-insensitive
    # filesystems.  Case folding also covers an output that does not exist yet.
    try:
        return os.path.samefile(left, right)
    except OSError:
        return os.path.realpath(left).casefold() == os.path.realpath(right).casefold()


def refuse_overwrite(path: Path, force: bool) -> None:
    if path.exists() and not force:
        raise AxiError(
            f"{short_path(path)} already exists", "OUTPUT_EXISTS", ["choose another --out, or add --force to replace it"]
        )


def save(data: bytes, path: Path) -> None:
    try:
        write_atomically(data, path)
    except OSError as exc:
        raise AxiError(
            f"{short_path(path)} cannot be written: {exc.strerror}", "WRITE_FAILED", ["choose an --out you can write to"]
        ) from exc


class Preview:
    """Cuts long text and remembers whether it cut anything."""

    def __init__(self, full: bool, limit: int = PREVIEW_CHARS):
        self.limit = None if full else limit
        self.cut = False

    def __call__(self, text: str) -> str:
        if self.limit is None or len(text) <= self.limit:
            return text
        self.cut = True
        return f"{text[: self.limit]}... (truncated, {len(text)} chars total)"


# --- read --------------------------------------------------------------------


def plain_text(para, groups) -> str:
    """The text ``old_text`` is matched against, with inline objects shown as tokens."""
    out, pos = [], 0
    for group in sorted(groups, key=lambda g: g.start):
        out += [para.text[pos : group.start], group.token()]
        pos = group.end
    return "".join(out) + para.text[pos:]


def raised_text(para) -> str:
    """The superscript and subscript stretches, as ``<sup>18</sup> <sub>2</sub>``."""
    stretches: list[list[str]] = []
    last = BASELINE
    for char, fmt in zip(para.text, para.formats, strict=True):
        if TAGS.get(fmt):
            if fmt != last:
                stretches.append([TAGS[fmt], ""])
            stretches[-1][1] += char
        last = fmt
    return " ".join(f"<{tag}>{text}</{tag}>" for tag, text in stretches)


FIELDS = {
    "p": lambda para, groups: locator(para.index),
    "text": plain_text,
    "chars": lambda para, groups: len(para.text),
    "in": lambda para, groups: container_kind(para.element),
    "supsub": lambda para, groups: raised_text(para),
}


def read(args: dict) -> dict:
    limit = integer(args["limit"], "--limit")
    scope = parse_scope(args["paragraphs"])
    fields = [name.strip() for name in args["fields"].split(",")]
    unknown = [name for name in fields if name not in FIELDS]
    if unknown:
        raise usage(f"unknown field {unknown[0]!r}", [f"valid fields: {', '.join(FIELDS)}"])
    source = source_file(args["file"])
    paragraphs = load(source)
    groups = build_groups(paragraphs)
    # Empty paragraphs keep their number but are not worth a row.
    chosen = [p for p in paragraphs if p.text and (scope is None or scope.contains(p.index))]
    shown = chosen[:limit]
    where = f" in {scope}" if scope else ""
    out: dict = {
        "file": short_path(source),
        "count": f"{len(shown)} of {len(chosen)} paragraphs with text{where} ({len(paragraphs)} in the document)",
    }
    if not shown:
        out["paragraphs"] = f"0 paragraphs with text{where or ' in this document'}"
        return out
    preview = Preview(args["full"])
    rows = []
    for para in shown:
        row = {name: FIELDS[name](para, groups.get(para.index, [])) for name in fields}
        rows.append({name: preview(value) if isinstance(value, str) else value for name, value in row.items()})
    out["paragraphs"] = rows
    help = []
    name = shell_path(source)
    # The suggested commands keep what this one was asked for.
    columns = f" --fields {','.join(fields)}" if ",".join(fields) != READ_FIELDS else ""
    if len(chosen) > len(shown):
        rest = (scope or Scope.parse("p0-")).after(shown[-1].index)
        limited = f" --limit {limit}" if args["limit"] != READ_LIMIT else ""
        full = " --full" if args["full"] else ""
        help.append(f"Run `{PROG} read {name} --paragraphs {rest}{limited}{columns}{full}` for the next paragraphs")
        help.append(f"Run `{PROG} extract {name} --out <manuscript.txt>` to work on the whole text in a file")
    if preview.cut:
        help.append(f"Run `{PROG} read {name} --paragraphs <p12>{columns} --full` for a complete paragraph")
    if help:
        out["help"] = help
    return out


# --- locate ------------------------------------------------------------------


def locate(args: dict) -> dict:
    limit = integer(args["limit"], "--limit")
    if any(not query for query in args["query"]):
        raise usage("--query cannot be empty", ["write --query <phrase>"])
    source = source_file(args["file"])
    paragraphs = load(source)
    queries, matches, total = [], [], 0
    for query in args["query"]:
        found = find_occurrences(paragraphs, query)
        total += len(found)
        hit = sorted({index for index, _ in found})
        queries.append({"query": query, "count": len(found), "scope": str(Scope.from_paragraphs(hit)) if hit else ""})
        for index, start in found[:limit]:
            text, end = paragraphs[index].text, start + len(query)
            before, after = text[max(0, start - CONTEXT_CHARS) : start], text[end : end + CONTEXT_CHARS]
            row = {"at": f"{locator(index)}:{start}-{end}", "context": _visible(f"{before}<<{query}>>{after}")}
            matches.append({"query": query, **row} if len(args["query"]) > 1 else row)
    out: dict = {"file": short_path(source), "queries": queries}
    if not total:
        out["matches"] = f"0 matches in {len(paragraphs)} paragraphs"
        out["help"] = [f"Run `{PROG} read {shell_path(source)}` to see the exact wording"]
        return out
    out["matches"] = matches
    if len(matches) < total:
        out["count"] = f"{len(matches)} of {total} matches shown"
        out["help"] = [f"add --limit {max(q['count'] for q in queries)} to list every match"]
    return out


def _visible(text: str) -> str:
    """NUL runs stand for inline objects (images, fields, tabs) in the engine's text."""
    return re.sub(r"\x00+", "⟦obj⟧", text)


# --- extract / diff ----------------------------------------------------------


def extract(args: dict) -> dict:
    source = source_file(args["file"])
    out = Path(args["out"]).expanduser().resolve()
    refuse_shared_paths({"the document": source, "--out": out})
    paragraphs = load(source)
    try:
        text, stats = extract_text(paragraphs, file_sha256(source))
    except ExtractError as exc:
        raise AxiError(
            str(exc), "UNSUPPORTED_DOCUMENT", [f"write findings by hand and run `{PROG} apply` instead"]
        ) from exc
    data = (text + "\n").encode("utf-8")
    document = {
        "file": short_path(source),
        "out": short_path(out),
        "paragraphs": stats["paragraph_count"],
        "protected_objects": stats["objects"],
    }
    if out.is_file() and out.read_bytes() == data:
        return {"result": "already extracted (no-op)", **document}
    refuse_overwrite(out, args["force"])
    save(data, out)
    return {
        "result": "extracted",
        **document,
        "help": [
            "Edit the text file in place. Keep line 1 and every ⟦pN⟧ marker, and do not change what is inside ⟦oN:...⟧",
            f"Run `{PROG} diff {shell_path(source)} --edited {shell_path(out)} --out <findings.jsonl>` after editing",
        ],
    }


def diff(args: dict) -> dict:
    source = source_file(args["file"])
    edited = input_file(
        args["edited"], "edited text", [f"{PROG} extract {shell_path(source)} --out <manuscript.txt>"]
    )
    out = Path(args["out"]).expanduser().resolve()
    refuse_shared_paths({"the document": source, "--edited": edited, "--out": out})
    paragraphs = load(source)
    try:
        text = edited.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise AxiError(f"{short_path(edited)} is not UTF-8 text", "INVALID_TEXT", ["save it as UTF-8"]) from exc
    records, errors, counts = diff_records(paragraphs, file_sha256(source), text, args["split"])
    if errors:
        raise AxiError(
            f"{len(errors)} problem(s) in {short_path(edited)}; no findings were written",
            "INVALID_EDIT",
            ["fix the lines listed in errors, then run the same diff again"],
            errors=errors[:MAX_ERRORS],
        )
    edits = len(records) - 1  # the first record only pins the source
    if not edits:
        return {"result": "0 edits: the text matches the document, so no findings were written (no-op)"}
    data = "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records).encode("utf-8")
    result = f"{edits} edit{'' if edits == 1 else 's'} written"
    if out.is_file() and out.read_bytes() == data:
        result = f"already written (no-op): {result}"
    else:
        refuse_overwrite(out, args["force"])
        save(data, out)
    return {
        "result": result,
        "out": short_path(out),
        "counts": counts,
        "help": [f"Run `{PROG} apply {shell_path(source)} --findings {shell_path(out)} --out <redlined.docx>`"],
    }


# --- apply -------------------------------------------------------------------


def apply(args: dict) -> dict:
    source = source_file(args["file"])
    findings = input_file(
        args["findings"], "findings file", [f"{PROG} diff {shell_path(source)} --edited <manuscript.txt> --out <findings.jsonl>"]
    )
    out = Path(args["out"]).expanduser().resolve()
    if out.suffix.lower() != ".docx":
        raise usage(f"--out {args['out']} must end in .docx", ["write --out <redlined.docx>"])
    report_path = out.with_suffix(".result.json")
    refuse_shared_paths({"the document": source, "--findings": findings, "--out": out, "the report": report_path})
    date = _date(args["date"])

    done = _finished_report(report_path, out, source, findings, args)
    if done is not None:
        return _summary(done, out, report_path, args["full"], prefix="already applied (no-op): ")
    refuse_overwrite(out, args["force"])
    refuse_overwrite(report_path, args["force"])

    try:
        result = redline(
            source,
            findings,
            author=args["author"],
            date=date or datetime.now(UTC).strftime(DATE_FORMAT),
            split=args["split"],
        )
    except PackageError as exc:
        raise unreadable(source, exc) from exc
    except UnicodeDecodeError as exc:
        raise AxiError(f"{short_path(findings)} is not UTF-8 text", "INVALID_TEXT", ["save it as UTF-8"]) from exc
    except SourceMismatch as exc:
        raise AxiError(
            f"the findings were made for another version of {source.name}",
            "SOURCE_CHANGED",
            [f"{PROG} extract {shell_path(source)} --out <manuscript.txt>, then redo the edit and the diff"],
        ) from exc

    report = result.report
    if result.data is None:
        failed = [name for name, passed in report["verification"].items() if not passed]
        report["notes"].append("verification failed: no .docx was written")
        save(_json(report), report_path)
        raise AxiError(
            f"verification failed ({', '.join(failed)}); no .docx was written",
            "VERIFICATION_FAILED",
            [f"read notes in {short_path(report_path)}", "split the findings file and apply the halves to find the record"],
            report=short_path(report_path),
        )
    if not report["counts"]["applied"]:
        return _nothing_applied(report, findings, args["full"])
    report["out"] = str(out)
    save(result.data, out)
    save(_json(report), report_path)
    return _summary(report, out, report_path, args["full"])


def _nothing_applied(report: dict, findings: Path, full: bool) -> dict:
    """A copy without a single change would pass for a finished redline, so none is written."""
    counts = report["counts"]
    if counts["records"] and set(counts["by_reason"]) == {"no_change"}:
        return {
            "result": f"0 of {counts['records']} records change the text, so no .docx was written (no-op)",
            "source": short_path(Path(report["source"])),
        }
    if not counts["records"]:
        raise AxiError(
            f"{short_path(findings)} holds no edits; no .docx was written",
            "NOTHING_APPLIED",
            ['write one JSON object per line, e.g. {"old_text":"The results shows","new_text":"The results show"}'],
        )
    fields, help = _skipped(report, full)
    if report["notes"]:
        fields["notes"] = report["notes"]
    raise AxiError(
        f"0 of {counts['records']} records applied; no .docx was written", "NOTHING_APPLIED", help, **fields
    )


def _json(report: dict) -> bytes:
    # A lone surrogate from the findings (json.loads accepts one) goes back
    # to its JSON escape.
    return (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8", "backslashreplace")


def _date(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        raise usage(f"--date {value!r} is not an ISO 8601 timestamp", ["write --date 2026-08-17T00:00:00Z"]) from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime(DATE_FORMAT)


def _finished_report(report_path: Path, out: Path, source: Path, findings: Path, args: dict) -> dict | None:
    """The report of an earlier identical run, if its output is still what that run wrote."""
    if not (out.is_file() and report_path.is_file()):
        return None
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        same = (
            report["source_sha256"] == file_sha256(source)
            and report["findings_sha256"] == file_sha256(findings)
            and report["out_sha256"] == file_sha256(out)
            and report["author"] == args["author"]
            and report["split"] == args["split"]
            and (args["date"] is None or report["date"] == _date(args["date"]))
        )
    except (ValueError, KeyError, TypeError):
        return None
    return report if same else None


def _summary(report: dict, out: Path, report_path: Path, full: bool, prefix: str = "") -> dict:
    counts, checks = report["counts"], report["verification"]
    result = f"{prefix}{counts['applied']} of {counts['records']} records applied, {counts['skipped']} skipped"
    document: dict = {
        "result": result,
        "out": short_path(out),
        "report": short_path(report_path),
        "author": report["author"],
        "verification": f"{sum(checks.values())}/{len(checks)} checks passed",
    }
    fields, help = _skipped(report, full)
    document.update(fields)
    if report["notes"]:
        document["notes"] = report["notes"]
    if help:
        document["help"] = help
    return document


def _skipped(report: dict, full: bool) -> tuple[dict, list[str]]:
    """The skipped records as output fields, and how to fix them."""
    skipped = [record for record in report["records"] if record["status"] == "skipped"]
    if not skipped:
        return {}, []
    reasons = report["counts"]["by_reason"]
    preview = Preview(full, 120)
    rows = []
    for record in skipped if full else skipped[:MAX_SKIPPED]:
        row = {
            "record": record["index"],
            "reason": record["reason"],
            "target": preview(_visible(record.get("old_text") or record.get("paragraph") or "")),
            "at": _places(record),
        }
        if full:
            row["detail"] = record.get("detail") or ""
        rows.append(row)
    help = [HOW_TO_FIX[reason] for reason in reasons if reason in HOW_TO_FIX]
    if "invalid_record" in reasons:
        help.append(_invalid_lines(skipped, preview))
    if not full:
        help.append(f"add --full to list every skipped record with its detail ({len(skipped)} in all)")
    return {"skipped_by_reason": reasons, "skipped": rows}, help


def _invalid_lines(skipped: list[dict], preview: Preview) -> str:
    faults = []
    for record in skipped:
        if record["reason"] == "invalid_record":
            detail = record.get("detail") or ""
            faults.append(preview(detail if detail.startswith("line ") else f"record {record['index']}: {detail}"))
    shown = faults if preview.limit is None else faults[:MAX_PLACES]
    more = f"; +{len(faults) - len(shown)} more" if len(faults) > len(shown) else ""
    return f"invalid_record: correct the findings file at {'; '.join(shown)}{more}"


def _places(record: dict) -> str:
    places = [entry["locator"] for entry in record.get("occurrences", [])]
    more = f" +{len(places) - MAX_PLACES} more" if len(places) > MAX_PLACES else ""
    return " ".join(places[:MAX_PLACES]) + more


HOW_TO_FIX = {
    "ambiguous": "ambiguous: lengthen old_text, add a scope such as p12, or set replace_all to true",
    "conflict": "conflict: merge the overlapping edits into one record",
    "crosses_paragraph": f"crosses_paragraph: edit across paragraphs with `{PROG} extract` and `{PROG} diff`",
    "not_found": f"not_found: copy the exact wording from `{PROG} locate <file.docx> --query <phrase>`",
    "spans_inline_object": "spans_inline_object: keep old_text on one side of the tab, image, field or note mark",
    "locked_object": "locked_object: change this place in Word by hand",
    "unsplittable_container": "unsplittable_container: change this place in Word by hand",
    "unsupported_structure": "unsupported_structure: change this place in Word by hand",
}


# --- declarations ------------------------------------------------------------

_FILE_HINTS = {name: "pass the document as the first argument, without a flag" for name in ("--docx", "--file", "--input")}
_OUT_HINTS = {**_FILE_HINTS, "--output": "use --out", "-o": "use --out"}
_EDIT_HINTS = {**_OUT_HINTS, "--lang": "use --split word, --split char or --split cjk"}
_FULL = Flag("--full", "do not cut long text")
_SPLIT = Flag(
    "--split",
    "unit of a marked change; cjk is char for records with Chinese, Japanese or Korean text and word for the rest",
    "<unit>",
    "word",
    choices=SPLIT_MODES,
)

COMMANDS = (
    Command(
        "read",
        "Show the numbered paragraphs of a document, with every tracked change accepted",
        read,
        "<file.docx>",
        (
            Flag("--paragraphs", "only these paragraphs, e.g. p12, p10-20, p3,p10-12 or p120-", "<scope>", shown="all"),
            Flag("--limit", "most paragraphs to show", "<n>", READ_LIMIT),
            Flag("--fields", f"columns to show, from {'/'.join(FIELDS)}", "<list>", READ_FIELDS),
            _FULL,
        ),
        ("read paper.docx", "read paper.docx --paragraphs p10-20 --full", "read paper.docx --fields p,in,text"),
        hints=_FILE_HINTS,
    ),
    Command(
        "locate",
        "Find where a phrase occurs, as paragraph and character positions",
        locate,
        "<file.docx>",
        (
            Flag("--query", "exact phrase to find", "<phrase>", required=True, repeat=True),
            Flag("--limit", "most matches to list per phrase", "<n>", "20"),
        ),
        ("locate paper.docx --query FDG-PET", "locate paper.docx --query MRI --query CT --limit 5"),
        hints=_FILE_HINTS,
    ),
    Command(
        "extract",
        "Write the document as an editable text file, one marked paragraph per line",
        extract,
        "<file.docx>",
        (
            Flag("--out", "text file to write", "<file.txt>", required=True),
            Flag("--force", "replace --out if it exists"),
        ),
        ("extract paper.docx --out paper.txt", "extract paper.docx --out paper.txt --force"),
        hints=_OUT_HINTS,
    ),
    Command(
        "diff",
        "Turn an edited extract into a findings file",
        diff,
        "<file.docx>",
        (
            Flag("--edited", "the edited extract", "<file.txt>", required=True),
            Flag("--out", "findings JSONL to write", "<findings.jsonl>", required=True),
            _SPLIT,
            Flag("--force", "replace --out if it exists"),
        ),
        ("diff paper.docx --edited paper.txt --out findings.jsonl",
         "diff paper.docx --edited paper.txt --out findings.jsonl --split cjk --force"),
        hints=_EDIT_HINTS,
    ),
    Command(
        "apply",
        "Write a copy of the document with the findings as Word tracked changes",
        apply,
        "<file.docx>",
        (
            Flag("--findings", "findings JSONL", "<findings.jsonl>", required=True),
            Flag("--out", "document to write; the report goes next to it as .result.json", "<file.docx>", required=True),
            Flag("--author", "name shown on the tracked changes", "<name>", "AI"),
            _SPLIT,
            Flag("--date", "timestamp of the changes", "<iso8601>", shown="now"),
            Flag("--force", "replace --out and its report if they exist"),
            Flag("--full", "show every skipped record uncut, with its detail"),
        ),
        ("apply paper.docx --findings findings.jsonl --out paper_redlined.docx",
         "apply paper.docx --findings findings.jsonl --out paper_redlined.docx --author Claude --force"),
        (
            "One JSON object per line: old_text (must occur once), new_text, and optionally replace_all, scope (p10-12), split (word or char, overrides --split)",
            "<sup>, <sub> and <plain> in new_text set superscript, subscript and normal text",
            "The input document is never modified, and nothing is written unless all 7 checks pass",
            "Skipped records do not fail the run unless none could be applied: result and skipped say what was left out",
        ),
        hints=_EDIT_HINTS,
    ),
)
