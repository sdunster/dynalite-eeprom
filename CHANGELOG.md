# Changelog

## 0.7.0 (2026-12-05)

The YAML gains keys, so this is a minor release; documents exported by
0.6.0 still compile, to the same bytes.

- Sensors show their task section (slot 19, laid out as a panel's) as
  `sensor.tasks` and `sensor.listeners`, and `show` lists them. Every
  sensor at the test site has an empty one. Documents exported before
  this still compile; `check` lists the two new keys as only on the device
  until they're exported again.
- Sensor tasks (number and program) and listeners are writable, with the
  panels' linker, which must fit them before the next section (0x3000 on
  the test site's sensors, leaving about 3.8 KiB). On 2026-12-05 a task
  written to a DUS360CR ran on a Start Task (physical 0x10) and on its
  listener, and compiling that edit from YAML gives the bytes that were
  written. Task names stay read-only. A document without `tasks` or
  `listeners` keeps the device's own.

## 0.6.0 (2026-12-01)

From a second round of System Builder changes on the test site. The YAML
gains keys, so this is a minor release; documents exported by 0.5.0 still
compile, to the same bytes.

- Fix: `sensor.ir` showed the switching and ramping fades swapped
  (switching is +0x19, ramping +0x16, placed by System Builder changes on
  2026-12-01). Both were read-only, so nothing was written wrongly. They're
  writable now, so **export a sensor again before editing it**: a 0.5.0
  document lists the two swapped, and compiling it would swap them on a
  sensor whose two fades differ (none at the test site do).
- Every IR setting is writable: `enabled`, the switching and ramping fades,
  `ramp_wait_s`, `off_preset` and the new `temperature_midpoint_c`, each
  placed by a System Builder change.
- Relay controllers: each output's settings record (slot 4) is decoded:
  `name`, and writable `switching`, `min_level_pct`, `max_level_pct`,
  `on_delay_s` and `off_delay_s`. Their `settings` (area zero transmit,
  default to DyNet2, area link) are writable, as on panels.
- Area cascading: each record's `timeout_s` or `heartbeat_s` is writable,
  and its `program` when it keeps its length (a different preset or fade),
  as System Builder changed them on a panel (2026-12-01).
- Sensors: motion presets, light bands, closed-loop presets and metrics
  can be added or removed at the end of their lists. Compiling System
  Builder's own changes (2026-12-01: a fifth motion preset, a band, a
  closed-loop preset, which moves the open-loop part) gives its bytes.
