"""Our encoder, read back by an independent decoder."""

import random

import pytest
import toon_format

from docx_redline_axi.toon import encode

TRICKY = [
    "", " ", " lead", "trail ", "true", "null", "42", "-1.5", "05", "1e-6", "- item", "#x", "a,b", "a:b", "a: b",
    'say "hi"', "back\\slash", "line\nbreak", "tab\there", "\x00obj\x01", "[1,2]", "{x}", "⟦o3:[1,2]⟧", "吾輩は、猫である。",
    "x|y", "😀", "\ufeffbom", "plain text", "p0:3-4", "~/a b.docx",
]


@pytest.mark.parametrize("value", TRICKY)
def test_strings_round_trip_in_every_position(value):
    document = {"v": value, "list": [value, "b"], "rows": [{"a": value, "b": 1}, {"a": "z", "b": None}], "o": {"k": value}}
    assert toon_format.decode(encode(document)) == document


def test_random_documents_round_trip():
    rng = random.Random(7)

    def scalar():
        return rng.choice([rng.choice(TRICKY), rng.randint(-9, 9), True, False, None])

    def value(depth):
        kind = rng.randrange(5 if depth else 3)
        if kind == 0:
            return [scalar() for _ in range(rng.randrange(4))]
        if kind == 1:
            return [{"a": scalar(), "b-c": scalar()} for _ in range(rng.randrange(1, 4))]
        if kind == 2:
            return scalar()
        if kind == 3:
            return [{"n": scalar(), "sub": value(0)}, {"other": scalar()}, scalar()]
        return {"x": value(depth - 1), "y": scalar()}

    for _ in range(400):
        document = {"first": value(2), "second key": value(2)}
        assert toon_format.decode(encode(document)) == document, encode(document)


def test_a_lone_surrogate_does_not_break_the_output():
    encode({"v": "a\ud800b"}).encode("utf-8")
