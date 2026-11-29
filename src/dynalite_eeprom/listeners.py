"""Task listeners in System Builder's syntax, and their 16-byte entries.

A listener starts or stops a task when a matching DyNet 1 message arrives.
System Builder writes them in a task as ``Start(A=241, P=1)`` (with an
optional ``J=``), or as a 7-byte pattern with ``x`` for any value:
``Start(0x1C, 243, x, 0x63, x, x, 0xFF)``. ``Stop(…)`` takes the same forms.

Each is stored as ``ff KIND TASK MASK`` and the 7-byte pattern, padded with
0xFF to 16 bytes. Bit N of the mask means pattern byte N+1 must match (the
sync byte always does); a wildcard is stored as 0xFF. The ``A=``/``P=``
form matches the area, opcode and bank bytes, and also stores a fade byte
of 0x0A and zero in data 2. Every form here was matched against what System
Builder wrote to a panel. Text listeners (``Start("P3 %d", ~1)``) keep
their pattern text somewhere not yet found, so they have no syntax here.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from .program import LOGICAL_PACKET
from .syntax import PRESET_OPCODES, PRESETS_PER_BANK, ProgramSyntaxError

if TYPE_CHECKING:
    from .devices import Listener

KINDS: Final = {"Start": 0x10, "Stop": 0x20}
"""The kind byte of each packet listener."""
ENTRY_SIZE: Final = 16
PATTERN_SIZE: Final = 7
WILDCARD: Final = 0xFF
PRESET_MASK: Final = 0x15
"""Area, opcode and bank must match: what ``A=``/``P=`` stores."""
JOIN_BIT: Final = 0x20
PRESET_FADE: Final = 0x0A
"""The fade byte System Builder stores in an ``A=``/``P=`` listener."""
MAX_MASK: Final = 0x3F
"""Six bits, one for each pattern byte after the sync byte."""
_FORM: Final = re.compile(r"\s*(Start|Stop)\s*\((.*)\)\s*")


def entry(kind: int, task: int, mask: int, pattern: bytes) -> bytes:
    """Return a listener's 16-byte entry."""
    head = bytes((WILDCARD, kind, task, mask)) + pattern
    return head + bytes((WILDCARD,)) * (ENTRY_SIZE - len(head))


def _preset_form(name: str, mask: int, pattern: bytes) -> str | None:
    sync, area, fade, opcode, data2, bank, join = pattern
    if (
        sync != LOGICAL_PACKET
        or (fade, data2) != (PRESET_FADE, 0)
        or opcode not in PRESET_OPCODES
        or mask not in {PRESET_MASK, PRESET_MASK | JOIN_BIT}
        or (not mask & JOIN_BIT and join != WILDCARD)
    ):
        return None
    preset = bank * PRESETS_PER_BANK + PRESET_OPCODES.index(opcode) + 1
    suffix = f", J=0x{join:02x}" if mask & JOIN_BIT else ""
    return f"{name}(A={area}, P={preset}{suffix})"


def format_listener(listener: Listener) -> str | None:
    """Return the listener in System Builder's syntax, or None if it has none.

    None for a text listener, an unknown kind, or an entry whose stored
    bytes the syntax can't give back exactly.
    """
    names = {kind: name for name, kind in KINDS.items()}
    name = names.get(listener.raw[1])
    stored = entry(listener.raw[1], listener.task, listener.mask, listener.pattern)
    if name is None or stored != listener.raw:
        return None
    mask, pattern = listener.mask, listener.pattern
    if (preset := _preset_form(name, mask, pattern)) is not None:
        return preset
    if mask > MAX_MASK:
        return None
    parts = [f"0x{pattern[0]:02x}"]
    for index, byte in enumerate(pattern[1:]):
        if mask >> index & 1:
            parts.append(f"0x{byte:02x}")
        elif byte == WILDCARD:
            parts.append("x")
        else:
            return None  # an unmatched byte that isn't the usual 0xFF
    return f"{name}({', '.join(parts)})"


def _number(text: str, what: str, top: int) -> int:
    try:
        value = int(text.strip(), 0)
    except ValueError:
        msg = f"{what}: expected a number, got {text.strip()!r}"
        raise ProgramSyntaxError(msg) from None
    if not 0 <= value <= top:
        msg = f"{what}: {value} isn't from 0 to {top}"
        raise ProgramSyntaxError(msg)
    return value


def _parse_preset(arguments: list[str]) -> tuple[int, bytes]:
    found: dict[str, str] = {}
    for part in arguments:
        key, _, value = (p.strip() for p in part.partition("="))
        if key not in {"A", "P", "J"} or key in found:
            msg = f"unexpected argument {part.strip()!r}"
            raise ProgramSyntaxError(msg)
        found[key] = value
    if missing := {"A", "P"} - found.keys():
        msg = f"missing argument(s): {', '.join(sorted(missing))}"
        raise ProgramSyntaxError(msg)
    area = _number(found["A"], "A", 0xFF)
    preset = _number(found["P"], "P", 0x100 * PRESETS_PER_BANK)
    if preset < 1:
        msg = "P: presets are numbered from 1"
        raise ProgramSyntaxError(msg)
    bank, index = divmod(preset - 1, PRESETS_PER_BANK)
    mask, join = PRESET_MASK, WILDCARD
    if "J" in found:
        mask, join = mask | JOIN_BIT, _number(found["J"], "J", 0xFF)
    opcode = PRESET_OPCODES[index]
    pattern = bytes((LOGICAL_PACKET, area, PRESET_FADE, opcode, 0, bank, join))
    return mask, pattern


def _parse_pattern(arguments: list[str]) -> tuple[int, bytes]:
    if len(arguments) != PATTERN_SIZE:
        msg = f"expected {PATTERN_SIZE} values, or A= and P="
        raise ProgramSyntaxError(msg)
    pattern = bytearray((_number(arguments[0], "byte 1", 0xFF),))
    mask = 0
    for index, text in enumerate(arguments[1:]):
        if text.strip().lower() == "x":
            pattern.append(WILDCARD)
            continue
        mask |= 1 << index
        pattern.append(_number(text, f"byte {index + 2}", 0xFF))
    return mask, bytes(pattern)


def parse_listener(text: str, task: int) -> bytes:
    """Return the 16-byte entry for a listener in System Builder's syntax."""
    if not 1 <= task <= 0xFF:
        msg = f"task {task} isn't from 1 to 255"
        raise ProgramSyntaxError(msg)
    match = _FORM.fullmatch(text)
    if match is None:
        msg = f"expected Start(…) or Stop(…), got {text!r}"
        raise ProgramSyntaxError(msg)
    name, body = match.groups()
    arguments = body.split(",")
    if "=" in body:
        mask, pattern = _parse_preset(arguments)
    else:
        mask, pattern = _parse_pattern(arguments)
    return entry(KINDS[name], task, mask, pattern)