- Panel buttons show and write `join`, the join of the button's two channel
  records (System Builder's button "Join").

## 0.5.0 (2026-12-01)

Most of what System Builder shows for panels and sensors is now decoded,
and most of it writable, from controlled System Builder changes on the
test site (each written and reverted, captured on the bus). The YAML
gains keys, so this is a minor release. Documents exported by 0.4.x still
compile, to the same bytes.

- **Documents can leave settings out.** A key a document doesn't have now
  means "leave it as it is", so files exported by an older version (which
  show less) still compile. `check` still lists such settings, as only on
  the device; export again to get the new keys.
- **Channel records:** each `channels` entry shows its `join` (byte 9) and,
  where known, a read-only `role` (panels: native, lightwash, temperature;
  sensors: motion, light and its offset rows, IR temperature, day rhythms).
  Area, channel and join are writable on every device type, sensors
  included. Relay outputs show and write `join` too.
- **`settings`** (new, panels, sensors and relay controllers):
  `startup_preset` (`previous`, `panic` or a preset), `start_delay_s`
  (read-only), `area_zero_transmit`, `default_dynet2` and
  `area_link_optional_opcodes`. Writable on panels; on sensors only the
  start-up preset; read-only on relay controllers.
- **Panels:** `temperature` gains `control`, `respond` and `offset_c`
  (0 to 12.7 °C written; negative offsets are shown but refused for now),
  and `broadcast`, `min_trigger_s`, `max_trigger_s` and `delta_c` are
  writable. `proximity_timeout_s`, `lightwash` and `lightwash_area` are
  writable (the Lightwash area is also its channel record: edit either).
  Indicators gain a writable `fade_s` (LED fade time). Buttons show and
  write `enable_when_panel_disabled`, and a function's `dynet_mute: true`
  (System Builder's "DyNet mute": bit 5 of the program byte shown as `J=`,
  which is a flags byte, not the join) replaces `join: 0xdf`. Tested on
  hardware: respond off and DyNet mute.
- **Sensors:** `sensor.ir` (fades, ramp wait, off preset, ramp-down level,
  and the new `rc5_group`) and `sensor.day_rhythm_areas` are decoded; the
  day rhythm areas, IR preset fade, ramp-down level (given as a byte when
  changed) and RC5 group are writable. `sensor.light` gains `reporting`,
  `measurement`, the closed loop's `control`, `presets_wraparound`,
  `proceed_if_level_unknown`, `load_shedding`, `dead_zone_lux` and
  `day_rhythm_curve`, the two `offset_rows` and `closed_loop_presets`, all
  writable (not the number of closed-loop presets). A preset's `enabled` is
  writable as System Builder's "disable actions", keeping its programs, and
  a never-used preset can be set up (`enabled: true`, `timeout_s` and its
  programs). `sensor.metrics` lists the Metrics tab, read-only. Tested on
  hardware: reporting and setting up a preset.
- Buttons that start, stop, pause or resume a task on another device (a
  PDEG, say) show as the `TaskControl` function: `{name: TaskControl,
  device: 0xdc, box: 90, task: 2, action: start}`, System Builder's
  TaskControlFunction. It's writable like the other functions, and gets
  the indicator System Builder gives it (none). Such buttons' YAML changes
  from `events` to `function`; a document with the old `events` still
  compiles to the same bytes, and `check` doesn't count the difference.
- Fix: a `delta_c` with float rounding error (0.1 + 0.2) was refused.

## 0.4.1 (2026-11-30)

- Whole sites: `export FILE… -d DIR` exports several dumps, one file
  each; `compile CONFIG… --base DIR -d OUT` compiles several files (or
  folders of them) against a folder of dumps, matched by device, writing
  images only for the devices that change and listing what changes; and the
  new `check PATH…` compares config files with dumps and lists what
  differs (exit status 2), for finding drift. New `config.compare` and
  `Difference`.
- Fix: an export made with `--areas` didn't compile on a device with area
  cascading: the area names in its programs' comments counted as edits.

## 0.4.0 (2026-11-29)

The YAML output changed: each indicator in `panel.indicators` has four new
keys, so export again from a dump before editing.

- Indicators show and write `led` (System Builder's "LED" setting, byte 0
  bit 7), `lights` (byte 0 bit 0: when clear the indicator never lights,
  tested on hardware; System Builder doesn't show it), and `active_level`
  and `inactive_level` (bytes 4 and 2). `Indicator` has the same four new
  fields, `show` notes an indicator whose LED is disabled or never lights,
  and `syntax.parse_level` is public.
- Sensor programs are writable: each enabled preset's `on_motion` and
  `on_no_motion`, and each light band's `actions`, laid out as System
  Builder does (new `link.link_sensor_presets` and
  `link.link_light_bands`). A sensor is only relinked when one of its
  programs changes. A document with the wrong number of presets or bands is
  now refused with that message rather than listed as unwritable.
- Listeners are shown in System Builder's syntax (`listen: Start(A=241,
  P=1)`, `Stop(…)`, or the 7-byte form with `x` wildcards), or as a `raw`
  entry when there is no syntax for it (text listeners). They replace the
  `kind`/`mask`/`pattern` fields. On panels they're writable: listeners
  can be added, changed or removed, and the task table and code move to
  follow them as System Builder lays them out (`link_tasks` takes a new
  `listeners` argument). New module `listeners` (`format_listener`,
  `parse_listener`, `entry`).
- Area names for a whole site: `dynalite-eeprom areas` gathers them from
  dumps' `A<area>` text and System Builder's logical export into one YAML
  file, reporting areas named differently, and `export --areas FILE` names
  the areas and presets programs act on in their comments. New module
  `site`; `format_program`, `to_config` and `export` take optional names.
- Area cascading (System Builder's "Corridor Linking") is decoded on
  panels and sensors: `area_cascading` in the YAML (read-only, and only
  when a device has some), `cascading` on the decoded memory (new
  `CascadeRecord`), and lines in `show`. A parent area's device holds an
  `unoccupied` record (occupation timeout, the presets it applies at, and
  the program that recalls the unoccupied preset) and an `occupied` one;
  each child's device holds a `child` record (heartbeat timer, its occupied
  presets, and the parent's logical channel).
- A panel's temperature sensor settings are decoded: `panel.temperature`
  in the YAML (read-only: `broadcast`, `flags`, `min_trigger_s`,
  `max_trigger_s`, `delta_c`), `Panel.temperature` (new
  `PanelTemperature`), and a line in `show`.
- A panel's proximity sensor timeout (`panel.proximity_timeout_s`, slot 6
  +0x16) and Lightwash area (`panel.lightwash_area`, channel record 2) are
  shown, read-only; `Panel.proximity_timeout_s`, and a line in `show`.
- A panel's Lightwash setting (`panel.lightwash`, slot 5 +0x19 bit 0
  clear = enabled) is shown, read-only; `Panel.lightwash`.
- A gateway's tasks compare as assembled programs, so comments in them no
  longer count as edits.

## 0.3.0 (2026-11-29)

The YAML output changed (see below), so export again from a dump before
editing: a document exported by 0.2.0 may be refused. Compile now writes
more bytes for a button whose function changes (its indicator and its
channel records' off preset), as System Builder does. All of this was
tested on hardware.

- Indicators follow the button functions: when a button's `function`
  changes, compiling gives its indicator the mode and preset System Builder
  gives that function (before, an indicator kept following the old preset).
  `panel.indicators` `mode` and `preset` are writable too. `Indicator` has a
  new `option` field (byte 5), which `encode` can write.
- A button made a toggle or one-touch ramp now works: its two channel
  records get its off preset (byte 13), which the panel needs to know when
  the area is off. Without it, every press sent the off preset. Other
  functions get none. `Channel` has a new `off_preset` field, which
  `encode` writes on panels.
- Panel buttons can be pointed at another area: change the `area` (and
  `channel`) in a button's `function`, or at the button's level for a
  button with programs. Both of the button's channel records (13 + n and
  109 + n) are written, as System Builder does. `channels` no longer lists
  those records. The area no longer has to match the old one.
- Relay controller outputs' `area` and `channel` are writable in the YAML
  configuration. Outputs no longer show `area_name` (it's the text's
  `A<area>` key, shown and edited in `text`), and `channels` lists only the
  records that aren't outputs.

## 0.2.0 (2026-11-28)

- Names are writable in the YAML configuration: the device `name`, button
  `label`s, task `name`s, and the other `text` keys. `text` now shows only
  the keys that aren't shown elsewhere. `link_text` rewrites the text
  section as System Builder lays it out; every device at the test site
  relinks to identical bytes. Gateways' text isn't written.
- A button's empty label is now `""` rather than `None` (no label at all is
  still `None`).
- The task linker keeps a task table entry that points nowhere (0xFFFF)
  unless that task is given a program.

## 0.1.0 (2026-11-28)

First release: decode DyNet device memory dumps, show them as YAML, and
compile edited YAML back into a memory image to write with `dynet write`.

- First version: decodes the shared container format (header, programming
  stamp, section directory, text), Antumbra panel buttons (programs per
  event, channels resolved to areas, labels, indicators, local tasks), relay
  controller outputs, sensor settings and PDEG tasks. JSON output with
  `--json`. Undecoded text sub-sections, which can hold credentials, are
  never shown.
- `encode` writes edited fields back into the image they were decoded from,
  keeping every byte it doesn't understand, and refuses edits it can't write.
  `changes` lists the byte runs that differ. Writable: the programming stamp,
  and sensor settings (motion LED, timeouts, action delay, resend inhibit,
  light detector settings and band limits).
- Configuration as YAML: `dynalite-eeprom export FILE` writes a device's
  configuration, and `dynalite-eeprom compile CONFIG --base FILE -o OUT`
  applies an edited one to its dump, sets the stamp, and lists the changed
  bytes. Edits that can't be written yet are refused by path. The old
  `dynalite-eeprom FILE…` still works (now also `show`). Depends on PyYAML.
- Programs as text in System Builder's task syntax, with labels
  (`dynalite_eeprom.syntax`: `format_program`, and `assemble`, which gives
  back the exact bytes). The YAML export uses it.
- Button functions (`dynalite_eeprom.functions`): `recognise` shows a button
  as System Builder's `RecallUserPreset`, `TogglePreset`, `OneTouchRampOnly`
  or `LocalTaskControl` with its settings, only when `expand` gives back the
  button's exact programs.
- Panel buttons are writable in the YAML configuration: a `function` or
  `events` programs, and `flags`. `dynalite_eeprom.link.link_buttons` lays
  the programs out as System Builder does and rewrites pointers and sizes;
  every panel at the test site relinks to identical bytes. Programs that
  branch to fixed addresses or hold undecoded bytes aren't moved.
- Decodes `ab`, System Builder's "Preset To Area" button action, as
  `PresetToArea(A=…, P=…, F=…)` (confirmed on hardware and in System
  Builder's Action Chain Editor). The rumpus TV button now decodes fully.
- A button program's undecoded bytes now stop where the next program
  starts, rather than always showing 16 bytes.
- Panel tasks are writable in the YAML configuration (`link_tasks`). Every
  panel at the test site, and every dump from the task probes, relinks to
  identical bytes. A task's program now covers its whole slot, so an extra
  end byte System Builder sometimes leaves shows as a second `Null`.
