"""extract -> edit -> diff -> apply, and the paragraph-level records behind it.

Each test edits an extract the way a person (or Claude) would, runs ``diff``
and ``apply``, and then checks the output twice: accepting every revision
must give the edited text, and rejecting ours must give the source back.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from lxml import etree as ET

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path(__file__).parent / "engine_cli.py"

from docx_redline_axi.engine.checks import accepted_paragraphs, reject

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
AUTHOR = "Claude Test"
DATE = "2026-01-01T00:00:00Z"


def r(text: str, rpr: str = "") -> str:
    rpr = f"<w:rPr>{rpr}</w:rPr>" if rpr else ""
    return f'<w:r>{rpr}<w:t xml:space="preserve">{text}</w:t></w:r>'


def cite(label: str) -> str:
    """An EndNote-style complex field whose result is ``label``."""
    return (
        '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
        '<w:r><w:instrText xml:space="preserve"> ADDIN EN.CITE </w:instrText></w:r>'
        '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
        f'<w:r><w:t>{label}</w:t></w:r>'
        '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
    )


def p(*runs: str, ppr: str = "") -> str:
    return f"<w:p>{ppr}{''.join(runs)}</w:p>"


def build(path: Path, body: str) -> Path:
    files = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>"
        ),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>"
        ),
        "word/document.xml": (
            f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{W}"><w:body>{body}<w:sectPr/></w:body></w:document>'
        ),
    }
    with zipfile.ZipFile(path, "w") as package:
        for name, data in files.items():
            package.writestr(name, data)
    return path


def run(*args) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], text=True, capture_output=True)


def document(path: Path):
    with zipfile.ZipFile(path) as package:
        return ET.fromstring(package.read("word/document.xml"))


def accepted_text(root) -> list[str]:
    """Paragraph texts with every revision accepted and deleted marks joined."""
    out, pending = [], ""
    for text, deleted in accepted_paragraphs(root):
        pending += text.replace("\x00", "")
        if deleted:
            continue
        out.append(pending)
        pending = ""
    if pending:
        out.append(pending)
    return out


def rejected_text(root) -> list[str]:
    """Paragraph texts with every revision by AUTHOR rejected."""
    joined = set()
    for index, para in enumerate(root.iter(f"{{{W}}}p")):
        rpr = para.find(f"{{{W}}}pPr/{{{W}}}rPr")
        if rpr is not None and any(n.get(f"{{{W}}}author") == AUTHOR for n in rpr.findall(f"{{{W}}}ins")):
            joined.add(index)
    back = reject(root, lambda e: e.get(f"{{{W}}}author") == AUTHOR)
    out, pending = [], ""
    for index, para in enumerate(back.iter(f"{{{W}}}p")):
        pending += "".join(t.text or "" for t in para.iter(f"{{{W}}}t"))
        if index in joined:
            continue
        out.append(pending)
        pending = ""
    return out


def roundtrip(tmp_path: Path, body: str, edit, split: str = "word"):
    """Extract, apply ``edit`` to the extract text, diff and apply.  Returns (report, out root, source root)."""
    source = build(tmp_path / "source.docx", body)
    extract = tmp_path / "manuscript.txt"
    done = run("extract", "--docx", source, "--out", extract)
    assert done.returncode == 0, done.stderr
    edited = tmp_path / "edited.txt"
    edited.write_text(edit(extract.read_text(encoding="utf-8")), encoding="utf-8")
    findings = tmp_path / "findings.jsonl"
    done = run("diff", "--docx", source, "--edited", edited, "--out", findings, "--split", split)
    assert done.returncode == 0, done.stdout + done.stderr
    out = tmp_path / "out.docx"
    done = run("--docx", source, "--findings", findings, "--out", out, "--author", AUTHOR,
               "--date", DATE)
    report = json.loads(out.with_suffix(".result.json").read_text(encoding="utf-8"))
    assert done.returncode == 0, json.dumps(report, ensure_ascii=False, indent=1)
    assert all(report["verification"].values()), report["verification"]
    return report, document(out), document(source)


BODY = "".join(
    [
        p(r("Liver MRI shows the lesion clearly "), cite("[1,2]"), r(".")),
        p(r("Second paragraph stays.")),
        p(r("Third paragraph. It has two sentences.")),
        p(r("吾輩は猫である。名前はまだ無い。")),
    ]
)


def test_extract_marks_paragraphs_and_protects_fields(tmp_path: Path):
    source = build(tmp_path / "s.docx", BODY)
    out = tmp_path / "x.txt"
    assert run("extract", "--docx", source, "--out", out).returncode == 0
    lines = [line for line in out.read_text(encoding="utf-8").split("\n") if line]
    assert re.match(r"⟦docx-redline sha256=[0-9a-f]{64}⟧", lines[0])
    assert lines[1] == "⟦p0⟧ Liver MRI shows the lesion clearly ⟦o1:[1,2]⟧."
    assert lines[4] == "⟦p3⟧ 吾輩は猫である。名前はまだ無い。"


def test_word_level_edit_in_english(tmp_path: Path):
    report, out, source = roundtrip(tmp_path, BODY, lambda t: t.replace("shows", "demonstrates"))
    rewrite = [rec for rec in report["records"] if rec.get("op") == "rewrite"][0]
    assert rewrite["split"] == "word"
    assert [(h["delete"], h["insert"]) for h in rewrite["hunks"]] == [("shows", "demonstrates")]
    assert accepted_text(out)[0] == "Liver MRI demonstrates the lesion clearly [1,2]."
    assert rejected_text(out) == rejected_text(source)


def test_character_level_edit_in_japanese(tmp_path: Path):
    report, out, _ = roundtrip(tmp_path, BODY, lambda t: t.replace("無い", "ない"), split="cjk")
    rewrite = [rec for rec in report["records"] if rec.get("op") == "rewrite"][0]
    assert rewrite["split"] == "char"
    assert [(h["delete"], h["insert"]) for h in rewrite["hunks"]] == [("無", "な")]
    assert accepted_text(out)[3] == "吾輩は猫である。名前はまだない。"


def test_split_insert_join_delete_and_move(tmp_path: Path):
    def edit(text: str) -> str:
        text = text.replace("Third paragraph. It has", "Third paragraph.\nIt has")  # split
        text = text.replace("⟦p1⟧ Second paragraph stays.", "⟦p1⟧ Second paragraph stays.\nA new paragraph.")
        text = text.replace("⟦p3⟧ 吾輩は猫である。名前はまだ無い。", "")  # delete
        # move p0 after p1 and its new paragraph
        first = next(line for line in text.split("\n") if line.startswith("⟦p0⟧"))
        text = text.replace(first, "")
        return text.replace("A new paragraph.", "A new paragraph.\n" + first)

    report, out, source = roundtrip(tmp_path, BODY, edit)
    ops = sorted(rec["op"] for rec in report["records"] if rec["status"] == "applied")
    # p0 and p1 swap places; either one may be recorded as the move.
    assert ops.count("move") == 1 and ops.count("delete") == 1 and "rewrite" in ops
    assert accepted_text(out) == [
        "Second paragraph stays.",
        "A new paragraph.",
        "Liver MRI shows the lesion clearly [1,2].",
        "Third paragraph.",
        "It has two sentences.",
    ]
    assert rejected_text(out) == rejected_text(source)


def test_join_two_paragraphs(tmp_path: Path):
    def edit(text: str) -> str:
        return text.replace("Second paragraph stays.\n\n⟦p2⟧", "Second paragraph stays. ⟦p2⟧")

    report, out, source = roundtrip(tmp_path, BODY, edit)
    assert accepted_text(out)[1] == "Second paragraph stays. Third paragraph. It has two sentences."
    assert rejected_text(out) == rejected_text(source)


def test_citation_moves_to_another_paragraph(tmp_path: Path):
    def edit(text: str) -> str:
        text = text.replace(" ⟦o1:[1,2]⟧.", ".")
        return text.replace("Second paragraph stays.", "Second paragraph stays ⟦o1:[1,2]⟧.")

    report, out, source = roundtrip(tmp_path, BODY, edit)
    assert accepted_text(out)[:2] == ["Liver MRI shows the lesion clearly.", "Second paragraph stays [1,2]."]
    # The copied citation is still a complete field.
    second = list(out.iter(f"{{{W}}}p"))[1]
    kinds = [n.get(f"{{{W}}}fldCharType") for n in second.iter(f"{{{W}}}fldChar")]
    assert kinds == ["begin", "separate", "end"]
    assert rejected_text(out) == rejected_text(source)


def test_edited_citation_label_is_refused(tmp_path: Path):
    source = build(tmp_path / "s.docx", BODY)
    extract = tmp_path / "x.txt"
    run("extract", "--docx", source, "--out", extract)
    edited = tmp_path / "e.txt"
    edited.write_text(extract.read_text(encoding="utf-8").replace("[1,2]⟧", "[1-3]⟧"), encoding="utf-8")
    done = run("diff", "--docx", source, "--edited", edited, "--out", tmp_path / "f.jsonl")
    assert done.returncode == 1
    assert "cannot be edited" in done.stdout


def test_findings_for_another_version_are_refused(tmp_path: Path):
    source = build(tmp_path / "s.docx", BODY)
    findings = tmp_path / "f.jsonl"
    findings.write_text(json.dumps({"op": "require_source", "sha256": "0" * 64}) + "\n", encoding="utf-8")
    done = run("--docx", source, "--findings", findings, "--out", tmp_path / "o.docx")
    assert done.returncode == 1
    assert "another version" in done.stdout


#: A record that applies, for tests about a skipped one: with nothing applied there is no report.
APPLIES = json.dumps({"old_text": "After.", "new_text": "Afterwards."}) + "\n"

LATIN = ("shows", "demonstrates")
MIXED = ("MRI検査", "MRA検査")


@pytest.mark.parametrize(
    "option, key, edit, unit, deleted",
    [
        (None, None, LATIN, "word", ["shows"]),
        (None, None, MIXED, "word", ["MRI"]),
        ("cjk", None, LATIN, "word", ["shows"]),
        ("cjk", None, MIXED, "char", ["I"]),
        ("char", None, LATIN, "char", ["", "how"]),
        (None, "char", MIXED, "char", ["I"]),
        ("char", "word", MIXED, "word", ["MRI"]),
    ],
)
def test_split_sets_the_unit_of_a_change(tmp_path: Path, option, key, edit, unit, deleted):
    source = build(tmp_path / "s.docx", BODY + p(r("肝臓のMRI検査を行った。")))
    findings = tmp_path / "f.jsonl"
    record = {"old_text": edit[0], "new_text": edit[1]} | ({"split": key} if key else {})
    findings.write_text(json.dumps(record) + "\n", encoding="utf-8")
    out = tmp_path / "o.docx"
    flags = ["--split", option] if option else []
    assert run("--docx", source, "--findings", findings, "--out", out, *flags).returncode == 0
    report = json.loads(out.with_suffix(".result.json").read_text(encoding="utf-8"))
    assert all(report["verification"].values())
    assert report["split"] == (option or "word")
    assert report["records"][0]["split"] == unit
    assert [hunk["delete"] for hunk in report["records"][0]["hunks"]] == deleted


@pytest.mark.parametrize("split, deleted", [("word", "MRI"), ("cjk", "I")])
def test_apply_keeps_the_unit_diff_chose(tmp_path: Path, split: str, deleted: str):
    report, _, _ = roundtrip(tmp_path, p(r("肝臓のMRI検査を行った。")), lambda t: t.replace("MRI", "MRA"), split=split)
    rewrite = [rec for rec in report["records"] if rec.get("op") == "rewrite"][0]
    assert [hunk["delete"] for hunk in rewrite["hunks"]] == [deleted]


def test_split_must_be_word_or_char(tmp_path: Path):
    source = build(tmp_path / "s.docx", BODY + p(r("After.")))
    findings = tmp_path / "f.jsonl"
    findings.write_text(json.dumps({"old_text": "shows", "new_text": "x", "split": "cjk"}) + "\n" + APPLIES, encoding="utf-8")
    out = tmp_path / "o.docx"
    run("--docx", source, "--findings", findings, "--out", out)
    report = json.loads(out.with_suffix(".result.json").read_text(encoding="utf-8"))
    assert report["records"][0]["reason"] == "invalid_record"


def test_deleting_a_bibliography_slice_is_refused(tmp_path: Path):
    body = (
        p('<w:r><w:fldChar w:fldCharType="begin"/></w:r>',
          '<w:r><w:instrText> ADDIN EN.REFLIST </w:instrText></w:r>',
          '<w:r><w:fldChar w:fldCharType="separate"/></w:r>', r("1. Smith J."))
        + p(r("2. Doe A."), '<w:r><w:fldChar w:fldCharType="end"/></w:r>')
        + p(r("After."))
    )
    source = build(tmp_path / "s.docx", body)
    findings = tmp_path / "f.jsonl"
    findings.write_text(json.dumps({"op": "delete", "paragraph": "p1"}) + "\n" + APPLIES, encoding="utf-8")
    out = tmp_path / "o.docx"
    run("--docx", source, "--findings", findings, "--out", out)
    report = json.loads(out.with_suffix(".result.json").read_text(encoding="utf-8"))
    assert report["records"][0]["reason"] == "locked_object"


FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize("name", ["en-plain-annotated.docx", "ja-plain-annotated.docx"])
def test_word_made_fixture_roundtrip(tmp_path: Path, name: str):
    """Move, split and rewrite in a Word-made file with another reviewer's revisions."""
    source = tmp_path / "source.docx"
    source.write_bytes((FIXTURES / name).read_bytes())
    extract = tmp_path / "x.txt"
    assert run("extract", "--docx", source, "--out", extract).returncode == 0
    lines = extract.read_text(encoding="utf-8").split("\n")
    marked = [i for i, line in enumerate(lines) if line.startswith("⟦p")]
    # Move the last paragraph to just after the heading and split the second one.
    last = lines[marked[-1]]
    lines[marked[-1]] = ""
    lines.insert(marked[0] + 1, last)
    second = lines[marked[1] + 1]
    cut = len(second) // 2
    lines[marked[1] + 1] = second[:cut] + "\n" + second[cut:]
    edited = tmp_path / "e.txt"
    edited.write_text("\n".join(lines), encoding="utf-8")
    findings = tmp_path / "f.jsonl"
    done = run("diff", "--docx", source, "--edited", edited, "--out", findings)
    assert done.returncode == 0, done.stdout
    out = tmp_path / "o.docx"
    done = run("--docx", source, "--findings", findings, "--out", out, "--author", AUTHOR)
    report = json.loads(out.with_suffix(".result.json").read_text(encoding="utf-8"))
    assert done.returncode == 0, json.dumps(report, ensure_ascii=False, indent=1)
    assert rejected_text(document(out)) == rejected_text(document(source))
