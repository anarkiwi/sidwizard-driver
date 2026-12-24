"""Monitor routing for the editor smoke command."""

from argparse import Namespace
from unittest.mock import patch

from sidwizard_driver import cli, smoke, write_d64_with_prg


def test_remote_monitor(tmp_path, monkeypatch):
    """Connect to the Docker host on the requested published port."""
    disk = tmp_path / "editor.d64"
    write_d64_with_prg(str(disk), b"test", "EDITOR")
    monkeypatch.setenv("VICE_DRIVER_HOST", "docker.example")
    with (
        patch.object(cli.ViceContainer, "start"),
        patch.object(smoke, "BinMon") as monitor,
        patch.object(smoke, "Sidwizard") as editor,
    ):
        editor.return_value.wait_for_idle.return_value = 0x4000
        assert smoke.main(["--d64", str(disk), "--port", "16502"]) == 0
    monitor.assert_called_once_with("docker.example", 16502)


def test_capture_session(tmp_path, monkeypatch):
    """Mount the editor and workspace and start capture on the published monitor."""

    monkeypatch.setenv("VICE_DRIVER_HOST", "docker.example")
    disk = tmp_path / "editor.d64"
    write_d64_with_prg(str(disk), b"test", "EDITOR")
    module = tmp_path / "module.swm"
    module.write_bytes(b"test")
    args = Namespace(
        image="test",
        port=16502,
        d64=str(disk),
        swm=str(module),
        idle_timeout=60,
        load_timeout=10,
        mute_editor=True,
    )
    with (
        patch.object(cli.ViceContainer, "start", autospec=True) as start,
        patch.object(cli, "BinMon") as monitor,
        patch.object(cli, "Sidwizard") as editor,
    ):
        sw = editor.return_value
        sw.wait_for_idle.return_value = 0x4000
        sw.cycle.return_value = 123
        with cli.capture_session(args, tmp_path, sounddev="dump") as (session, cycle):
            assert session is sw and cycle == 123
            sw.clear_sid_registers.assert_called_once()
        monitor.assert_called_once_with("docker.example", 16502)
        container = start.call_args.args[0]
        disk, work = container.mounts
        assert disk.container_path == container.autostart and disk.read_only
        assert work.host_path == tmp_path and not work.read_only
        assert container.drives[8] == ("1541", str(tmp_path / "tune.d64"))
        sw.load_attached.assert_called_once_with("MODULE.SWM", 0x4000, 10)


def test_boot_shares_deadline_across_menu_and_editor():
    """A slow menu can consume more than half of the overall boot budget."""
    driver = smoke.Sidwizard(None)
    with (
        patch("sidwizard_driver.sidwizard.time.monotonic", side_effect=[10, 18]),
        patch.object(driver, "wait_for_startup_menu") as menu,
        patch.object(driver, "dismiss_startup_menu"),
        patch.object(driver, "wait_for_editor") as editor,
    ):
        driver.wait_for_idle(timeout=10)
        menu.assert_called_once_with(timeout=10, poll_interval=0.5)
        editor.assert_called_once_with(timeout=2, poll_interval=0.5)
