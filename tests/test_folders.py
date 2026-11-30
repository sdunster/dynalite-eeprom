"""Comparing documents with devices, and the commands that work on folders."""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

import pytest

from dynalite_eeprom import decode
from dynalite_eeprom.cli import EXIT_DIFFERENT, EXIT_ERROR, EXIT_OK, run
from dynalite_eeprom.config import ConfigError, Data, Difference, compare, export, load

from .test_devices import panel, sensor

if TYPE_CHECKING:
    from pathlib import Path


def _panel_document() -> Data:
    return load(export(decode(panel().image())))


def test_a_fresh_export_matches() -> None:
    memory = decode(panel().image())
    assert compare(load(export(memory)), memory) == []


def test_differences_name_the_value() -> None:
    memory = decode(panel().image())
    data = _panel_document()
    data["programmed"] = "2026-11-29T10:32:04+00:00"
    buttons = data["panel"]["buttons"]  # type: ignore[index]
    buttons[0]["label"] = "Two"
    buttons[0]["function"]["area"] = 6
    del buttons[1]["flags"]
    buttons[2]["colour"] = "red"
    assert compare(data, memory) == [
        Difference("programmed", "2026-11-29T10:32:04+00:00", None),
        Difference("panel.buttons[0].label", "Two", "On"),
        Difference("panel.buttons[0].target[0]", 6, 5),
        Difference("panel.buttons[1].flags", device=0xFE, note="missing"),
        Difference("panel.buttons[2].colour", "red", note="unknown"),
    ]
    assert [str(d) for d in compare(data, memory)][3:] == [
        "panel.buttons[1].flags (missing)",
        "panel.buttons[2].colour (unknown)",
    ]


def test_comments_and_labels_in_programs_dont_count() -> None:
    memory = decode(panel().image())
    data = _panel_document()
    events = data["panel"]["buttons"][1]["events"]  # type: ignore[index]
    events["short press"] = ["start: RecallPreset(LC=15, P=2, F=1)", "Null"]
    assert compare(data, memory) == []


def test_compare_refuses_other_devices_and_bad_programs() -> None:
    memory = decode(panel().image())
    with pytest.raises(ConfigError, match="for device 0xb3 box 7"):
        compare(load(export(decode(sensor().image()))), memory)
    data = _panel_document()
    events = data["panel"]["buttons"][1]["events"]  # type: ignore[index]
    events["hold"] = ["Nonsense()"]
    with pytest.raises(ConfigError, match="isn't well formed"):
        compare(data, memory)


@pytest.fixture
def site(tmp_path: Path) -> Path:
    """A folder of dumps and a folder of their exports."""
    dumps = tmp_path / "dumps"
    dumps.mkdir()
    (dumps / "fd-007-hall.bin").write_bytes(panel().image().data)
    (dumps / "b3-007-deck.bin").write_bytes(sensor().image().data)
    out = io.StringIO()
    files = [str(p) for p in sorted(dumps.iterdir())]
    configs = tmp_path / "configs"
    assert run(["export", *files, "-d", str(configs)], out, io.StringIO()) == EXIT_OK
    return tmp_path


def _run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    status = run(list(argv), out, err)
    return status, out.getvalue(), err.getvalue()


def test_export_to_a_folder(site: Path) -> None:
    configs = site / "configs"
    assert sorted(p.name for p in configs.iterdir()) == [
        "b3-007-deck.yaml",
        "fd-007-hall.yaml",
    ]
    status, _, err = _run("export", *map(str, (site / "dumps").iterdir()))
    assert status == EXIT_ERROR
    assert "give a folder (-d DIR)" in err


def test_check_matching_folders(site: Path) -> None:
    (site / "configs" / "areas.yaml").write_text("19: Office\n")
    (site / "dumps" / "fd-007-upper.bin").write_bytes(b"\xff" * 64)
    status, out, _ = _run("check", str(site / "configs"), str(site / "dumps"))
    assert (status, out) == (EXIT_OK, "2 of 2 devices match their config files\n")


def test_check_reports_drift(site: Path) -> None:
    config = site / "configs" / "fd-007-hall.yaml"
    text = config.read_text().replace("label: 'On'", "label: Two")
    text = text.replace("- 'Null'", "- RecallPreset(LC=15, P=3, F=1)", 1)
    text = text.replace("- {index: 16, area: 144, channel: 0, join: 0xff}\n", "")
    text = text.replace("  flags: 0xfe\n", "  colour: red\n", 1)
    config.write_text(text.replace("name: Hall", f"name: {'Hall' * 20}"))
    status, out, _ = _run("check", str(site / "configs"), str(site / "dumps"))
    assert status == EXIT_DIFFERENT
    assert out.splitlines() == [
        "0xfd box 7 (Hall): fd-007-hall.yaml differs from fd-007-hall.bin",
        "  name",
        "  channels",
        "  panel.buttons[0].label: 'Two' in the file, 'On' on the device",
        "  panel.buttons[0].flags: only on the device",
        "  panel.buttons[0].colour: only in the file",
        "  panel.buttons[1].programs.short press",
        "1 of 2 devices match their config files",
    ]


