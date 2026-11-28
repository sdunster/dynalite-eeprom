"""Programs as text: formatting is lossless, and the assembler checks its input."""

from __future__ import annotations

import pytest

from dynalite_eeprom import Channel, Image, disassemble
from dynalite_eeprom.syntax import ProgramSyntaxError, assemble, format_program

from .builder import BNE, END, branch, lda_port, ramp, recall, stop

ORIGIN = 0x2000
CHANNELS = [
    Channel(index=0, area=8, channel=0, raw=b""),
    Channel(index=1, area=9, channel=3, raw=b""),
]


def _program(code: bytes) -> list[str]:
    image = Image(b"\xff" * ORIGIN + code + b"\xff" * 0x40)
    program = disassemble(image, ORIGIN, ORIGIN + len(code) + 0x40)
    lines = format_program(program, CHANNELS)
    assert assemble(lines, ORIGIN) == b"".join(i.raw for i in program)
    return lines


def test_button_toggle() -> None:
    off = ORIGIN + 4 + 4 + len(recall(0, 1, 0)) + 1
    code = (
        lda_port(0x1A, 0)
        + branch(BNE, off)
        + recall(0, 1, 0)
        + END
        + recall(0, 4, 150, join=0x01)
        + END
    )
    assert _program(code) == [
        "LDA ^26[LC0]  // area 8",
        "BNE L1",
        "RecallPreset(LC=0, P=1, F=0)  // area 8",
        "Null",
        "L1: RecallPreset(LC=0, P=4, F=1.5, J=0x01)  // area 8",
        "Null",
    ]


def test_ramp_stop_and_levels() -> None:
    code = ramp(1, 0xFE, 500) + ramp(1, 0x19, 100) + ramp(1, 0x80, 1) + stop(5) + END
    assert _program(code) == [
        "RampToLevel(LC=1, L=100%, T=5)  // area 9 channel 3",
        "RampToLevel(LC=1, L=10%, T=1)  // area 9 channel 3",
        "RampToLevel(LC=1, L=0x80, T=0.01)  // area 9 channel 3",
        "StopFade(LC=5)",
        "Null",
    ]


def test_tasks_and_accumulator() -> None:
    code = bytes.fromhex(
        "1c 13 4b 02 00 00 ff"  # Preset(A=19, P=3, F=1.5)
        "1c 13 0f 02 00 01 01"  # preset 11, join 0x01
        "1c 13 80 81 ff 23 ff"  # a channel level packet
        "5c ee 07 10 00 00 00"  # a physical packet
        "04 00 7d"  # Delay(2.5)
        "30 70 07 31 82 38 01 0a 33 52 32 85"  # LDA #7, STA ~2, CMP $10, SUB @2, ADD ~5
        "36 63 74"  # INC, Yield(), SWAP
        "0c 05 00 0a 00 80 05 00 00"  # StartTask(1,3), PauseTask(16), CancelTask()
        "65 50 80 07"  # Copy @0,~0,7
        "16 00"  # RunLocalTask(1)
        "06 20 01"  # Jump to an address that isn't an instruction
        "00"
    )
    assert _program(code) == [
        "Preset(A=19, P=3, F=1.5)",
        "Preset(A=19, P=11, F=0.3, J=0x01)",
        "DyNet(0x1c, 0x13, 0x80, 0x81, 0xff, 0x23, 0xff)",
        "DyNet(0x5c, 0xee, 0x07, 0x10, 0x00, 0x00, 0x00)",
        "Delay(2.5)",
        "LDA #7",
        "STA ~2",
        "CMP $10",
        "SUB @2",
        "ADD ~5",
        "INC",
        "Yield()",
        "SWAP",
        "StartTask(1,3)",
        "PauseTask(16)",
        "CancelTask()",
        "Copy @0,~0,7",
        "RunLocalTask(1)",
        "Jump(0x2001)",
        "Null",
    ]


def test_labels_jumps_and_unknown_bytes() -> None:
    # A jump to the program's own start gets a label; then unknown bytes.
    code = bytes.fromhex("36 06 20 00 ab cd")
    assert _program(code) == [
        "L1: INC",
        "Jump(L1)",
        "Raw(ab cd ff ff ff ff ff ff ff ff ff ff ff ff ff ff)",
    ]


