"""Build synthetic memory images in the container format, for tests."""

from __future__ import annotations

from dynalite_eeprom import Image

DATA = 0x01
LIST = 0x02
CONTAINER = 0x80


def literal(value: int, width: int) -> bytes:
    return b"\x70" + value.to_bytes(width)


def recall(channel: int, preset: int, fade_10ms: int, join: int = 0xFF) -> bytes:
    return (
        bytes((0x1D, join))
        + literal(channel, 2)
        + literal(preset, 2)
        + literal(fade_10ms, 3)
    )


def ramp(channel: int, level: int, time_10ms: int, join: int = 0xFF) -> bytes:
    return (
        bytes((0x1F, join))
        + literal(channel, 2)
        + literal(level, 1)
        + literal(time_10ms, 3)
    )


def stop(channel: int, join: int = 0xFF) -> bytes:
    return bytes((0x21, join)) + literal(channel, 2)


def lda_port(port: int, channel: int) -> bytes:
    """``LDA`` port `port` of logical channel `channel`."""
    return bytes((0x30, 0x40, port, channel))


def branch(opcode: int, target: int) -> bytes:
    return bytes((opcode, 0x60)) + target.to_bytes(2)


BRZ = 0x50
BNE = 0x55
AND_1 = bytes((0x40, 0x70, 0x01))
"""``AND #1``."""


END = b"\x00"


