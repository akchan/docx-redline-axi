"""The text of skills/docx-redline-axi/SKILL.md, built from the CLI's own declarations.

``scripts/build_skill.py`` writes it, and its ``--check`` mode fails in CI when
the committed file is stale.
"""

from __future__ import annotations

from .argspec import PROG

FRONT = f"""---
name: {PROG}
description: Edit, proofread or revise a Word manuscript (.docx) as tracked changes. Use when the user wants edits returned as a redline, asks to apply a list of corrections to a .docx, or says 変更履歴で直して / Wordに変更履歴で反映して. Does not decide what to correct, and does not handle comments, headers, footers or footnotes.
---
"""

GUIDE = """
Run every command as `uvx {prog} ...`, or as `{prog} ...` if it is installed. It needs Python 3.11 or newer.
Output is TOON on stdout. Exit codes: 0 success, 1 error, 2 wrong command line. The source .docx is never modified.

## Choose a way in

**A list of corrections**: write one JSON object per line, then apply it.

```sh
uvx {prog} apply paper.docx --findings findings.jsonl --out paper_redlined.docx --author "<name>"
```

```jsonl
{{"old_text":"The results shows","new_text":"The results show"}}
{{"old_text":"MRI検査","new_text":"MRI 検査","replace_all":true}}
{{"old_text":"18F-FDG","new_text":"<sup>18</sup>F-FDG","scope":"p12"}}
```

- `old_text` must match the text exactly, stay inside one paragraph and occur once. Otherwise lengthen it, narrow it with `scope` (`p12`, `p10-12`, `p3,p10-12`, `p120-`) or set `replace_all`.
- An empty `new_text` deletes. `<sup>`, `<sub>` and `<plain>` set the vertical position; untagged text keeps what it had.
- Keep `old_text` short: only the words around the change.
- Changes are marked by whole words, and by character in Chinese, Japanese and Korean text. Add `--split cjk` to mark single characters of Latin words and numbers inside such text too. With `diff`, give the flag to `diff`, not to `apply`.

**Free editing**, including splitting, joining, moving and deleting paragraphs: edit the text, then let `diff` write the findings.

```sh
uvx {prog} extract paper.docx --out paper.txt
# edit paper.txt in place
uvx {prog} diff paper.docx --edited paper.txt --out findings.jsonl
uvx {prog} apply paper.docx --findings findings.jsonl --out paper_redlined.docx --author "<name>"
```

- Keep line 1 and every `⟦pN⟧` marker. `⟦o3:[1,2]⟧` is a protected object such as a citation: move or delete it whole, never edit inside.
- A line break splits a paragraph. Moving a `⟦pN⟧` to the end of the line before joins the two. Removing a line deletes the paragraph.
- If the document changes after `extract`, start again from `extract`.

## Read the result

- Tell the user how many records were applied and which were skipped, with the reasons. A run that skipped some records still exits 0. If none could be applied, it exits 1 and writes no .docx.
- Fix `ambiguous`, `not_found` and `conflict` in the findings and rerun with `--force`.
- `locked_object`, `unsplittable_container` and `unsupported_structure` have to be changed in Word by hand.

## Commands
"""


def render() -> str:
    from .cli import commands

    rows = "\n".join(f"- `{c.usage().removeprefix(PROG + ' ')}`: {c.summary}" for c in commands().values())
    return f"{FRONT}\n# {PROG}\n{GUIDE.format(prog=PROG)}\n{rows}\n\n`<command> --help` lists flags, defaults and examples.\n"
