# pylint: disable=protected-access
"""Execution synchronization with SID-Wizard 1.94."""

from unittest.mock import MagicMock, call, patch

import pytest
from vice_driver import KEY

from sidwizard_driver import Sidwizard
from sidwizard_driver.editor import (
    RAM_START,
    Keyboard,
    SidwizardError,
    load_target,
    press,
    startup_target,
)


def test_startup_branch():
    """RETURN must branch to the player selection routine."""
    code = bytes.fromhex("c9 fd f0 0a a9 7f 8d 00 dc ad 01 dc c9 ef a9 00 8d 11 d0 8d 20 d0")
    assert startup_target(code) == RAM_START + 14
    with pytest.raises(SidwizardError, match="Invalid SetPlayer"):
        startup_target(code[:-1])
    with pytest.raises(SidwizardError, match="found 2"):
        startup_target(code * 2)


def test_unpack_checkpoint():
    """Resolve the successful branch even when the header contains regex metacharacters."""
    routine = bytes.fromhex("a2 2e a0 2a a9 00 20 d5 ff 90 02 ea ea 86 f0 84 f1 20 aa bb 20")
    assert load_target(routine, 0x2A2E) == RAM_START + 20
    with pytest.raises(SidwizardError, match="Invalid module"):
        load_target(routine[:-1], 0x2A2E)
    with pytest.raises(SidwizardError, match="found 0"):
        load_target(routine, 0x1000)


def test_keyboard_dispatch():
    """Find the scanner before modifier handling and dispatch after TAY."""
    scan = bytes.fromhex("a9 fe 85 02 20 00 08 a5 02 8d 00 dc a0 00 84 03 c8 84 04 ad 01 dc c9 ff")
    dispatch = bytes.fromhex("a8 c0 1e f0 01 c0 68 f0 02 c0 7a f0")
    dialog = bytes.fromhex("a9 ff cd 12 d0 d0 fb a9 00 8d 00 09 20 00 08 20 00 09 ad 00 09 c9 f8")
    menu = bytes.fromhex("ad 34 12 38 e9 02 8d 35 12 60")
    keyboard = Keyboard.discover(scan + dispatch + dialog + menu)
    assert keyboard.menu_cursor == 0x1234
    assert keyboard.scan == RAM_START
    assert keyboard.decoded == RAM_START + len(scan) + 1
    assert keyboard.file_loop == RAM_START + len(scan + dispatch)


def test_release_on_failed_dispatch():
    """An interrupted scan must release the full chord."""
    monitor = MagicMock()
    monitor.run_until.return_value = False
    with pytest.raises(SidwizardError, match="1234"):
        press(monitor, [KEY.LSHIFT, KEY.F7], 0x1234, 1)
    assert monitor.method_calls == [
        call.halted(),
        call.keymatrix_set([(*KEY.LSHIFT, 1), (*KEY.F7, 1)]),
        call.run_until(0x1234, timeout=1),
        call.keymatrix_set([(*KEY.LSHIFT, 0), (*KEY.F7, 0)]),
    ]


def test_repeated_load_waits_for_unpacker():
    """Reusing a module does not require its author or header to change."""
    bm = MagicMock()
    driver = Sidwizard(bm)
    keyboard = Keyboard(0x2000, 0x2100, 0x2200, 0x2300)
    bm.mem_get.return_value = bytes.fromhex(
        "a2 00 a0 40 a9 00 20 d5 ff 90 02 ea ea 86 f0 84 f1 20 aa bb 20"
    )
    with (
        patch.object(Keyboard, "discover", return_value=keyboard),
        patch.object(driver, "enter_load_menu"),
        patch.object(driver, "_current_filename_selection", side_effect=["OTHER", "SAME"]),
    ):
        driver.load_attached("same.swm", 0x4000)
    assert [event.args[0] for event in bm.run_until.call_args_list] == [
        keyboard.scan,
        keyboard.decoded,
        keyboard.file_loop,
        keyboard.scan,
        keyboard.decoded,
        RAM_START + 20,
        keyboard.scan,
    ]


