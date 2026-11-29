"""A site's area names: one shared file for every device's export.

Devices keep few names: relay controllers (and the DALI controller) hold
``A<area>`` names for the areas their channels are in, and nothing holds
preset names. System Builder's project has them all, and its logical export
(File > Export > Logical) lists every area with its presets. `gather`
merges the two into one table, and `export --areas` uses it to name the
areas and presets that programs act on, in their comments.

The file is YAML, one entry per area::

    19:
      name: Office
      presets: {1: High, 2: Medium, 3: Low, 4: Off}
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import yaml

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from .devices import DeviceMemory


@dataclass(frozen=True, slots=True)
class AreaName:
    """An area's name, and the names of its presets (numbered from 1)."""

    name: str
    presets: Mapping[int, str] = field(default_factory=dict)


type AreaNames = Mapping[int, AreaName]
"""Area names by area number."""


class SiteError(ValueError):
    """An area names file or export that can't be read."""


@dataclass(frozen=True, slots=True)
class Conflict:
    """An area that two sources name differently."""

    area: int
    names: Mapping[str, str]
    """The name each source gives, by source."""


def from_devices(
    devices: Iterable[tuple[str, DeviceMemory]],
) -> dict[str, dict[int, str]]:
    """Return the ``A<area>`` names each device holds, by device label."""
    return {
        label: {
            int(key[1:]): value
            for key, value in memory.text.items()
            if key[:1] == "A" and key[1:].isdigit()
        }
        for label, memory in devices
    }


def from_logical_export(path: Path) -> dict[int, AreaName]:
    """Read the areas and preset names from System Builder's logical export."""
    try:
        root = ET.parse(path).getroot()  # noqa: S314 - the user's own export
    except (ET.ParseError, OSError) as error:
        msg = f"{path}: {error}"
        raise SiteError(msg) from error
    areas: dict[int, AreaName] = {}
    for area in root.iter("Area"):
        try:
            number = int(area.attrib["id"])
            presets = {
                int(preset.attrib["id"]): preset.attrib["name"]
                for preset in area.iter("Preset")
                if preset.attrib.get("name")
            }
        except (KeyError, ValueError) as error:
            msg = f"{path}: an Area without a usable id: {error}"
            raise SiteError(msg) from error
        areas[number] = AreaName(area.attrib.get("name", ""), presets)
    return areas


def gather(
    logical: Mapping[int, AreaName], devices: Mapping[str, Mapping[int, str]]
) -> tuple[dict[int, AreaName], list[Conflict]]:
    """Merge names from the logical export and from devices.

    The export's names win, since it's the project the devices were
    written from; a device that names an area differently is reported.
    """
    areas = dict(logical)
    sources: dict[int, dict[str, str]] = {
        number: {"logical export": area.name} for number, area in logical.items()
    }
    for label, names in sorted(devices.items()):
        for number, name in names.items():
            sources.setdefault(number, {})[label] = name
            if number not in areas:
                areas[number] = AreaName(name)
    conflicts = [
        Conflict(number, names)
        for number, names in sorted(sources.items())
        if len(set(names.values())) > 1
    ]
    return dict(sorted(areas.items())), conflicts


def dump_areas(areas: AreaNames) -> str:
    """Return the areas as the YAML file `load_areas` reads."""
    data = {
        number: {"name": area.name, "presets": dict(sorted(area.presets.items()))}
        if area.presets
        else {"name": area.name}
        for number, area in sorted(areas.items())
    }
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=88)


def load_areas(text: str) -> dict[int, AreaName]:
    """Read an area names file (see the module's description)."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        msg = f"not YAML: {error}"
        raise SiteError(msg) from error
    if data is None:
        return {}
    if not isinstance(data, dict):
        msg = "expected a mapping of area numbers to names"
        raise SiteError(msg)
    areas: dict[int, AreaName] = {}
    for number, item in data.items():
        if not isinstance(number, int) or isinstance(number, bool):
            msg = f"{number!r}: area numbers must be whole numbers"
            raise SiteError(msg)
        if isinstance(item, str):
            areas[number] = AreaName(item)
            continue
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            msg = f"{number}: expected a name, or a mapping with name and presets"
            raise SiteError(msg)
        presets = item.get("presets") or {}
        if not isinstance(presets, dict) or not all(
            isinstance(k, int) and isinstance(v, str) for k, v in presets.items()
        ):
            msg = f"{number}.presets: expected preset numbers mapped to names"
            raise SiteError(msg)
        areas[number] = AreaName(item["name"], presets)
    return areas
