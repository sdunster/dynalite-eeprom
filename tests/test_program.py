import pytest

from dynalite_eeprom import (
    Branch,
    Copy,
    Delay,
    End,
    Image,
    Instruction,
    Jump,
    Op,
    Operand,
    PresetToArea,
    RampToLevel,
    RecallPreset,
    RunLocalTask,
    SendPacket,
    StopFade,
    TaskControl,
    Unknown,
    describe,
    disassemble,
)

from .builder import BNE, BRZ, END, branch, lda_port, ramp, recall, stop


def run(code: bytes, start: int = 0, limit: int | None = None) -> list[Instruction]:
    image = Image(code + b"\xff" * 4)
    return list(disassemble(image, start, len(code) if limit is None else limit))


def test_recall_preset() -> None:
    program = run(recall(0x0E, 1, 0xC8) + END)
    assert program[0] == RecallPreset(
        address=0,
        raw=recall(0x0E, 1, 0xC8),
        join=0xFF,
        channel=0x0E,
        preset=1,
        fade_ms=2000,
    )
    assert isinstance(program[1], End)
    assert len(program) == 2


def test_ramp_and_stop() -> None:
    program = run(ramp(0x0E, 0xFE, 0x1F4) + stop(0x0E, join=0x01) + END)
    first, second, _ = program
    assert isinstance(first, RampToLevel)
    assert (first.level, first.time_ms) == (0xFE, 5000)
    assert isinstance(second, StopFade)
    assert (second.channel, second.join) == (0x0E, 1)


def test_toggle_follows_the_branch_past_end() -> None:
    on = recall(0x0F, 1, 0)
    off = recall(0x0F, 4, 0)
    target = 8 + len(on) + 1
    code = lda_port(0x1A, 0x0F) + branch(BNE, target) + on + END + off + END
    program = run(code + b"\x1d")  # bytes after the last end are not read
    kinds = [type(i).__name__ for i in program]
    assert kinds == ["Op", "Branch", "RecallPreset", "End", "RecallPreset", "End"]
    assert program[0] == Op(
        address=0,
        raw=lda_port(0x1A, 0x0F),
        mnemonic="LDA",
        operand=Operand("port", 0x1A, 0x0F),
    )
    assert program[1] == Branch(
        address=4, raw=branch(BNE, target), mnemonic="BNE", target=target
    )


def test_compiled_task_from_system_builder() -> None:
    # Task2 of the 2026-11-28 probe, as System Builder compiled it at 0x44db:
    # LDA #7 / CMP #4 / BRZ Done / LDA ~1 / INC / STA ~2 / Done: Null
    code = bytes.fromhex("30 70 07 38 70 04 50 60 00 0f 30 81 36 31 82 00")
    program = run(code)
    described = [
        (type(i).__name__, getattr(i, "mnemonic", None), getattr(i, "operand", None))
        for i in program
    ]
    assert described == [
        ("Op", "LDA", Operand("immediate", 7)),
        ("Op", "CMP", Operand("immediate", 4)),
        ("Branch", "BRZ", None),
        ("Op", "LDA", Operand("memory", 1)),
        ("Op", "INC", None),
        ("Op", "STA", Operand("memory", 2)),
        ("End", None, None),
    ]
    assert program[2] == Branch(
        address=6, raw=branch(BRZ, 0x0F), mnemonic="BRZ", target=0x0F
    )


def test_delay_and_and() -> None:
    program = run(bytes.fromhex("04 00 7d 40 70 01") + END)
    assert program[0] == Delay(address=0, raw=bytes.fromhex("04 00 7d"), ms=2500)
    assert program[1] == Op(
        address=3,
        raw=bytes.fromhex("40 70 01"),
        mnemonic="AND",
        operand=Operand("immediate", 1),
    )


def test_bad_operands_are_unknown() -> None:
    (unknown,) = run(bytes.fromhex("30 20 01") + END)  # no such addressing mode
    assert isinstance(unknown, Unknown)
    (unknown,) = run(
        bytes.fromhex("50 70 00 10") + END
    )  # branch without a code address
    assert isinstance(unknown, Unknown)


def test_tasks_packets_and_local_tasks() -> None:
    packet = bytes.fromhex("1c 14 32 00 00 00 ff")
    physical = bytes.fromhex("5c dc 5a 10 01 00 00")
    program = run(packet + physical + b"\x16\x01" + END)
    assert program[0] == SendPacket(address=0, raw=packet, packet=packet)
    assert isinstance(program[1], SendPacket)
    assert program[2] == RunLocalTask(address=14, raw=b"\x16\x01", task=1)


def test_unknown_opcode_keeps_up_to_16_bytes() -> None:
    code = recall(1, 1, 0) + bytes.fromhex(
        "ee ff 00 09 01 00 5d ff 00 01 00 00 00 00 ff ff 01 02"
    )
    program = run(code)
    unknown = program[-1]
    assert isinstance(unknown, Unknown)
    assert unknown.raw == code[12:28]


