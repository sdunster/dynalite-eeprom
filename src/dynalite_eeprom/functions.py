"""Panel buttons as System Builder's button functions.

System Builder sets a button up by choosing a function (recall a preset,
toggle, ramp, run a task) and compiles it into a program per event. Most
buttons at the test site are one of these, so they read better as the
function and its few settings than as the programs.

`recognise` finds the function: it reads the settings from the programs,
expands them back into programs (`expand`), and only accepts the function
if that gives exactly the programs the button has. So a recognised
function holds everything the programs do, and expanding it gives the same
bytes back.

The functions and the events they use, as compiled by System Builder
(names from its device export):

- ``RecallUserPreset``: press recalls a preset.
- ``TogglePreset``: press recalls the off preset if the channel's target
  level (port 26) isn't zero, otherwise the on preset.
- ``OneTouchRampOnly``: short press toggles as above; hold ramps to the
  maximum level if the channel is off, otherwise up or down by its ramp
  direction (port 42, bit 0); release stops the fade.
- ``LocalTaskControl``: press runs one of the device's tasks.
- ``TaskControl``: press starts (stops, pauses or resumes) a task on
  another device, such as a PDEG, with a physical DyNet packet
  ``5c DEVICE BOX OP TASK 00 00``: OP 0x10 start, 0x11 stop, 0x12 pause,
  0x13 resume (the DyNet opcode list; start confirmed on the test site,
  where a "Night" press made the PDEG run its task 2).

The byte after each recall, ramp and stop opcode (shown as ``J=`` in the
program syntax) is a flags byte, not the join: System Builder's "DyNet
mute" clears its bit 5, and then the button's action isn't sent on DyNet
(confirmed on the pantry panel, 2026-12-01). A function shows that as
``dynet_mute: true``; any other bits that differ from 0xFF stay as
``join``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from .program import Instruction, RampToLevel, RecallPreset, RunLocalTask, SendPacket
from .syntax import JOIN_ALL, ProgramSyntaxError, format_level, format_program

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from .devices import Button, Channel

type Settings = dict[str, object]

TARGET_LEVEL_PORT: Final = 26
RAMP_DIRECTION_PORT: Final = 42

FUNCTIONS: Final = (
    "RecallUserPreset",
    "TogglePreset",
    "OneTouchRampOnly",
    "LocalTaskControl",
    "TaskControl",
)

DYNET_SEND: Final = 0x20
"""Program flags bit 5: clear when the button's action is "DyNet mute"."""

PHYSICAL: Final = 0x5C
TASK_ACTIONS: Final = {"start": 0x10, "stop": 0x11, "pause": 0x12, "resume": 0x13}
"""The physical opcode for each TaskControl action."""


def _seconds_value(ms: int) -> int | float:
    seconds = ms / 1000
    return int(seconds) if seconds.is_integer() else seconds


def _join_text(settings: Settings) -> str:
    join = settings.get("join", JOIN_ALL)
    mute = settings.get("dynet_mute", False)
    if not isinstance(mute, bool):
        msg = f"{settings.get('name')}: dynet_mute {mute!r} isn't true or false"
        raise ProgramSyntaxError(msg)
    if not isinstance(join, int) or isinstance(join, bool) or not 0 <= join <= 0xFF:
        msg = f"{settings.get('name')}: join {join!r} isn't a number from 0 to 255"
        raise ProgramSyntaxError(msg)
    if mute:
        join &= ~DYNET_SEND
    return "" if join == JOIN_ALL else f", J=0x{join:02x}"


def _recall(settings: Settings, preset_key: str) -> str:
    return (
        f"RecallPreset(LC={settings['lc']}, P={settings[preset_key]}, "
        f"F={settings['fade']:g}{_join_text(settings)})"
    )


def _toggle(settings: Settings) -> list[str]:
    lc = settings["lc"]
    return [
        f"LDA ^{TARGET_LEVEL_PORT}[LC{lc}]",
        "BNE L1",
        _recall(settings, "on_preset"),
        "Null",
        f"L1: {_recall(settings, 'off_preset')}",
        "Null",
    ]


def _ramp(settings: Settings, level_key: str) -> str:
    return (
        f"RampToLevel(LC={settings['lc']}, L={settings[level_key]}, "
        f"T={settings['ramp_time']:g}{_join_text(settings)})"
    )


def _task_control(settings: Settings) -> list[str]:
    action = settings["action"]
    if action not in TASK_ACTIONS:
        msg = f"TaskControl: action {action!r} isn't one of {', '.join(TASK_ACTIONS)}"
        raise ProgramSyntaxError(msg)
    values = []
    for key in ("device", "box", "task"):
        value = settings[key]
        if (
            not isinstance(value, int)
            or isinstance(value, bool)
            or not 0 <= value <= 0xFF
        ):
            msg = f"TaskControl: {key} {value!r} isn't a number from 0 to 255"
            raise ProgramSyntaxError(msg)
        values.append(value)
    device, box, task = values
    packet = (PHYSICAL, device, box, TASK_ACTIONS[str(action)], task, 0, 0)
    return [f"DyNet({', '.join(f'0x{b:02x}' for b in packet)})", "Null"]


def _check(settings: Settings, keys: Sequence[str]) -> None:
    missing = [key for key in keys if key not in settings]
    unknown = [
        key
        for key in settings
        if key not in {*keys, "name", "join", "dynet_mute", "area", "channel"}
    ]
    if missing or unknown:
        what = [f"missing {', '.join(missing)}"] if missing else []
        what += [f"unknown {', '.join(unknown)}"] if unknown else []
        msg = f"{settings.get('name')}: {'; '.join(what)}"
        raise ProgramSyntaxError(msg)


