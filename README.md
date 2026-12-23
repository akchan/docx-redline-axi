# docx-redline-axi

An [AXI](https://axi.md) (Agent eXperience Interface) CLI that writes an agent's edits into a Word document as tracked changes.

The agent supplies pairs of old and new text, or edits a plain-text extract of the document. The tool writes a copy of the `.docx` in which only the words that changed are marked. Chinese, Japanese and Korean text is marked by character. The source file is never modified, and no copy is written unless it passes seven checks.

```
$ docx-redline-axi apply paper.docx --findings findings.jsonl --out paper_redlined.docx
result: "1 of 2 records applied, 1 skipped"
out: paper_redlined.docx
report: paper_redlined.result.json
author: AI
verification: 7/7 checks passed
skipped_by_reason:
  ambiguous: 1
skipped[1]{record,reason,target,at}:
  1,ambiguous,the,"p0:5-8 p1:66-69 p2:34-37"
help[2]: "ambiguous: lengthen old_text, add a scope such as p12, or set replace_all to true",add --full to list every skipped record with its detail (1 in all)
```

## Install

Python 3.11 or newer. The only dependency is `lxml`.

```sh
uvx docx-redline-axi              # run without installing
uv tool install docx-redline-axi  # or: pipx install docx-redline-axi
```

## Use it from an agent

Either of these is enough.

Session hook: `docx-redline-axi setup hooks` makes Claude Code, Codex and OpenCode start each session with a short list of the `.docx` files in the working folder. In a folder without any it prints nothing. `setup status` shows what is installed and `setup remove` takes it out. Nothing is installed until you run `setup hooks`.

Skill: this loads only when a task calls for it and needs no global install.

```sh
npx skills add akchan/docx-redline-axi --skill docx-redline-axi
```

## Two ways to edit

Write the corrections as [findings](https://github.com/akchan/docx-redline-axi/blob/main/docs/findings.md), one JSON object per line, when there is a list of them.

```jsonl
{"old_text":"The results shows","new_text":"The results show"}
{"old_text":"MRI検査","new_text":"MRI 検査","replace_all":true}
```

Edit the text when paragraphs are rewritten, split, joined, moved or deleted. `diff` turns the edit into findings.

```sh
docx-redline-axi extract paper.docx --out paper.txt
# edit paper.txt
docx-redline-axi diff paper.docx --edited paper.txt --out findings.jsonl
docx-redline-axi apply paper.docx --findings findings.jsonl --out paper_redlined.docx
```

Citations, images, tabs and other inline objects appear in the extract as tokens such as `⟦o3:[1,2]⟧`. They can be moved or deleted whole. Changing the text inside a token is an error.

## Word or character

Changes are marked by whole words. In Chinese, Japanese and Korean text, each character counts as a word. `--split cjk` compares records that contain such text character by character throughout, including the Latin words and numbers in them, and `--split char` does so for every record. `diff` and `apply` both take the flag; records written by `diff` keep the unit chosen there. A `split` key on a [finding](https://github.com/akchan/docx-redline-axi/blob/main/docs/findings.md) overrides it for that record.

## Commands

| Command | What it does |
| --- | --- |
| (none) | Lists the 10 newest `.docx` files here with their paragraph and tracked-change counts. `home --all` lists every one |
| `read <file>` | Numbered paragraphs, with tracked changes accepted |
| `locate <file> --query <phrase>` | Where a phrase occurs |
| `extract <file> --out <txt>` | Editable text, one marked paragraph per line |
| `diff <file> --edited <txt> --out <jsonl>` | Findings from an edited extract |
| `apply <file> --findings <jsonl> --out <docx>` | The redlined copy and a JSON report |
| `setup hooks`, `setup status`, `setup remove` | Session hooks |

`<command> --help` lists flags, defaults and examples.

Output is [TOON](https://toonformat.dev) on stdout, errors included. The exit code is 0 for success (and for no-ops), 1 for an error and 2 for a wrong command line. `apply` exits 0 when it skipped only some of the records, so read `result`. When it could apply none, it exits 1 and writes nothing. When the text already reads as every record asks, it writes nothing and exits 0. Existing files are replaced only with `--force`. Repeating an identical `apply` is a no-op.

## The seven checks

`apply` compares the finished document with the source in memory before writing it.

| Check | Passes when |
| --- | --- |
| `matches_intent` | Accepting every change gives the text the findings asked for |
| `reversible` | Rejecting this author's changes gives the source text back |
| `insertions_independent` | Each insertion survives if every other change is rejected |
| `other_revisions_preserved` | Other reviewers' tracked changes are intact |
| `revisions_wellformed` | The run added no malformed revision markup |
| `media_preserved` | The package holds the same parts as before |
| `source_unchanged` | The source file on disk did not change during the run |

## Limits

It edits paragraphs in the document body, table cells and text boxes. Headers, footers, footnotes and comments are left as they are. Paragraphs can be split, joined, moved and deleted in the body and in table cells, but not in text boxes. Formatting changes such as bold or styles are not supported.

It runs locally and makes no network requests.

## Develop

```sh
uv sync
uv run pytest
uv run ruff check .
uv run python scripts/build_skill.py   # after changing a command's description
```

MIT license.