def test_preset_to_area() -> None:
    # The rumpus TV button's long press, which System Builder shows as
    # "Preset To Area" (area 93, preset 1, no fade).
    code = bytes.fromhex("ab ff 00 09 01 00 5d ff 00 01 00 00 00") + END
    action, end = run(code)
    assert action == PresetToArea(
        address=action.address, raw=code[:13], join=0xFF, area=93, preset=1, fade_ms=0
    )
    assert isinstance(end, End)
    (fade,) = run(bytes.fromhex("ab 01 00 09 01 01 05 ff 00 03 00 00 64"))
    assert isinstance(fade, PresetToArea)
    assert (fade.join, fade.area, fade.preset, fade.fade_ms) == (1, 261, 3, 1000)


@pytest.mark.parametrize(
    "code",
    [
        "ab ff 00 08 01 00 5d ff 00 01 00 00",  # another length
        "ab ff 00 09 02 00 5d ff 00 01 00 00 00",  # another kind
        "ab ff 00 09 01 00 5d 01 00 01 00 00 00",  # one channel, not all
    ],
)
def test_other_forms_of_ab_are_unknown(code: str) -> None:
    (unknown,) = run(bytes.fromhex(code))
    assert isinstance(unknown, Unknown)


def test_missing_literal_marker_is_unknown() -> None:
    code = b"\x21\xff\x71\x00\x0e" + END
    (unknown,) = run(code)
    assert isinstance(unknown, Unknown)
    assert unknown.raw == code


def test_instruction_past_the_limit_is_unknown() -> None:
    code = stop(0x0E) + END
    (unknown,) = run(code, limit=3)
    assert isinstance(unknown, Unknown)
    assert unknown.raw == code[:3]


def test_stops_at_the_limit_without_an_end() -> None:
    program = run(b"\x16\x00", limit=2)
    assert program == [RunLocalTask(address=0, raw=b"\x16\x00", task=0)]


# Round 2 of the 2026-11-28 probe: each task as System Builder compiled it,
# with the source lines it came from.
ROUND_2 = [
    (
        "30 70 01 32 70 02 33 70 03 40 70 04 41 70 05 43 70 06 37 46 47 44 45 00",
        "LDA #1; ADD #2; SUB #3; AND #4; OR #5; XOR #6; DEC; ROL; ROR; SHL; SHR",
    ),
    (
        "70 70 09 71 83 78 70 0a 76 77 79 7a 74 00",
        "LDX #9; STX ~3; CMPX #10; INCX; DECX; TAX; TXA; SWAP",
    ),
    (
        "30 01 00 31 01 ff 30 bb 31 ba 65 50 80 07 00",
        "LDA $0; STA $255; LDA ~59; STA ~58; Copy @0, ~0, 7",
    ),
    (
        "0c 01 00 0a 02 00 05 04 00 05 08 00 63 00",
        "StartTask 1; PauseTask 2; CancelTask 3; CancelTask 4; Yield",
    ),
]


@pytest.mark.parametrize(("code", "source"), ROUND_2)
def test_round_2(code: str, source: str) -> None:
    program = run(bytes.fromhex(code))
    assert isinstance(program[-1], End)
    assert "; ".join(describe(i) for i in program[:-1]) == source


def test_branches_and_jump() -> None:
    # LDA ~4 / BNE L1 / BRA L2 / L1: BMI L2 / BPL L2 / BRC L2 / BCC L2 /
    # L2: Jump(L3) / L3: Null, compiled at 0x44fa; here moved to address 0.
    code = bytes.fromhex(
        "30 84 55 60 00 0a 54 60 00 1a 52 60 00 1a 51 60 00 1a 53 60 00 1a "
        "56 60 00 1a 06 00 1d 00"
    )
    program = run(code)
    assert [describe(i) for i in program] == [
        "LDA ~4",
        "BNE 0x000a",
        "BRA 0x001a",
        "BMI 0x001a",
        "BPL 0x001a",
        "BRC 0x001a",
        "BCC 0x001a",
        "Jump 0x001d",
        "end",
    ]
    assert isinstance(program[7], Jump)


def test_task_mask_with_no_tasks() -> None:
    (control, _) = run(bytes.fromhex("0c 00 00 00"))
    assert control == TaskControl(
        address=0, raw=bytes.fromhex("0c 00 00"), mnemonic="StartTask", tasks=[]
    )
    assert describe(control) == "StartTask none"
    (wide, _) = run(bytes.fromhex("0c 01 80 00"))
    assert isinstance(wide, TaskControl)
    assert wide.tasks == [1, 16]


def test_copy() -> None:
    (copy, _) = run(bytes.fromhex("65 50 80 07 00"))
    assert copy == Copy(
        address=0,
        raw=bytes.fromhex("65 50 80 07"),
        source=Operand("message", 0),
        destination=Operand("memory", 0),
        count=7,
    )
