"""Write edited fields back into memory images."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from dynalite_eeprom import (
    Change,
    EncodeError,
    Image,
    Sensor,
    changes,
    decode,
    encode,
)

from .builder import MemoryBuilder
from .test_devices import panel, sensor


def _sensor(image: Image) -> Sensor:
    memory = decode(image)
    assert isinstance(memory, Sensor)
    return memory


@pytest.mark.parametrize("builder", [sensor, panel])
def test_unchanged_memory_round_trips(builder: type[MemoryBuilder]) -> None:
    image = builder().image()
    assert encode(decode(image), image).data == image.data


def test_motion_led_changes_one_bit() -> None:
    """System Builder's LED-only write to the hall sensor: 0x0223 fc -> f8."""
    image = sensor().image()
    memory = _sensor(image)
    memory.motion_led = False
    off = encode(memory, image)
    assert changes(image, off) == [Change(0x0223, b"\xf8")]
    assert _sensor(off).motion_led is False
    memory.motion_led = True
    assert encode(memory, off).data == image.data


def test_motion_led_keeps_the_other_bits() -> None:
    builder = sensor()
    builder.put(0x0223, b"\x00")
    image = builder.image()
    memory = _sensor(image)
    memory.motion_led = True
    assert changes(image, encode(memory, image)) == [Change(0x0223, b"\x04")]


def test_sensor_settings() -> None:
    image = sensor().image()
    memory = _sensor(image)
    memory.no_motion_timeout_s = 600
    memory.action_delay_s = 5
    memory.resend_inhibit_s = 60
    edited = encode(memory, image)
    assert changes(image, edited) == [
        Change(0x0228, (600).to_bytes(2)),
        Change(0x0238, bytes((5, 60))),
    ]
    assert _sensor(edited) == memory


def test_preset_timeouts() -> None:
    image = sensor().image()
    memory = _sensor(image)
    off, medium, low, high = memory.presets
    memory.presets = [
        off,
        replace(medium, timeout_s=45),
        replace(low, timeout_s=None),
        high,
    ]
    edited = encode(memory, image)
    assert changes(image, edited) == [
        Change(0x0248, (45).to_bytes(2)),
        Change(0x024F, b"\xff\xff"),
    ]
    assert [p.timeout_s for p in _sensor(edited).presets] == [None, 45, None, None]


def test_preset_timeout_of_0xffff_is_refused() -> None:
    image = sensor().image()
    memory = _sensor(image)
    memory.presets[1] = replace(memory.presets[1], timeout_s=0xFFFF)
    with pytest.raises(EncodeError, match="preset 2 timeout"):
        encode(memory, image)


def test_light_detector() -> None:
    image = sensor().image()
    memory = _sensor(image)
    light = memory.light
    assert light is not None
    dark, bright = light.bands
    memory.light = replace(
        light,
        reporting_min_s=10,
        reporting_max_s=60,
        reporting_delta_lux=32,
        closed_loop_update_ms=1000,
        switch_off_delay_min=30,
        decrement_steps=8,
        increment_steps=4,
        open_loop_enabled=False,
        open_loop_update_ms=5000,
        bands=[replace(dark, high_lux=150), replace(bright, low_lux=150)],
    )
    edited = encode(memory, image)
    assert changes(image, edited) == [
        Change(0x060A, bytes.fromhex("0a 3c")),
        Change(0x060D, b"\x20"),
        Change(0x0623, bytes.fromhex("05 1e")),
        Change(0x0626, bytes.fromhex("08 04")),
        Change(0x0630, b"\xff"),
        Change(0x0633, (5000).to_bytes(2)),
        Change(0x0645, b"\x96"),
        Change(0x0647, b"\x96"),
    ]
    assert _sensor(edited).light == memory.light


def test_closed_loop_update_needs_whole_units() -> None:
    image = sensor().image()
    memory = _sensor(image)
    assert memory.light is not None
    memory.light = replace(memory.light, closed_loop_update_ms=1100)
    with pytest.raises(EncodeError, match="multiple of 200 ms"):
        encode(memory, image)


def test_value_out_of_range() -> None:
    image = sensor().image()
    memory = _sensor(image)
    memory.action_delay_s = 256
    with pytest.raises(EncodeError, match="action delay: 256 doesn't fit"):
        encode(memory, image)


@pytest.mark.parametrize(
    ("stamp", "raw"),
    [
        # System Builder's three captured writes (Sydney 12:03:17 on 26 Nov,
        # 16:47:46 and 16:57:37 on 27 Nov).
        (datetime(2026, 11, 26, 1, 3, 17, tzinfo=UTC), "00 03 92 ff d5"),
        (datetime(2026, 11, 27, 5, 47, 46, tzinfo=UTC), "00 03 94 94 02"),
        (
            datetime(2026, 11, 27, 16, 57, 37, tzinfo=timezone(timedelta(hours=11))),
            "00 03 94 96 51",
        ),
        (None, "ff ff ff ff ff"),
    ],
)
def test_stamp(stamp: datetime | None, raw: str) -> None:
    image = sensor().stamp(1).image()
    memory = decode(image)
    memory.stamp = stamp
    edited = encode(memory, image)
    assert all(0x1A <= c.address and c.end <= 0x1F for c in changes(image, edited))
    assert edited.data[0x1A:0x1F] == bytes.fromhex(raw)
    assert decode(edited).stamp == stamp


