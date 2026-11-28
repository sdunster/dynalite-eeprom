"""Decode memory dumps of Signify Dynalite DyNet devices, and write edits back.

Read a raw dump (``dynet dump -o``) with `Image.from_file`, then `decode` it.
`encode` writes edited fields back into the image, and `changes` lists the
bytes that differ. Only the memory layout is involved: nothing here talks to
a bus.
"""

from .container import Header, Section
from .devices import (
    Button,
    Channel,
    DeviceMemory,
    Event,
    Gateway,
    Indicator,
    LightBand,
    LightDetector,
    Listener,
    Output,
    Panel,
    RelayController,
    Sensor,
    SensorPreset,
    Task,
    Unsupported,
    decode,
)
from .encode import Change, EncodeError, changes, encode
from .image import DecodeError, Image
from .program import (
    Branch,
    Copy,
    Delay,
    End,
    Instruction,
    Jump,
    Op,
    Operand,
    PresetToArea,
    RampToLevel,
    RecallPreset,
    RunLocalTask,
    SendPacket,
    StopFade,
    TaskControl,
    Unknown,
    disassemble,
)
from .report import describe, render, to_data

__all__ = [
    "Branch",
    "Button",
    "Change",
    "Channel",
    "Copy",
    "DecodeError",
    "Delay",
    "DeviceMemory",
    "EncodeError",
    "End",
    "Event",
    "Gateway",
    "Header",
    "Image",
    "Indicator",
    "Instruction",
    "Jump",
    "LightBand",
    "LightDetector",
    "Listener",
    "Op",
    "Operand",
    "Output",
    "Panel",
    "PresetToArea",
    "RampToLevel",
    "RecallPreset",
    "RelayController",
    "RunLocalTask",
    "Section",
    "SendPacket",
    "Sensor",
    "SensorPreset",
    "StopFade",
    "Task",
    "TaskControl",
    "Unknown",
    "Unsupported",
    "changes",
    "decode",
    "describe",
    "disassemble",
    "encode",
    "render",
    "to_data",
]
