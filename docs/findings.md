# Findings format

A findings file is UTF-8 JSON Lines: one object per line. Blank lines and lines starting with `#` are ignored. Paragraph numbers start at 0 and are the ones `read`, `locate` and `extract` show. They always refer to the source document.

## Text records

| Key | Meaning |
| --- | --- |
| `old_text` | Required. Matched exactly against the text with all tracked changes accepted. Must stay inside one paragraph and occur once within `scope` |
| `new_text` | Required. An empty string deletes. `<sup>`, `<sub>` and `<plain>` set the vertical position, and untagged text keeps what it had |
| `replace_all` | `true` applies the record to every match |
| `scope` | Paragraphs to look in: `p12`, `p10-12`, `p3,p10-12` or `p120-` (to the end) |
| `split` | `word` or `char`: the unit of a marked change. Overrides `--split` for this record |

Any other key is ignored and named in `notes`, so a misspelled key is visible.

## Word or character

`--split` sets the unit for records without a `split` key.

| Value | Unit |
| --- | --- |
| `word` (default) | Whole words. Chinese, Japanese and Korean have no spaces to split at, so there each character is a unit |
| `cjk` | `char` for a record that contains Chinese, Japanese or Korean text, `word` for any other |
| `char` | Single characters |

`word` and `cjk` differ in the Latin words and numbers inside CJK text. Changing `MRI検査` to `MRA検査` marks `MRI` and `MRA` with `word`, and only `I` and `A` with `cjk`.

`diff` writes the unit it used into each record, so give `--split` to `diff` when you use both commands.

## Paragraph records

`diff` writes these. They can also be written by hand.

```jsonl
{"op":"require_source","sha256":"<sha256 of the .docx>"}
{"op":"rewrite","paragraph":"p12","text":"New text with ⟦o3:[1,2]⟧.\nA second paragraph."}
{"op":"rewrite","paragraph":"p13","join_next":true}
{"op":"delete","paragraph":"p20"}
{"op":"move","paragraph":"p21","after":"p5"}
```

- `rewrite` takes the whole new text of the paragraph. A line break splits it, and `join_next` joins it to the next one. Untagged text is plain here, so write superscripts out as `<sup>`.
- `move` puts the paragraph after `after`, or first in the document with `"after":"start"`. It can take a new `text`.
- `require_source` stops the run if the document is not the one the findings were made from.

## Why a record was skipped

| Reason | What to do |
| --- | --- |
| `ambiguous` | Lengthen `old_text`, add `scope` or set `replace_all` |
| `not_found` | Copy the wording from `locate` or `read` |
| `conflict` | Merge the overlapping records into one |
| `crosses_paragraph` | Use `extract` and `diff` |
| `spans_inline_object` | Keep `old_text` on one side of the tab, image, field or note mark |
| `no_change` | Nothing to do: the text already reads that way |
| `invalid_record` | Fix the line named in `help` |
| `locked_object`, `unsplittable_container`, `unsupported_structure` | Change this place in Word by hand |
