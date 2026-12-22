---
name: docx-redline-axi
description: Edit, proofread or revise a Word manuscript (.docx) as tracked changes. Use when the user wants edits returned as a redline, asks to apply a list of corrections to a .docx, or says 変更履歴で直して / Wordに変更履歴で反映して. Does not decide what to correct, and does not handle comments, headers, footers or footnotes.
---

# docx-redline-axi

Run every command as `uvx docx-redline-axi ...`, or as `docx-redline-axi ...` if it is installed. It needs Python 3.11 or newer.
Output is TOON on stdout. Exit codes: 0 success, 1 error, 2 wrong command line. The source .docx is never modified.

## Choose a way in

**A list of corrections**: write one JSON object per line, then apply it.

```sh
uvx docx-redline-axi apply paper.docx --findings findings.jsonl --out paper_redlined.docx --author "<name>"
```

```jsonl
{"old_text":"The results shows","new_text":"The results show"}
{"old_text":"MRI検査","new_text":"MRI 検査","replace_all":true}
{"old_text":"18F-FDG","new_text":"<sup>18</sup>F-FDG","scope":"p12"}
```

- `old_text` must match the text exactly, stay inside one paragraph and occur once. Otherwise lengthen it, narrow it with `scope` (`p12`, `p10-12`, `p3,p10-12`, `p120-`) or set `replace_all`.
- An empty `new_text` deletes. `<sup>`, `<sub>` and `<plain>` set the vertical position; untagged text keeps what it had.
- Keep `old_text` short: only the words around the change.
- Changes are marked by whole words, and by character in Chinese, Japanese and Korean text. Add `--split cjk` to mark single characters of Latin words and numbers inside such text too. With `diff`, give the flag to `diff`, not to `apply`.

**Free editing**, including splitting, joining, moving and deleting paragraphs: edit the text, then let `diff` write the findings.

```sh
uvx docx-redline-axi extract paper.docx --out paper.txt
# edit paper.txt in place
uvx docx-redline-axi diff paper.docx --edited paper.txt --out findings.jsonl
uvx docx-redline-axi apply paper.docx --findings findings.jsonl --out paper_redlined.docx --author "<name>"
```

- Keep line 1 and every `⟦pN⟧` marker. `⟦o3:[1,2]⟧` is a protected object such as a citation: move or delete it whole, never edit inside.
- A line break splits a paragraph. Moving a `⟦pN⟧` to the end of the line before joins the two. Removing a line deletes the paragraph.
- If the document changes after `extract`, start again from `extract`.

## Read the result

- Tell the user how many records were applied and which were skipped, with the reasons. A run that skipped some records still exits 0. If none could be applied, it exits 1 and writes no .docx.
- Fix `ambiguous`, `not_found` and `conflict` in the findings and rerun with `--force`.
- `locked_object`, `unsplittable_container` and `unsupported_structure` have to be changed in Word by hand.

## Commands

- `home [flags]`: List the .docx files of the working folder; the same as running without a command
- `context`: Print the short listing the session hook shows; prints nothing where there is no .docx
- `read <file.docx> [flags]`: Show the numbered paragraphs of a document, with every tracked change accepted
- `locate <file.docx> --query <phrase> [flags]`: Find where a phrase occurs, as paragraph and character positions
- `extract <file.docx> --out <file.txt> [flags]`: Write the document as an editable text file, one marked paragraph per line
- `diff <file.docx> --edited <file.txt> --out <findings.jsonl> [flags]`: Turn an edited extract into a findings file
- `apply <file.docx> --findings <findings.jsonl> --out <file.docx> [flags]`: Write a copy of the document with the findings as Word tracked changes
- `setup hooks [flags]`: Show the .docx files of the working folder at the start of each agent session
- `setup status [flags]`: Report whether the session hooks are installed, stale or missing
- `setup remove [flags]`: Remove the session hooks this tool installed

`<command> --help` lists flags, defaults and examples.
