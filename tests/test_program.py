from dynalite_eeprom import (
    End,
    Image,
    JumpIf,
    RampToLevel,
    RecallPreset,
    RunLocalTask,
    SendPacket,
    StopFade,
    Unknown,
    disassemble,
)

from .builder import END, jump_if, ramp, recall, stop


def run(code: bytes, start: int = 0, limit: int | None = None) -> list[object]:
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


def test_toggle_follows_the_jump_past_end() -> None:
    on = recall(0x0F, 1, 0)
    off = recall(0x0F, 4, 0)
    target = 8 + len(on) + 1
    code = jump_if(b"\x40\x1a\x0f\x55", target) + on + END + off + END
    program = run(code + b"\x1d")  # bytes after the last end are not read
    kinds = [type(i).__name__ for i in program]
    assert kinds == ["JumpIf", "RecallPreset", "End", "RecallPreset", "End"]
    jump = program[0]
    assert isinstance(jump, JumpIf)
    assert (jump.condition, jump.target) == (b"\x40\x1a\x0f\x55", target)


def test_tasks_packets_and_local_tasks() -> None:
    packet = bytes.fromhex("1c 14 32 00 00 00 ff")
    physical = bytes.fromhex("5c dc 5a 10 01 00 00")
    program = run(packet + physical + b"\x16\x01" + END)
    assert program[0] == SendPacket(address=0, raw=packet, packet=packet)
    assert isinstance(program[1], SendPacket)
    assert program[2] == RunLocalTask(address=14, raw=b"\x16\x01", task=1)


def test_unknown_opcode_keeps_up_to_16_bytes() -> None:
    code = recall(1, 1, 0) + bytes.fromhex(
        "ab ff 00 09 01 00 5d ff 00 01 00 00 00 00 ff ff 01 02"
    )
    program = run(code)
    unknown = program[-1]
    assert isinstance(unknown, Unknown)
    assert unknown.raw == code[12:28]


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