def expand(settings: Settings) -> dict[str, list[str]]:
    """Return the program text for each event of a button function.

    Raises `ProgramSyntaxError` for an unknown function or missing or
    unknown settings. The text is checked when it's assembled.
    """
    function = settings.get("name")
    match function:
        case "RecallUserPreset":
            _check(settings, ("lc", "preset", "fade"))
            return {"press": [_recall(settings, "preset"), "Null"]}
        case "TogglePreset":
            _check(settings, ("lc", "on_preset", "off_preset", "fade"))
            return {"press": _toggle(settings)}
        case "OneTouchRampOnly":
            keys = ("lc", "on_preset", "off_preset", "fade", "ramp_time")
            _check(settings, (*keys, "min_level", "max_level"))
            lc = settings["lc"]
            return {
                "short press": _toggle(settings),
                "hold": [
                    f"LDA ^{TARGET_LEVEL_PORT}[LC{lc}]",
                    "BNE L1",
                    _ramp(settings, "max_level"),
                    "Null",
                    f"L1: LDA ^{RAMP_DIRECTION_PORT}[LC{lc}]",
                    "AND #1",
                    "BRZ L2",
                    _ramp(settings, "min_level"),
                    "Null",
                    f"L2: {_ramp(settings, 'max_level')}",
                    "Null",
                ],
                "release": [f"StopFade(LC={lc}{_join_text(settings)})", "Null"],
            }
        case "LocalTaskControl":
            _check(settings, ("task",))
            return {"press": [f"RunLocalTask({settings['task']})", "Null"]}
        case "TaskControl":
            _check(settings, ("device", "box", "task", "action"))
            return {"press": _task_control(settings)}
    msg = f"unknown button function {function!r} (known: {', '.join(FUNCTIONS)})"
    raise ProgramSyntaxError(msg)


def _first[T: Instruction](
    program: Sequence[Instruction], index: int, kind: type[T]
) -> T | None:
    if index < len(program) and isinstance(program[index], kind):
        return program[index]  # type: ignore[return-value]
    return None


def _from_recall(recall: RecallPreset) -> Settings:
    settings: Settings = {"lc": recall.channel, "fade": _seconds_value(recall.fade_ms)}
    if not recall.join & DYNET_SEND:
        settings["dynet_mute"] = True
    if (rest := recall.join | DYNET_SEND) != JOIN_ALL:
        settings["join"] = rest
    return settings


def _candidates(events: Mapping[str, Sequence[Instruction]]) -> list[Settings]:
    """Read the settings each function would have from the programs' shapes."""
    candidates: list[Settings] = []
    press = events.get("press", [])
    if recall := _first(press, 0, RecallPreset):
        candidates.append(
            {
                "name": "RecallUserPreset",
                "preset": recall.preset,
                **_from_recall(recall),
            }
        )
    if (on := _first(press, 2, RecallPreset)) and (
        off := _first(press, 4, RecallPreset)
    ):
        candidates.append(
            {
                "name": "TogglePreset",
                "on_preset": on.preset,
                "off_preset": off.preset,
                **_from_recall(on),
            }
        )
    short = events.get("short press", [])
    hold = events.get("hold", [])
    on, off = _first(short, 2, RecallPreset), _first(short, 4, RecallPreset)
    high, low = _first(hold, 2, RampToLevel), _first(hold, 7, RampToLevel)
    if on and off and high and low:
        candidates.append(
            {
                "name": "OneTouchRampOnly",
                "on_preset": on.preset,
                "off_preset": off.preset,
                **_from_recall(on),
                "ramp_time": _seconds_value(high.time_ms),
                "min_level": format_level(low.level),
                "max_level": format_level(high.level),
            }
        )
    if task := _first(press, 0, RunLocalTask):
        candidates.append({"name": "LocalTaskControl", "task": task.task + 1})
    actions = {op: name for name, op in TASK_ACTIONS.items()}
    packet = _first(press, 0, SendPacket)
    if packet and packet.packet[0] == PHYSICAL and packet.packet[3] in actions:
        candidates.append(
            {
                "name": "TaskControl",
                "device": packet.packet[1],
                "box": packet.packet[2],
                "task": packet.packet[4],
                "action": actions[packet.packet[3]],
            }
        )
    return candidates


def _plain(lines: Sequence[str]) -> list[str]:
    return [line.split("//", 1)[0].rstrip() for line in lines]


def _for_reading(settings: Settings, channels: Sequence[Channel]) -> Settings:
    """Order the settings for people: name, area, the rest, then ``lc``."""
    result: Settings = {"name": settings["name"]}
    lc = settings.get("lc")
    if isinstance(lc, int) and 0 <= lc < len(channels):
        result["area"] = channels[lc].area
        if channels[lc].channel:
            result["channel"] = channels[lc].channel
    result.update((k, v) for k, v in settings.items() if k not in {"name", "lc"})
    if lc is not None:
        result["lc"] = lc
    return result


def recognise(button: Button, channels: Sequence[Channel] = ()) -> Settings | None:
    """Return the button's function and settings, or None if it isn't one.

    The settings start with ``name`` (the function) and include ``area``
    (and ``channel``, if not all channels) from the logical channel record,
    for reading; `expand` ignores those two.
    """
    events = {event.name: event.program for event in button.events}
    formatted = {name: _plain(format_program(p)) for name, p in events.items()}
    for settings in _candidates(events):
        expanded = expand(settings)
        if {name: _plain(lines) for name, lines in expanded.items()} == formatted:
            return _for_reading(settings, channels)
    return None