class MemoryBuilder:
    """A blank memory image with a header, written to piece by piece."""

    def __init__(
        self,
        *,
        device_code: int = 0xFD,
        box: int = 7,
        model_id: int = 864,
        firmware: tuple[int, int] = (0x03, 0x23),
        pcb: tuple[int, int] = (2, 3),
        size: int = 0x10000,
    ) -> None:
        self.data = bytearray(b"\xff" * size)
        self.put(0, bytes((device_code,)) + box.to_bytes(2) + bytes(firmware))
        self.put(5, model_id.to_bytes(2) + bytes((0, *pcb)))

    def put(self, address: int, data: bytes) -> MemoryBuilder:
        self.data[address : address + len(data)] = data
        return self

    def point(self, slot: int, address: int) -> MemoryBuilder:
        return self.put(0x20 + 2 * slot, address.to_bytes(2))

    def stamp(self, seconds: int) -> MemoryBuilder:
        return self.put(0x1A, b"\x00" + seconds.to_bytes(4))

    def section(
        self,
        address: int,
        kind: int,
        body: bytes,
        *,
        slot: int | None = None,
        size: int | None = None,
    ) -> MemoryBuilder:
        """Write a section header and body; point `slot` at it if given."""
        size = size if size is not None else 3 + len(body)
        self.put(address, bytes((kind,)) + size.to_bytes(2) + body)
        if slot is not None:
            self.point(slot, address)
        return self

    def cascading(
        self, slot: int, address: int, records: list[bytes], code: bytes = b""
    ) -> MemoryBuilder:
        """Write an area cascading section: a count at +0x12, records at +0x20."""
        body = (b"\xfe" + b"\xff" * 12 + b"\x01\xff" + len(records).to_bytes(2)).ljust(
            0x1D, b"\xff"
        )
        body += b"".join(records) + code
        return self.section(address, DATA, body, slot=slot)

    def container(
        self, slot: int, address: int, pointers: list[int], size: int
    ) -> MemoryBuilder:
        body = len(pointers).to_bytes(2) + b"".join(p.to_bytes(2) for p in pointers)
        return self.section(address, CONTAINER, body, slot=slot, size=size)

    def text(
        self,
        address: int,
        strings: dict[str, str],
        extra: list[bytes] = (),  # type: ignore[assignment]
    ) -> MemoryBuilder:
        """A text container in slot 0, laid out as System Builder does.

        The strings come first, sorted by ``key=`` bytes, at +0x20; each of
        the `extra` sub-sections starts at the next 16-byte boundary.
        """
        items = sorted(strings.items(), key=lambda kv: (kv[0] + "=").encode())
        body = b"".join(f"{k}={v}".encode() + b"\x00" for k, v in items)
        subs = [address + 0x20]
        self.section(address + 0x20, DATA, body)
        cursor = address + 0x20 + 3 + len(body)
        for blob in extra:
            cursor = -(-cursor // 16) * 16
            subs.append(cursor)
            self.put(cursor, blob)
            cursor += len(blob)
        return self.container(0, address, subs, size=cursor - address)

    def channels(
        self, records: list[tuple[int, int]], address: int = 0x90
    ) -> MemoryBuilder:
        """The channel array in slot 2: list header at +0x10, records at +0x1C."""
        first = address + 0x1C
        size = first + 14 * len(records) - address
        self.section(address, DATA, b"", slot=2, size=size)
        self.put(address + 0x10, b"\x02\xff" + len(records).to_bytes(2))
        for index, (area, channel) in enumerate(records):
            record = b"\xff" * 4 + b"\xfd" + area.to_bytes(2) + channel.to_bytes(2)
            self.put(first + 14 * index, record + b"\xff" * 3 + b"\x00\x00")
        return self

    def buttons(
        self, address: int, programs: list[list[bytes | None]], flags: int = 0xFE
    ) -> MemoryBuilder:
        """Button container in slot 3; each button has up to 4 event programs."""
        sub = address + 0x10
        table = sub + 0x20
        code = table + 9 * len(programs)
        records = b""
        for events in programs:
            record = bytes((flags,))
            for program in (*events, None, None, None, None)[:4]:
                if program is None:
                    record += b"\xff\xff"
                    continue
                record += code.to_bytes(2)
                self.put(code, program)
                code += len(program)
            records += record
        self.put(sub, b"\x02" + (code - sub).to_bytes(2))
        self.put(sub + 0x10, b"\x01\xff" + len(programs).to_bytes(2))
        self.put(table, records)
        # System Builder rounds the container up to 16 bytes.
        return self.container(3, address, [sub], size=-(-(code - address) // 16) * 16)

    def indicators(self, address: int, records: list[bytes]) -> MemoryBuilder:
        sub = address + 0x10
        self.put(sub, b"\x01\x00\x38" + len(records).to_bytes(2) + b"\xfe\xff\xff")
        self.put(sub + 8, b"".join(records))
        return self.container(4, address, [sub], size=0x50)

    def tasks(
        self,
        slot: int,
        address: int,
        programs: list[bytes | None],
        count: int = 64,
        listeners: list[bytes] = (),  # type: ignore[assignment]
    ) -> MemoryBuilder:
        """A task section, laid out as System Builder does.

        At +0x10: ``01 ff``, then pointers to the listener list (+0x20 here),
        the task table header (after the listeners) and the code, which
        starts with a one-byte startup program; the tasks follow.
        """
        listener_list = address + 0x20
        self.put(listener_list, b"\xff" + len(listeners).to_bytes(2))
        for index, entry in enumerate(listeners):
            self.put(listener_list + 0x10 + 16 * index, entry.ljust(16, b"\xff"))
        header = listener_list + 0x10 + 16 * len(listeners)
        table = header + 0x10
        start = table + 2 * count
        self.put(start, END)  # the startup program, as System Builder writes it
        code = start + 1
        pointers = b""
        for index in range(count):
            program = programs[index] if index < len(programs) else END
            if program is None:
                pointers += b"\xff\xff"
                continue
            pointers += code.to_bytes(2)
            self.put(code, program)
            code += len(program)
        self.section(address, LIST, b"", slot=slot, size=code - address)
        self.put(address + 0x10, b"\x01\xff" + listener_list.to_bytes(2))
        self.put(address + 0x14, header.to_bytes(2) + start.to_bytes(2))
        self.put(header, b"\xff" + count.to_bytes(2))
        self.put(table, pointers)
        return self

    def sensor_settings(
        self,
        presets: list[tuple[int, int, bytes | None, bytes | None]],
        *,
        address: int = 0x0220,
        led: int = 0xFC,
        timeout: int = 120,
        action_delay: int = 10,
        resend_inhibit: int = 30,
    ) -> MemoryBuilder:
        """The sensor settings section in slot 4, with its per-preset table.

        Each preset is (flags, timeout, on-motion program, on-no-motion
        program); a None program is stored as 0xFFFF.
        """
        table = address + 0x20
        code = table + 7 * len(presets)
        for index, (flags, preset_timeout, motion, no_motion) in enumerate(presets):
            record = bytes((flags,)) + preset_timeout.to_bytes(2)
            for program in (motion, no_motion):
                if program is None:
                    record += b"\xff\xff"
                    continue
                record += code.to_bytes(2)
                self.put(code, program)
                code += len(program)
            self.put(table + 7 * index, record)
        self.section(address, LIST, b"", slot=4, size=code - address)
        self.put(address + 3, bytes((led,)))
        self.put(address + 8, timeout.to_bytes(2))
        self.put(address + 0x10, b"\x01\xfc" + len(presets).to_bytes(2))
        self.put(address + 0x18, bytes((action_delay, resend_inhibit)))
        return self

    def light_section(
        self, bands: list[tuple[int, int, bytes | None]], address: int = 0x0600
    ) -> MemoryBuilder:
        """The light section in slot 5, laid out as the deck sensor's is.

        Reporting 5-30 s / 16 lux; closed loop 17 s, 15 min, 16/16 steps;
        open loop enabled, 17 s, with `bands` of (low, high, actions).
        """
        closed, open_loop = address + 0x20, address + 0x30
        records = open_loop + 0x10
        code = records + 6 * len(bands)
        for index, (low, high, program) in enumerate(bands):
            pointer = 0xFFFF
            if program is not None:
                pointer = code
                self.put(code, program)
                code += len(program)
            record = low.to_bytes(2) + pointer.to_bytes(2) + high.to_bytes(2)
            self.put(records + 6 * index, record)
        self.section(address, DATA, b"", slot=5, size=code - address)
        self.put(address + 0x0A, bytes.fromhex("05 1e 00 10"))
        self.put(
            address + 0x10, b"\x06\xfe" + closed.to_bytes(2) + open_loop.to_bytes(2)
        )
        self.put(closed, bytes.fromhex("fc 00 00 55 0f 0a 10 10"))
        self.put(open_loop, b"\xfe" + len(bands).to_bytes(2) + (17000).to_bytes(2))
        return self

    def image(self) -> Image:
        return Image(bytes(self.data))
