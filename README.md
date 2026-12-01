# dynalite-eeprom

Decode memory dumps of Signify Dynalite DyNet devices: what each panel button
does, which areas relay channels and sensors act on, button labels, device
names, and tasks.

An unofficial tool, not affiliated with or endorsed by Signify.

It reads and writes files only, and never talks to a bus. Make the dumps with
[dynet-cli](https://github.com/sdunster/dynet-cli)'s `dynet dump -o`, which
reads a device's whole EEPROM over the gateway.

The layout was worked out from one site's devices, matched against System
Builder's export of the same site. Every decoded field matched that export
(168 panel buttons, 36 relay channels, 12 sensors), but other models and
firmware may differ. Anything not decoded is left out or kept as raw bytes,
never guessed.

## Install

```console
$ pipx install dynalite-eeprom      # or: uv tool install dynalite-eeprom
```

It needs Python 3.13 or later. To read and write devices, also install
[dynet-cli](https://github.com/sdunster/dynet-cli) (`dynet dump`,
`dynet write`).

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

## Configuration as YAML

`export` writes everything the decoder understands about a device as a YAML
document. Edit it, then `compile` it against the dump it came from to get the
new memory image and the bytes that changed:

```console
$ dynalite-eeprom export hall.bin -o hall.yaml
$ $EDITOR hall.yaml                      # motion_led: false
$ dynalite-eeprom compile hall.yaml --base hall.bin -o hall-new.bin
0x001a: 00 03 95 f5 cf
0x0223: f8
```

The document shows the whole device, but only some settings can be written
so far (the comment at its top lists them; see Editing below). Compiling
checks itself: it exports the new image again and refuses unless that gives
back your document, naming each setting it can't write yet:

```console
$ dynalite-eeprom compile hall.yaml --base hall.bin -o hall-new.bin
dynalite-eeprom: can't write these (yet): sensor.motion_area
```

A setting the document leaves out stays as it is, so a document exported by
an older version, which shows less, still compiles. `check` lists such
settings as only on the device.

When anything changes, compiling sets the programming stamp to now, as System
Builder does on each write (`--keep-stamp` leaves it).

### Area names

Devices keep few names, so a site can keep one file of them for every
export. `areas` gathers them from the dumps' `A<area>` text (relay
controllers hold names for their areas) and, best of all, from System
Builder's logical export (File > Export > Logical), which has every area
and preset name. It reports any area two sources name differently:

```console
$ dynalite-eeprom areas dumps/*.bin --logical site_Logical.xml -o areas.yaml
dynalite-eeprom: area 28 is named logical export 'Entry/carport', 4c-015-relays-3 'Entry'
$ dynalite-eeprom export hall.bin --areas areas.yaml
...
    on_motion:
    - RecallPreset(LC=0, P=3, F=2)  // area 7 Hall: Low
```

The names only go in comments, which compiling ignores, so a named export
compiles exactly like a plain one. The file maps area numbers to a name, or
to a name and preset names: `19: {name: Office, presets: {1: High, 4:
Off}}`.

### A whole site

Keep one file per device in a folder (in version control, say), and the
commands work on folders too. `export -d` writes one file per dump, named
like the dump; `check` matches config files to dumps by device and lists
what differs, so a fresh dump of the site shows any device changed since
(by System Builder, say) and what changed on it:

```console
$ dynalite-eeprom export dumps/*.bin --areas areas.yaml -d site
$ dynalite-eeprom check site fresh-dumps
0xfd box 21 (Ensuite): fd-021-ensuite.yaml differs from fd-021-ensuite.bin
  programmed: None in the file, '2026-11-28T21:51:34+00:00' on the device
  panel.indicators[5].lights: False in the file, True on the device
44 of 45 devices match their config files
```

Comments, labels in programs, and a function against the programs it
expands to don't count as differences. `check` exits with 2 when anything
differs, or a file or dump has no partner, and folders can hold other YAML
files (such as `areas.yaml`). `compile` takes a folder of dumps as its base
and writes an image, into `-d DIR`, for each device whose file changes it,
with what changed:

```console
$ dynalite-eeprom compile site --base fresh-dumps -d images
fd-023-pantry.yaml (0xfd box 23): wrote images/fd-023-pantry.bin
  panel.buttons[1].label: 'Low' in the file, None on the device
  0x001c: 98 d3 d1
  0x3a22: 2b
  0x3a43: 53 57 32 3d 4c 6f 77 00
1 of 45 devices change
```

