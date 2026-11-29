"""Task listeners in System Builder's syntax."""

from __future__ import annotations

import pytest

from dynalite_eeprom.devices import Listener
from dynalite_eeprom.listeners import entry, format_listener, parse_listener
from dynalite_eeprom.syntax import ProgramSyntaxError

# What System Builder wrote for each source line (probe round 3, office panel).
PROBED = [
    ("Start(A=241, P=1)", 1, "ff 10 01 15 1c f1 0a 00 00 00 ff"),
    ("Start(A=242, P=2, J=0x01)", 2, "ff 10 02 35 1c f2 0a 01 00 00 01"),
    ("Start(0x1c, 0xf3, x, 0x63, x, x, 0xff)", 3, "ff 10 03 25 1c f3 ff 63 ff ff ff"),
    ("Start(0x5c, 0xee, 0x07, 0x10, x, x, x)", 4, "ff 10 04 07 5c ee 07 10 ff ff ff"),
    ("Stop(A=245, P=4)", 5, "ff 20 05 15 1c f5 0a 03 00 00 ff"),
    ("Start(A=250, P=8)", 8, "ff 10 08 15 1c fa 0a 0d 00 00 ff"),
]


def _listener(raw: bytes) -> Listener:
    return Listener(kind="", task=raw[2], mask=raw[3], pattern=raw[4:11], raw=raw)


@pytest.mark.parametrize(("text", "task", "stored"), PROBED)
def test_the_probed_forms(text: str, task: int, stored: str) -> None:
    raw = bytes.fromhex(stored).ljust(16, b"\xff")
    assert parse_listener(text, task) == raw
    assert format_listener(_listener(raw)) == text


@pytest.mark.parametrize(
    ("text", "stored"),
    [
        ("Start(A=1, P=20)", "ff 10 01 15 1c 01 0a 03 00 02 ff"),  # bank 2
        ("Stop ( A = 1 , P = 1 )", "ff 20 01 15 1c 01 0a 00 00 00 ff"),
        ("Start(28, 1, X, x, x, x, x)", "ff 10 01 01 1c 01 ff ff ff ff ff"),
    ],
)
def test_other_forms_parse(text: str, stored: str) -> None:
    assert parse_listener(text, 1) == bytes.fromhex(stored).ljust(16, b"\xff")


@pytest.mark.parametrize(
    "stored",
    [
        "ff 13 06 ff 00 00 81",  # a text listener
        "ff 30 01 15 1c f1 0a 00 00 00 ff",  # an unknown kind
        "ff 10 01 c0 1c f1 0a 00 00 00 ff",  # mask bits past the pattern
        "ff 10 01 01 1c f1 0a 00 00 00 ff",  # an unmatched byte that isn't 0xff
        "ff 10 01 15 1c f1 0a 00 00 00 ff ff ff ff ff 00",  # odd padding
    ],
)
def test_entries_without_syntax(stored: str) -> None:
    assert format_listener(_listener(bytes.fromhex(stored).ljust(16, b"\xff"))) is None


def test_a_preset_listener_that_stores_other_bytes_uses_the_pattern_form() -> None:
    raw = entry(0x10, 1, 0x15, bytes.fromhex("1c f1 0b 00 00 00 ff"))
    assert format_listener(_listener(raw)) is None  # fade 0x0b isn't stored by A=/P=
    raw = entry(0x10, 1, 0x15, bytes.fromhex("1c f1 ff 00 ff 00 ff"))
    assert format_listener(_listener(raw)) == "Start(0x1c, 0xf1, x, 0x00, x, 0x00, x)"


@pytest.mark.parametrize(
    ("text", "task", "message"),
    [
        ("Start(A=1, P=1)", 0, "task 0 isn't from 1 to 255"),
        ("Begin(A=1, P=1)", 1, r"expected Start\(…\) or Stop\(…\)"),
        ("Start(A=1)", 1, "missing argument"),
        ("Start(A=1, P=1, F=2)", 1, "unexpected argument 'F=2'"),
        ("Start(A=1, A=2, P=1)", 1, "unexpected argument 'A=2'"),
        ("Start(A=256, P=1)", 1, "A: 256 isn't from 0 to 255"),
        ("Start(A=1, P=0)", 1, "presets are numbered from 1"),
        ("Start(A=1, P=two)", 1, "P: expected a number"),
        ("Start(A=1, P=1, J=300)", 1, "J: 300 isn't from 0 to 255"),
        ("Start(0x1c, 1, x)", 1, "expected 7 values"),
        ("Start(x, 1, x, x, x, x, x)", 1, "byte 1: expected a number"),
    ],
)
def test_bad_listeners(text: str, task: int, message: str) -> None:
    with pytest.raises(ProgramSyntaxError, match=message):
        parse_listener(text, task)