def test_missing_file_stops_on_directory_wrap():
    """Never confirm a selection when the requested file is absent."""
    driver = Sidwizard(MagicMock())
    with (
        patch("sidwizard_driver.sidwizard.load_target"),
        patch.object(Keyboard, "discover", return_value=Keyboard(1, 2, 3, 4)),
        patch.object(driver, "enter_load_menu"),
        patch.object(driver, "_current_filename_selection", side_effect=["A", "B", "A"]),
        patch.object(driver, "_tap") as tap,
        pytest.raises(SidwizardError, match="MISSING"),
    ):
        driver.load_attached("MISSING.SWM", 0x4000)
    assert [event.args[0] for event in tap.call_args_list] == [[KEY.CRSRLR], [KEY.CRSRLR]]


@pytest.mark.parametrize(
    "status,jobs", [(0x40, bytes(6)), (0x80, bytes(6)), (0, b"\x80" + bytes(5))]
)
def test_directory_io(status, jobs):
    """EOI is normal, pending jobs and serial errors are not."""
    bm = MagicMock()
    bm.mem_get.side_effect = [jobs, bytes([status])]
    driver = Sidwizard(bm)
    if status == 0x40:
        driver._check_directory()
    else:
        with pytest.raises(SidwizardError, match="Directory I/O"):
            driver._check_directory()


def test_selector_field():
    """Use only the active selector's filename field."""
    layout = bytes.fromhex(
        "ad 01 30 f0 0e a9 00 a2 04 20 00 12 38 20 00 13 a0 02 d0 0a "
        "a9 04 85 02 a9 0a a2 04 a0 00 8c 02 30"
    )
    bm = MagicMock()
    driver = Sidwizard(bm)
    bm.mem_get.side_effect = [layout, b"\x02", b"\x01", b"TEST ", layout, b"\x00"]
    assert driver._current_filename_selection() == "TEST"
    assert call.mem_get(0x40A, 0x40E, bank="ram") in bm.method_calls
    assert driver._current_filename_selection() is None


def test_writable_disk_requires_sensor_transition():
    """A stale high sensor reading cannot confirm a new insertion."""
    bm = MagicMock()
    bm.mem_get.side_effect = [b"\x10", b"\x00", b"\x00", b"\x10"]
    with patch.object(Keyboard, "discover", return_value=Keyboard(1, 2, 3, 4)):
        driver = Sidwizard(bm)
        with patch.object(driver, "_ram", return_value=b""):
            driver.attach_writable_disk("/tmp/check.d64")
    bm.attach_drive.assert_called_once_with("/tmp/check.d64", unit=8, drive=0)
    assert bm.run_until.call_count == 4


def test_writable_disk_times_out_without_a_sensor_change():
    """A sensor that never drops is reported as a driver error."""
    bm = MagicMock()
    bm.mem_get.return_value = b"\x10"
    with patch.object(Keyboard, "discover", return_value=Keyboard(1, 2, 3, 4)):
        driver = Sidwizard(bm)
        with (
            patch.object(driver, "_ram", return_value=b""),
            pytest.raises(SidwizardError, match="no disk change"),
        ):
            driver.attach_writable_disk("/tmp/check.d64", timeout=0)
    bm.run_until.assert_not_called()


def test_handler_is_reached_once_its_code_is_resident():
    """Lookups that fail while the editor unpacks are retried."""
    bm = MagicMock()
    driver = Sidwizard(bm)
    locate = MagicMock(side_effect=[SidwizardError("unpacking"), 0x1234])
    driver._reach_handler(locate, 5.0)
    assert bm.run_until.call_args.args == (0x1234,)
    with pytest.raises(SidwizardError, match="handler unavailable"):
        driver._reach_handler(MagicMock(side_effect=SidwizardError("absent")), 0)


def test_cycle_wait_returns_the_first_reading_past_the_interval():
    """The interval is measured on the emulated CPU clock."""
    driver = Sidwizard(MagicMock())
    with patch.object(driver, "cycle", side_effect=[100, 150, 205]):
        assert driver.wait_for_cycles(100) == (100, 205)
    with (
        patch.object(driver, "cycle", side_effect=[100, 150]),
        pytest.raises(SidwizardError, match="only 50 cycles"),
    ):
        driver.wait_for_cycles(100, timeout=0)