def test_check_reports_devices_without_a_partner(site: Path) -> None:
    status, out, _ = _run(
        "check",
        str(site / "configs" / "fd-007-hall.yaml"),
        str(site / "dumps" / "b3-007-deck.bin"),
    )
    assert status == EXIT_DIFFERENT
    assert out.splitlines()[:2] == [
        f"0xb3 box 7: no config file ({site / 'dumps' / 'b3-007-deck.bin'})",
        f"0xfd box 7: no dump ({site / 'configs' / 'fd-007-hall.yaml'})",
    ]


def test_check_errors(site: Path) -> None:
    status, _, err = _run("check", str(site / "nothing"))
    assert (status, "no config files") == (EXIT_ERROR, err[17:32])
    copy = site / "copy.bin"
    copy.write_bytes((site / "dumps" / "fd-007-hall.bin").read_bytes())
    status, _, err = _run("check", str(site / "dumps"), str(copy))
    assert status == EXIT_ERROR
    assert "are both dumps of 0xfd box 7" in err
    hall = site / "configs" / "fd-007-hall.yaml"
    status, _, err = _run("check", str(site / "configs"), str(hall))
    assert "are both for 0xfd box 7" in err
    broken = site / "broken.yaml"
    for text, message in [
        ("format: 1\n", "device.code and device.box are missing"),
        ("format: 1\ndevice: 3\n", "device.code and device.box are missing"),
        ("format: 1\ndevice: {code: 3}\n", "device.code and device.box are missing"),
        ("[", "not valid YAML"),
    ]:
        broken.write_text(text)
        status, _, err = _run("check", str(broken))
        assert (status, message in err, str(broken) in err) == (EXIT_ERROR, True, True)
    folder = site / "unreadable"
    folder.mkdir()
    (folder / "x.yaml").write_text("{")
    status, _, err = _run("check", str(folder))
    assert "not valid YAML" in err
    hall.write_text(hall.read_text().replace("- 'Null'", "- Nonsense()", 1))
    status, _, err = _run("check", str(hall), str(site / "dumps"))
    assert (status, str(hall) in err, "isn't well formed" in err) == (
        EXIT_ERROR,
        True,
        True,
    )


def test_compile_a_folder(site: Path) -> None:
    config = site / "configs" / "fd-007-hall.yaml"
    text = config.read_text().replace("label: 'On'", "label: Two")
    config.write_text(text.replace("programmed: null", "programmed: '2026-11-29'"))
    images = site / "images"
    status, out, _ = _run(
        "compile",
        str(site / "configs"),
        "--base",
        str(site / "dumps"),
        "-d",
        str(images),
    )
    assert status == EXIT_OK
    lines = out.splitlines()
    assert (
        lines[0] == f"fd-007-hall.yaml (0xfd box 7): wrote {images / 'fd-007-hall.bin'}"
    )
    assert lines[1] == "  panel.buttons[0].label: 'Two' in the file, 'On' on the device"
    assert lines[2].startswith("  0x001a: ")  # the stamp
    assert lines[-1] == "1 of 2 devices change"
    assert [p.name for p in images.iterdir()] == ["fd-007-hall.bin"]


def test_compile_one_file_into_a_folder(site: Path) -> None:
    images = site / "images"
    status, out, _ = _run(
        "compile",
        str(site / "configs" / "b3-007-deck.yaml"),
        "--base",
        str(site / "dumps" / "b3-007-deck.bin"),
        "-d",
        str(images),
    )
    assert (status, out) == (EXIT_OK, "no changes\n")
    assert (images / "b3-007-deck.bin").exists()


def test_compile_folder_errors(site: Path) -> None:
    configs, dumps = str(site / "configs"), str(site / "dumps")
    status, _, err = _run("compile", configs, "--base", dumps, "-o", "x.bin")
    assert (status, "give a folder (-d DIR)" in err) == (EXIT_ERROR, True)
    hall = str(site / "configs" / "fd-007-hall.yaml")
    deck = str(site / "configs" / "b3-007-deck.yaml")
    status, _, err = _run(
        "compile", hall, deck, "--base", f"{dumps}/fd-007-hall.bin", "-o", "x.bin"
    )
    assert (status, "folder of dumps" in err) == (EXIT_ERROR, True)
    (site / "dumps" / "b3-007-deck.bin").unlink()
    status, _, err = _run("compile", configs, "--base", dumps, "-d", str(site / "o"))
    assert (status, "no dump of 0xb3 box 7" in err) == (EXIT_ERROR, True)
    status, _, err = _run(
        "compile", hall, "--base", f"{dumps}/fd-007-hall.bin", "-o", "/nonexistent/x"
    )
    assert status == EXIT_ERROR
    text = (site / "configs" / "fd-007-hall.yaml").read_text()
    (site / "configs" / "fd-007-hall.yaml").write_text(text.replace("box: 7", "box: 8"))
    status, _, err = _run(
        "compile", hall, "--base", f"{dumps}/fd-007-hall.bin", "-o", "x"
    )
    assert (status, hall in err, "for device 0xfd box 8" in err) == (
        EXIT_ERROR,
        True,
        True,
    )