def test_preset_to_area() -> None:
    code = bytes.fromhex(
        "ab ff 00 09 01 00 5d ff 00 01 00 00 00 ab 01 00 09 01 00 05 ff 00 03 00 00 64"
    )
    assert _program(code + END) == [
        "PresetToArea(A=93, P=1, F=0)",
        "PresetToArea(A=5, P=3, F=1, J=0x01)",
        "Null",
    ]


def test_port_comment_without_a_channel_record() -> None:
    assert _program(lda_port(0x1A, 7) + END) == ["LDA ^26[LC7]", "Null"]


def test_assembler_details() -> None:
    lines = [
        "// a comment line",
        "",
        "start: LDA #0x10  // hex immediate",
        "BRZ start",
        "BNE 0x1234",
        "RampToLevel(LC=0, L=50%, T=0.5)",
        "Null",
    ]
    assert assemble(lines, 0x100) == bytes.fromhex(
        "30 70 10 50 60 01 00 55 60 12 34 1f ff 70 00 00 70 7f 70 00 00 32 00"
    )


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("Bogus", "unknown instruction 'Bogus'"),
        ("LDA", "unknown instruction 'LDA'"),
        ("INC #1", "unknown instruction 'INC #1'"),
        ("Yield", "unknown instruction 'Yield'"),
        ("Frob(1)", r"unknown instruction 'Frob\(1\)'"),
        ("LDA %1", "unknown operand '%1'"),
        ("LDA #x", "#: expected a number, got 'x'"),
        ("LDA #256", "#: 256 doesn't fit in 1 byte"),
        ("LDA ~64", "memory is ~0-~63"),
        ("LDA @16", r"message bytes are @0-@15"),
        ("LDA ^999[LC1]", "port: 999 doesn't fit"),
        ("STA $1", None),
        ("Copy ~1,~2", "expected source, destination, count"),
        ("BRZ nowhere", "unknown label 'nowhere'"),
        ("Delay(0.01)", r"isn't a whole number of 20 ms steps"),
        ("Delay(soon)", "expected seconds"),
        ("Preset(A=1, P=0, F=0)", "outside 1-2048"),
        ("Preset(A=1, P=1)", "missing argument"),
        ("Preset(A=1, P=1, F=0, Q=2)", "unexpected argument 'Q=2'"),
        ("Preset(A=1, A=1, P=1, F=0)", "unexpected argument 'A=1'"),
        ("Preset(A=1 P=1, F=0)", "missing argument"),
        ("RecallPreset(LC=1, P=1, F=0.005)", "whole number of 10 ms steps"),
        ("RampToLevel(LC=1, L=101%, T=1)", r"outside 0-100%"),
        ("RampToLevel(LC=1, L=0x1ff, T=1)", "L: 511 doesn't fit"),
        ("StopFade(LC=70000)", r"LC: 70000 doesn.t fit in 2 byte\(s\)"),
        ("DyNet(0x1c, 1, 2)", "seven bytes"),
        ("DyNet(0x2c, 1, 2, 3, 4, 5, 6)", "seven bytes"),
        ("Raw(zz)", "expected hex bytes"),
        ("PresetToArea(A=70000, P=1, F=0)", "A: 70000 doesn't fit in 2 byte"),
        ("PresetToArea(A=1, P=1)", "missing argument"),
        ("StartTask(17)", "outside 1-16"),
        ("RunLocalTask(0)", "RunLocalTask: -1 doesn't fit"),
        ("Jump(0x10000)", "address: 65536 doesn't fit"),
    ],
)
def test_bad_lines(line: str, message: str | None) -> None:
    if message is None:
        assert assemble([line], 0) == bytes.fromhex("31 01 01")
        return
    with pytest.raises(ProgramSyntaxError, match=message):
        assemble([line], 0)


def test_errors_name_the_instruction() -> None:
    with pytest.raises(ProgramSyntaxError, match=r"^instruction 2: unknown"):
        assemble(["Null", "Bogus"], 0)
    with pytest.raises(ProgramSyntaxError, match=r"^instruction 1: unknown label"):
        assemble(["BRZ nowhere"], 0)


def test_label_errors() -> None:
    with pytest.raises(ProgramSyntaxError, match="label 'a' is used twice"):
        assemble(["a: Null", "a: Null"], 0)
    with pytest.raises(
        ProgramSyntaxError, match="line 1: a label needs an instruction"
    ):
        assemble(["a:"], 0)
