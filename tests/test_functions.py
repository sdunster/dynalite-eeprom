"""Panel buttons as System Builder's button functions."""

from __future__ import annotations

import pytest

from dynalite_eeprom import Panel, decode
from dynalite_eeprom.functions import expand, recognise
from dynalite_eeprom.syntax import ProgramSyntaxError, assemble

from .builder import (
    AND_1,
    BNE,
    BRZ,
    END,
    MemoryBuilder,
    branch,
    lda_port,
    ramp,
    recall,
    stop,
)

BUTTONS = 0x2000
CODE = BUTTONS + 0x10 + 0x20 + 9  # one button: where its first program goes


def toggle(
    lc: int, on: int, off: int, fade: int, start: int, *, join: int = 0xFF
) -> bytes:
    off_at = start + 4 + 4 + len(recall(lc, on, fade)) + 1
    return (
        lda_port(0x1A, lc)
        + branch(BNE, off_at)
        + recall(lc, on, fade, join)
        + END
        + recall(lc, off, fade, join)
        + END
    )


def dim(lc: int, start: int) -> bytes:
    first = lda_port(0x1A, lc) + branch(BNE, 0) + ramp(lc, 0xFE, 500) + END
    second_at = start + len(first)
    second = lda_port(0x2A, lc) + AND_1 + branch(BRZ, 0) + ramp(lc, 0x19, 500) + END
    third_at = second_at + len(second)
    return (
        lda_port(0x1A, lc)
        + branch(BNE, second_at)
        + ramp(lc, 0xFE, 500)
        + END
        + lda_port(0x2A, lc)
        + AND_1
        + branch(BRZ, third_at)
        + ramp(lc, 0x19, 500)
        + END
        + ramp(lc, 0xFE, 500)
        + END
    )


def button(*events: bytes | None) -> Panel:
    builder = MemoryBuilder()
    builder.channels([(5, 0), (6, 2)])
    builder.buttons(BUTTONS, [list(events)])
    memory = decode(builder.image())
    assert isinstance(memory, Panel)
    return memory


def check(memory: Panel) -> dict[str, object] | None:
    (only,) = memory.buttons
    settings = recognise(only, memory.channels)
    if settings is not None:
        expanded = expand(settings)
        assert set(expanded) == {event.name for event in only.events}
        for event in only.events:
            raw = b"".join(i.raw for i in event.program)
            assert assemble(expanded[event.name], event.address) == raw
    return settings


def test_recall_user_preset() -> None:
    assert check(button(recall(0, 2, 100) + END)) == {
        "name": "RecallUserPreset",
        "area": 5,
        "preset": 2,
        "fade": 1,
        "lc": 0,
    }


def test_toggle_with_flags_and_a_channel() -> None:
    """Bit 5 of the program flags is DyNet mute; other bits stay as `join`."""
    assert check(button(toggle(1, 1, 4, 50, CODE, join=0x01))) == {
        "name": "TogglePreset",
        "area": 6,
        "channel": 2,
        "on_preset": 1,
        "off_preset": 4,
        "fade": 0.5,
        "dynet_mute": True,
        "join": 0x21,
        "lc": 1,
    }
    settings = check(button(toggle(1, 1, 4, 50, CODE, join=0x7F)))
    assert settings is not None
    assert (settings["join"], "dynet_mute" in settings) == (0x7F, False)


def test_one_touch_ramp_only() -> None:
    short = toggle(0, 1, 4, 100, CODE)
    hold_at = CODE + len(short)
    hold = dim(0, hold_at)
    assert check(button(None, short, hold, stop(0) + END)) == {
        "name": "OneTouchRampOnly",
        "area": 5,
        "on_preset": 1,
        "off_preset": 4,
        "fade": 1,
        "ramp_time": 5,
        "min_level": "10%",
        "max_level": "100%",
        "lc": 0,
    }


def test_local_task_control() -> None:
    assert check(button(bytes.fromhex("16 02") + END)) == {
        "name": "LocalTaskControl",
        "task": 3,
    }


@pytest.mark.parametrize(
    ("op", "action"),
    [(0x10, "start"), (0x11, "stop"), (0x12, "pause"), (0x13, "resume")],
)
def test_task_control(op: int, action: str) -> None:
    packet = bytes([0x5C, 0xDC, 0x5A, op, 0x02, 0, 0])
    assert check(button(packet + END)) == {
        "name": "TaskControl",
        "device": 0xDC,
        "box": 90,
        "task": 2,
        "action": action,
    }


def test_a_channel_outside_the_records() -> None:
    settings = check(button(recall(9, 1, 0) + END))
    assert settings == {"name": "RecallUserPreset", "preset": 1, "fade": 0, "lc": 9}


@pytest.mark.parametrize(
    "events",
    [
        # A recall then more than an end: not a plain preset button.
        (recall(0, 1, 0) + recall(0, 2, 0) + END,),
        # A toggle whose two recalls fade differently.
        (
            lda_port(0x1A, 0)
            + branch(BNE, CODE + 8 + len(recall(0, 1, 0)) + 1)
            + recall(0, 1, 0)
            + END
            + recall(0, 4, 100)
            + END,
        ),
        # The right shape for a preset, on the wrong event.
        (None, recall(0, 1, 0) + END),
        # A ramp button without its release.
        (None, toggle(0, 1, 4, 0, CODE), dim(0, CODE + len(toggle(0, 1, 4, 0, 0)))),
        # No programs at all.
        (),
        # Start a task with an initial accumulator: no setting for it.
        (bytes.fromhex("5c dc 5a 10 02 07 00") + END,),
        # A logical packet, and a physical one that isn't task control.
        (bytes.fromhex("1c dc 5a 10 02 00 00") + END,),
        (bytes.fromhex("5c dc 5a 14 02 00 00") + END,),
    ],
)
def test_near_misses_stay_programs(events: tuple[bytes | None, ...]) -> None:
    assert check(button(*events)) is None


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"name": "Frob"}, "unknown button function 'Frob'"),
        ({}, "unknown button function None"),
        ({"name": "RecallUserPreset", "lc": 0, "fade": 0}, "missing preset"),
        (
            {"name": "LocalTaskControl", "task": 1, "colour": "red"},
            "LocalTaskControl: unknown colour",
        ),
        (
            {"name": "TaskControl", "device": 1, "box": 2, "task": 3, "action": "x"},
            "action 'x' isn't one of start, stop, pause, resume",
        ),
        (
            {
                "name": "TaskControl",
                "device": 1,
                "box": 256,
                "task": 3,
                "action": "stop",
            },
            "box 256 isn't a number from 0 to 255",
        ),
        (
            {
                "name": "TaskControl",
                "device": "1",
                "box": 2,
                "task": 3,
                "action": "stop",
            },
            "device '1' isn't a number",
        ),
        (
            {
                "name": "TaskControl",
                "device": 1,
                "box": 2,
                "task": True,
                "action": "stop",
            },
            "task True isn't a number",
        ),
        (
            {"name": "TogglePreset", "lc": 0, "fade": 0, "extra": 1},
            "missing on_preset, off_preset; unknown extra",
        ),
    ],
)
def test_expand_errors(settings: dict[str, object], message: str) -> None:
    with pytest.raises(ProgramSyntaxError, match=message):
        expand(settings)


def test_expand_ignores_the_area() -> None:
    plain = {"name": "RecallUserPreset", "preset": 2, "fade": 1, "lc": 3}
    assert expand({**plain, "area": 99, "channel": 4}) == expand(plain)
    assert expand(plain) == {"press": ["RecallPreset(LC=3, P=2, F=1)", "Null"]}
