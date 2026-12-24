"""Live integration smoke: boot SID-Wizard inside anarkiwi/asid-vice
and confirm the editor comes up with a discoverable TUNEHEADER.

Opt-in: ``pytest -m integration``. Requires Docker and the
``anarkiwi/asid-vice:latest`` image (pre-pulled or reachable on the
daemon). The SID-Wizard editor disk is fetched on demand and cached
under ``$XDG_CACHE_HOME/sidwizard-driver/``.
"""

from __future__ import annotations

import os

import pytest

from sidwizard_driver.fetch import fetch_disk1_d64
from sidwizard_driver.smoke import main as smoke_main

IMAGE = os.environ.get("SIDWIZARD_VICE_IMAGE", "anarkiwi/asid-vice:latest")
PORT = int(os.environ.get("SIDWIZARD_BINMON_PORT", "6502"))


@pytest.mark.integration
def test_smoke_boots_editor_and_discovers_tuneheader(docker_required, capsys):
    """End-to-end boot: container starts, bootloader → editor, TUNEHEADER
    discoverable. The signal is ``smoke.main`` returning 0 and emitting a
    ``TUNEHEADER = $XXXX`` line — any other outcome (timeout, container
    error, ambiguous signature) is a fail."""
    d64 = fetch_disk1_d64()
    rc = smoke_main(
        [
            "--d64",
            str(d64),
            "--image",
            IMAGE,
            "--port",
            str(PORT),
            "--idle-timeout",
            "120.0",
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "TUNEHEADER = $" in captured.out, captured.out


@pytest.mark.integration
def test_editor_keyboard_and_file_dialog(docker_required, tmp_path):
    """Navigate the editor to an inert directory entry without loading it."""
    from vice_driver import BinMon, parse_screen_response

    from sidwizard_driver import Sidwizard, write_d64_with_prg
    from sidwizard_driver.cli import editor_container
    from sidwizard_driver.editor import load_target

    disk = tmp_path / "files.d64"
    write_d64_with_prg(str(disk), b"\x01\x08\x00\x00", "CHECK.SWM")
    with (
        editor_container(
            fetch_disk1_d64(), IMAGE, None, warp=True, drives={8: ("1541", str(disk))}
        ) as container,
        BinMon(*container.binmon_address()) as bm,
    ):
        bm.exit()
        driver = Sidwizard(bm)
        header = driver.wait_for_idle(timeout=120)
        assert load_target(driver._ram(), header)
        driver.enter_load_menu()
        assert driver._current_filename_selection() == "CHECK", parse_screen_response(
            bm.screen_get()
        ).text()