@pytest.mark.parametrize(
    ("stamp", "message"),
    [
        (datetime(2026, 11, 27, 5, 47, 46), "needs a time zone"),  # noqa: DTZ001
        (datetime(2026, 11, 27, 5, 47, 46, 500, tzinfo=UTC), "whole second"),
        (datetime(2024, 12, 31, 23, 59, 59, tzinfo=UTC), "doesn't fit"),
    ],
)
def test_bad_stamp(stamp: datetime, message: str) -> None:
    image = sensor().image()
    memory = decode(image)
    memory.stamp = stamp
    with pytest.raises(EncodeError, match=message):
        encode(memory, image)


def test_fields_that_cant_be_written_are_refused() -> None:
    image = sensor().image()
    memory = _sensor(image)
    memory.text = {"D": "Renamed"}
    memory.motion_area = 27
    with pytest.raises(
        EncodeError, match="can't write these fields: text, motion_area"
    ):
        encode(memory, image)


def test_preset_program_edits_are_refused() -> None:
    image = sensor().image()
    memory = _sensor(image)
    medium = memory.presets[1]
    memory.presets[1] = replace(medium, enabled=False)
    with pytest.raises(EncodeError, match="presets"):
        encode(memory, image)


def test_raw_edits_are_refused() -> None:
    image = sensor().image()
    memory = _sensor(image)
    medium = memory.presets[1]
    memory.presets[1] = replace(medium, raw=b"\x00" * 7)
    with pytest.raises(EncodeError, match="presets"):
        encode(memory, image)


def test_band_count_edits_are_refused() -> None:
    image = sensor().image()
    memory = _sensor(image)
    assert memory.light is not None
    memory.light = replace(memory.light, bands=memory.light.bands[:1])
    with pytest.raises(EncodeError, match="light"):
        encode(memory, image)


def test_sensor_without_settings_sections() -> None:
    image = MemoryBuilder(device_code=0xB3, size=0x8000).image()
    memory = _sensor(image)
    assert encode(memory, image).data == image.data
    memory.motion_led = True
    with pytest.raises(EncodeError, match="motion_led"):
        encode(memory, image)


def test_clearing_sensor_fields_is_refused() -> None:
    image = sensor().image()
    memory = _sensor(image)
    memory.motion_led = None
    memory.no_motion_timeout_s = None
    memory.action_delay_s = None
    memory.resend_inhibit_s = None
    memory.light = None
    with pytest.raises(EncodeError, match="no_motion_timeout_s, motion_led"):
        encode(memory, image)


def test_memory_from_another_image_is_refused() -> None:
    image = sensor().image()
    other = MemoryBuilder(device_code=0xB3, box=8, size=0x8000).image()
    with pytest.raises(EncodeError, match="wasn't decoded from this image"):
        encode(decode(other), image)
    with pytest.raises(EncodeError, match="wasn't decoded from this image"):
        encode(decode(panel().image()), image)


def test_changes() -> None:
    old = Image(b"\x00" * 8)
    assert changes(old, old) == []
    new = Image(bytes.fromhex("01 00 00 02 03 00 00 04"))
    assert changes(old, new) == [
        Change(0, b"\x01"),
        Change(3, b"\x02\x03"),
        Change(7, b"\x04"),
    ]
    assert changes(old, new)[1].end == 5
    with pytest.raises(EncodeError, match="differ in size"):
        changes(old, Image(b"\x00"))


def test_unsupported_device_round_trips() -> None:
    image = MemoryBuilder(device_code=0x64).stamp(5).image()
    memory = decode(image)
    assert encode(memory, image).data == image.data
    memory.stamp = None
    assert changes(image, encode(memory, image)) == [Change(0x1A, b"\xff" * 5)]


def test_panel_channel_off_preset() -> None:
    image = panel().image()
    memory = decode(image)
    assert memory.channels[14].off_preset is None
    memory.channels[14] = replace(memory.channels[14], off_preset=4)
    result = encode(memory, image)
    assert changes(image, result) == [Change(0x90 + 0x1C + 14 * 14 + 13, b"\x04")]
    assert decode(result).channels[14].off_preset == 4
    back = decode(result)
    back.channels[14] = replace(back.channels[14], off_preset=None)
    assert encode(back, result).data == image.data


@pytest.mark.parametrize("off", [0, 255])
def test_panel_channel_off_preset_out_of_range(off: int) -> None:
    image = panel().image()
    memory = decode(image)
    memory.channels[14] = replace(memory.channels[14], off_preset=off)
    with pytest.raises(EncodeError, match=f"channel 14 off preset: {off} isn't"):
        encode(memory, image)


def test_relay_records_have_no_off_preset() -> None:
    builder = MemoryBuilder(device_code=0x4C, model_id=949, size=0x8000)
    image = builder.channels([(1, n) for n in range(1, 13)]).image()
    memory = decode(image)
    memory.channels[0] = replace(memory.channels[0], off_preset=4)
    with pytest.raises(EncodeError, match="only a panel's records have an off"):
        encode(memory, image)
