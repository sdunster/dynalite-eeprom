# dynalite-eeprom

Decode memory dumps of Signify Dynalite DyNet devices: what each panel button
does, which areas relay channels and sensors act on, button labels, device
names, and tasks.

An unofficial tool, not affiliated with or endorsed by Signify.

It reads files only, and never talks to a bus. Make the dumps with
[dynet-cli](https://github.com/sdunster/dynet-cli)'s `dynet dump -o`, which
reads a device's whole EEPROM over the gateway.

The layout was worked out from one site's devices, matched against System
Builder's export of the same site. Every decoded field matched that export
(168 panel buttons, 36 relay channels, 12 sensors), but other models and
firmware may differ. Anything not decoded is left out or kept as raw bytes,
never guessed.

## Use

```console
$ dynet dump 0xfd:51 -o rumpus.bin
$ dynalite-eeprom rumpus.bin
device 0xfd box 51 'Rumpus': model 864, firmware 3.23, PCB 2.3, 64 KiB read
programmed: no stamp
button 1 (Medium):
  on press:
    0x21b6  recall preset 2 on area 8 all channels, fade 1 s, join 0xff
    0x21c2  end
button 3 (Curtains):
  on press:
    0x21d0  if [40 1a 10 55] goto 0x21e5
    0x21d8  recall preset 1 on area 144 all channels, fade 0 s, join 0xff
    0x21e4  end
    0x21e5  recall preset 4 on area 144 all channels, fade 0 s, join 0xff
    0x21f1  end
…
```

`--json` prints the same as JSON, with raw bytes as hex. Several files can be
given at once.

From Python:

```python
from dynalite_eeprom import Image, Panel, decode, describe

memory = decode(Image.from_file("rumpus.bin"))
if isinstance(memory, Panel):
    for button in memory.buttons:
        for event in button.events:
            for instruction in event.program:
                print(button.number, event.name, describe(instruction, memory.channels))
```

## What it decodes

| Device | Decoded |
|---|---|
| All but the DALI controller | Header (device code, box, firmware, model ID, PCB version), the time System Builder last wrote it, the section directory, name and other `key=value` text |
| Antumbra panels (0xfd) | Each button's programs per event, with logical channels resolved to areas; button labels; indicator mode and preset; local tasks |
| Relay controllers (0x4c) | Each output's area and logical channel, with area names |
| Sensors (0xb3) | Motion area, no-motion timeout, motion LED, light detector band count |
| PDEG gateways (0xdc) | Tasks, with their names |
| DALI controllers (0x64), others | Header only: their layout is different |

Button programs are a small bytecode: recall preset, ramp to level, stop
fade, conditional jump, run local task and send packet. Conditions aren't
decoded yet, and are shown as raw bytes. The four event slots are labelled
press, short press, hold and release; that's inferred from which buttons use
them, and not confirmed.

## The memory layout

Panels, sensors, relay controllers and PDEGs share one container format:

- **Header:** a 10-byte header at 0x00.
- **Programming stamp:** at 0x1A, `00` then seconds since 2025-01-01 UTC.
- **Section directory:** 24 16-bit pointers at 0x20.
- **Sections:** each starts with a type byte and its own 16-bit size.

The workspace notes this was written from (`EEPROM-FINDINGS.md`) cover the
details, the evidence and what's still unknown.

## Credentials

A PDEG's text section also holds XML and strings that look like keys or
credentials. dynalite-eeprom only decodes the first text sub-section, which
holds the `key=value` strings. For the others it shows the address and size,
never their contents. Treat the dump files themselves as sensitive.

## Development

```sh
uv sync
uv run pytest --cov
uv run ruff check && uv run ruff format --check && uv run mypy
```

The tests build synthetic memory images (`tests/builder.py`), so no real
site's data is in the repository. To check against real dumps, point
`DYNALITE_EEPROM_SITE` at a folder with the `*.bin` files (named like
`fd-023-pantry.bin`) and System Builder's `*Devices.xml` export:

```sh
DYNALITE_EEPROM_SITE=~/site uv run pytest tests/test_site.py
```

## Licence

MIT