Compiling a folder makes each device match its file, so a setting changed
on a device since the file was exported is put back: run `check` first.

### Programs and button functions

Programs (button events, tasks, sensor actions) are written in System
Builder's task syntax where it has one, with labels for branch targets:

```yaml
events:
  hold:
  - LDA ^26[LC14]  // area 2
  - BNE L1
  - RampToLevel(LC=14, L=100%, T=5)  // area 2
  - Null
  - 'L1: LDA ^42[LC14]  // area 2'
  ...
tasks:
- number: 1
  program:
  - Preset(A=19, P=3, F=1.5)
  - Delay(2.5)
  - 'Null'
```

The text is lossless: `dynalite_eeprom.syntax.assemble` turns it back into
exactly the bytes it came from. Instructions that act on the panel's own
logical channels have no text form in System Builder, so they're this
package's own: `RecallPreset(LC=…)`, `RampToLevel`, `StopFade`,
`PresetToArea(A=…)` (System Builder's "Preset To Area" action), and port
reads such as `LDA ^26[LC14]`. Bytes the disassembler doesn't know are kept
as `Raw(…)`.

A button set up with one of System Builder's button functions is shown as
that function instead of its programs:

```yaml
function: {name: TogglePreset, area: 144, on_preset: 1, off_preset: 4, fade: 0, lc: 16}
```

Known functions: `RecallUserPreset`, `TogglePreset`, `OneTouchRampOnly`,
`LocalTaskControl` and `TaskControl` (a task on another device, such as a
PDEG: `{name: TaskControl, device: 0xdc, box: 90, task: 2, action:
start}`; actions `start`, `stop`, `pause`, `resume`). A function is only
shown when expanding it gives back exactly the button's programs. At the
test site that's every button System Builder's export gives one of these
functions (160 buttons), with the export's settings.

Panel buttons are writable: give each a `function`, or `events` with a
program per event (press, short press, hold, release), and set `flags`.
Compiling lays the programs out the way System Builder does (see
`dynalite_eeprom.link`): back to back after the button table, in button and
event order, with the pointers and section sizes rewritten, and the section
padded to 16 bytes. Unchanged buttons give back the identical bytes (every
panel at the test site), so a write changes only what differs, plus any
programs that move. A program that branches to a fixed address instead of a
label, or holds `Raw(…)` bytes, can't be moved.

A button's `join` is the join of its two channel records (System Builder's
button "Join"), writable. It's not the function's `join`, which is the
program's flags byte (see `dynet_mute` below).

`enable_when_panel_disabled` is System Builder's button setting of that
name (bit 1 of `flags`). System Builder also changes the button's indicator
mode when it sets it (`0x30` to `0x33` on a recall button); compiling
leaves the indicator as it is. A function's `dynet_mute: true` is System
Builder's "DyNet mute": the button still acts on the panel but sends
nothing on DyNet. In programs it's bit 5 of the flags byte that the syntax
shows as `J=` (0xdf); that byte isn't a join, though its other bits are
still shown as one.

A button's target is writable: the `area` (and `channel`, if not all
channels) in its `function`, or at the button's own level for a button with
programs (which reach it as `LC<n>`). Each button has its own channel
record, and System Builder keeps a second copy of it (button n uses records
13 + n and 109 + n on every panel at the test site); compiling writes both,
and refuses on a panel where they don't pair. `channels` doesn't list those
records, since the buttons show them.

Indicators follow the buttons. When a button's `function` changes (or a
button with programs is given one), compiling gives its indicator what
System Builder gives that function: the mode (0x30 recall preset, 0x70
toggle, 0x4f one-touch ramp, 0xff task) and the preset it follows (the
preset, or the off preset for a toggle or ramp). Every function button at
the test site matches, apart from an option byte on two toggles. A button
given `events` keeps its indicator. A toggle or ramp also gets its off
preset in both of its channel records (byte 13), as System Builder writes
it: the panel uses it to know the area is off, and without it a toggle
only ever sends the off preset. An indicator's `mode` and `preset` can
also be edited in `panel.indicators`, and an edit there wins.

Each indicator also shows, writable: `led` (System Builder's "LED"
setting), `lights` (byte 0 bit 0: when it's false the indicator never
lights, and System Builder doesn't show this bit), and `active_level` and
`inactive_level`, the brightness while active and inactive (System Builder
gives `100%` and 7 %, stored as `0x11`), and `fade_s`, the LED's fade time
(0 to 2.55 s, in steps of 10 ms). Levels are written like program levels: a
percentage where it's exact, otherwise the raw byte. System Builder's own
percentages for these levels aren't linear (its 99 % is `0xfd`), so copy
its bytes rather than its percentages.

Panel tasks are writable too: `panel.tasks` lists each task's number (1-64)
and program, and unlisted tasks are left empty. They're laid out as System
Builder does: the startup program, then tasks 1-64 back to back, with the
64-entry table it creates the first time a panel gets a task.

Names are writable too: the device's `name`, each button's `label` and each
task's `name`. `text` holds the device's other `key=value` strings (such as
relay controllers' area names), which can be changed, added or removed.
`null` leaves a name as it is; `""` empties it. The strings are stored
sorted, as System Builder does, and anything after them in the text section
moves along unchanged. A gateway's text is never rewritten: its section
holds more than names.

A panel's `proximity_timeout_s`, `lightwash` (on or off) and
`lightwash_area` are writable. The Lightwash area is also the `lightwash`
record in `channels`: edit either one (or both, to the same area).

A panel's temperature sensor is writable: `panel.temperature`'s `control`
(bit 0 of `flags`), `respond` ("Respond to temperature requests", a flag in
the panel's `temperature` channel record), `offset_c` ("Measured
temperature offset", 0 to 12.7 °C; negative offsets are shown but can't be
written until one has been checked against System Builder),
`broadcast` (System Builder's "Broadcast temperature", bit 1 of `flags`),
`min_trigger_s` and `max_trigger_s` (the shortest and longest time between
reports) and `delta_c` (the change that triggers a report, in steps of
0.1 °C). The other `flags` bits are shown for reference only. The sensor's
logical area, channel and join are the `temperature` record in `channels`.

`settings` holds System Builder's Device Properties shared by panels,
sensors and relay controllers: `startup_preset` (`previous`, `panic` or a
preset number), `start_delay_s` (read-only), `area_zero_transmit`,
`default_dynet2` and `area_link_optional_opcodes`. On panels all but the
start delay are writable; on sensors the start-up preset; on relay
controllers all but the start delay (they have no start-up preset).

`channels` lists the device's logical channel records: what each feature
or button acts on. Each record's `area`, logical `channel` and `join` are
writable. `role` names the records whose use is known: on panels `native`
(the panel's own logical address), `lightwash` and `temperature`; on
sensors `motion`, `light` (the light detector's address; its area and
join are also in the two `light offset row` records, which hold the offset
rows' channels), `IR temperature` and `day rhythm 1`-`5`. Records shown
elsewhere (relay outputs, button targets) aren't listed.

Relay controllers' outputs are writable: each output's `area`, logical
`channel` and `join`, written in place in its channel record (the record's
other bytes, such as System Builder's "duplicate" flag, stay as they are),
and its settings record: `switching`, `min_level_pct` and `max_level_pct`
(as System Builder writes them, floor(% x 2.54)), `on_delay_s` and
`off_delay_s`. `name` (System Builder's channel name) is read-only. Area
names are the `A<area>` keys in `text`.

`sensor.light` shows and writes the light detector: `reporting` and
`measurement`; the closed loop's `control`, `presets_wraparound`,
`proceed_if_level_unknown`, `load_shedding`, `dead_zone_lux` (steps of 10),
`day_rhythm_curve` (null, or the curve from 1), the two `offset_rows` and
each `closed_loop_presets` entry (not how many there are). Levels there are
whole percentages as System Builder shows them: it writes floor(% x 2.54)
and shows the byte rounded up, and an unchanged percentage keeps its byte.

A sensor's `day_rhythm_areas` are writable; each is also a `day rhythm`
record in `channels`, so edit either one (or both, to the same area).
`sensor.ir` is writable: `enabled`, the preset, switching and ramping fades,
`ramp_wait_s`, `off_preset`, `temperature_midpoint_c`, `rc5_group` (a
letter) and `ramp_down_level`. A new ramp-down level is given as its byte,
such as `0x65`, because System Builder's percentages for it don't follow a
simple scale (its 30 % is `0x4b`, its 40 % `0x65`).

`sensor.metrics` lists the statistics a sensor reports on the bus
(System Builder's Metrics tab: type, detection and reporting periods); add,
change or remove entries.

A sensor's motion `presets`, light `bands` and `closed_loop_presets` can be
added (at the end) or removed (from the end), as System Builder does: a new
motion preset is blank (set it up as above), a new band covers 0-65535 lux
with no action, and a new closed-loop preset gets System Builder's
defaults. The records and programs are laid out again (the open-loop part
moves after the closed-loop presets), and compiling System Builder's own
changes this way gives its bytes.

Sensor programs are writable: each set-up preset's `on_motion` and
`on_no_motion`, and each light band's `actions` (`null` for no action).
System Builder packs them straight after the preset (or band) records, in
order, and the section ends at the last program byte; every sensor at the
test site relinks to the same bytes. A sensor is only relinked when a
program changes.

A preset's `enabled` is writable too, as System Builder's "disable
actions": one bit in the preset's flags, with its timeout and programs
kept, so enabling it again restores what it did. A preset that was never
set up (its record blank, shown as just `enabled: false`) is set up by
giving it `enabled: true`, a `timeout_s` and its programs, as System
Builder does (`flags` 0xfe, "no delay", unless given). 

A panel's listeners start or stop a task when a matching message arrives.
They're written in System Builder's syntax, `{task: 1, listen: 'Start(A=241,
P=1)'}`, `Stop(…)` likewise, or a 7-byte pattern with `x` for any value:
`Start(0x1c, 0xf3, x, 0x63, x, x, 0xff)`. A text listener has no syntax
here (its pattern text hasn't been found) and shows as `{raw: …}`, which
is kept as it is. Listeners can be added, changed or removed; the task
table and code move along. System Builder's documentation suggests about
six listeners per device. A gateway's listeners are read-only.

Area cascading (System Builder's "Corridor Linking": a corridor stays lit
while a room off it is in use) is shown as `area_cascading`. Each record's
`timeout_s` or `heartbeat_s` is writable, and so is its `program` as long
as it keeps its length (a different preset or fade, say); other edits,
such as the preset ranges or adding records, are refused for now. The
parent area's device has an `unoccupied` record (after `timeout_s` without
a heartbeat while at `presets`, run `program`) and an `occupied` one (on a
heartbeat while at `presets`). Each child area's device has a `child`
record: while the child is at one of `presets`, it sends Area Cascading
Synchronise for `parent_area` every `heartbeat_s`.

Like the dumps, the documents describe a real site: keep them out of public
places.

## Editing

`encode` writes edited fields back into the image they were decoded from,
and `changes` lists the byte ranges that differ, which is all a write to the
device needs to send:

```python
from dynalite_eeprom import Image, Sensor, changes, decode, encode

image = Image.from_file("hall.bin")
memory = decode(image)
assert isinstance(memory, Sensor)
memory.motion_led = False
for change in changes(image, encode(memory, image)):
    print(f"0x{change.address:04x}: {change.data.hex(' ')}")  # 0x0223: f8
```

Nothing is rebuilt from scratch: bytes the decoder doesn't understand stay
as read. `encode` decodes its result and raises `EncodeError` unless that
gives back exactly the edited memory, so an edit to a field it can't write
yet is refused rather than lost. Writable so far: the programming stamp on
every device; every device's channel records' area, logical channel and
join; panel
buttons (through the YAML configuration); panel indicators' mode, option
byte, preset, LED flags and brightness levels; the panel temperature
sensor's broadcast flag, trigger times and delta; and on sensors
the motion LED, the no-motion timeouts (global and per preset), the action
delay, the resend inhibit period, whether each preset's actions are enabled,
and the light detector's settings and band
limits (sensor programs are laid out by `link_sensor_presets` and
`link_light_bands`, through the YAML configuration). Unchanged memory encodes to the
identical bytes for every device at the test site.

This package doesn't write to devices. Check the result before sending it,
and keep the dump it came from so the device can be restored.

## What it decodes

| Device | Decoded |
|---|---|
| All but the DALI controller | Header (device code, box, firmware, model ID, PCB version), the time System Builder last wrote it, the section directory, name and other `key=value` text |
| Antumbra panels (0xfd) | Each button's programs per event, with logical channels resolved to areas; button labels; indicator mode, preset, LED flags and brightness; local tasks |
| Relay controllers (0x4c) | Each output's area and logical channel, with area names |
| Sensors (0xb3) | Motion area, timeouts, motion LED, each preset's on motion / no motion programs, light detector settings and bands with their actions |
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
