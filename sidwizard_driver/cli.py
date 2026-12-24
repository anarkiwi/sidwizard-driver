"""Shared CLI options."""

import logging
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from vagrant_moses import media
from vice_driver import BinMon, DiskMount, ViceContainer, ViceContainerError

from .d64 import write_d64_with_swm
from .sidwizard import Sidwizard, SidwizardError


def add_vice(parser):
    """Register connection options."""
    parser.add_argument("--d64", help="SID-Wizard editor .d64 (auto-fetched if omitted)")
    parser.add_argument("--image", default="anarkiwi/asid-vice:latest")
    parser.add_argument("--port", type=int, default=6502)
    parser.add_argument("--idle-timeout", type=float, default=60.0)


def configure_logging(verbose):
    """Configure command logging."""
    logging.basicConfig(
        level=logging.DEBUG if verbose >= 2 else logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )


def add_capture(p):
    """Register options common to dump and ghost-register captures."""
    add_vice(p)
    p.add_argument("--out", required=True, help="output CSV path")
    p.add_argument("--load-timeout", type=float, default=10.0)
    p.add_argument(
        "--mute-editor", action="store_true", help="zero $D400-$D418 at the pre-F1 checkpoint"
    )
    p.add_argument("-v", "--verbose", action="count", default=0)


@contextmanager
def editor_container(d64, image, port, mounts=(), **options):
    """Use VICE's PRG injection to boot the first program on the editor disk."""
    files = media.read_disk(Path(d64).read_bytes())
    if not files:
        raise SidwizardError("Editor disk is empty")
    program = files[0]
    with TemporaryDirectory(prefix="sidwizard-") as directory:
        prg = Path(directory) / "editor.prg"
        prg.write_bytes(program.data)
        destination = "/tmp/editor.prg"
        with ViceContainer(
            image=image,
            binmon_port=port,
            autostart=destination,
            extra_args=["-autostartprgmode", "1"],
            mounts=[DiskMount(str(prg), destination, read_only=True), *mounts],
            **options,
        ) as container:
            yield container


@contextmanager
def capture_session(args, workdir, **options):
    """Boot the editor, load an optional module and halt on the first player tick."""
    root = "/tmp/sidwizard-driver"
    disk = os.path.join(workdir, "tune.d64") if args.swm else None
    filename = write_d64_with_swm(disk, args.swm) if disk else None
    with (
        editor_container(
            args.d64,
            args.image,
            args.port,
            [DiskMount(workdir, root)],
            warp=True,
            drives={8: ("1541", disk)},
            **options,
        ) as container,
        BinMon(*container.binmon_address()) as bm,
    ):
        bm.exit()
        sw = Sidwizard(bm)
        header = sw.wait_for_idle(timeout=args.idle_timeout)
        logging.info("TUNEHEADER = $%04X", header)
        if filename:
            sw.load_attached(filename, header, args.load_timeout)
        with bm.halted():
            sw.play()
            start = sw.cycle() if options.get("sounddev") == "dump" else 0
            if args.mute_editor:
                sw.clear_sid_registers()
        yield sw, start


def report_error(error):
    """Report a failed emulator session and return its CLI status."""
    if isinstance(error, ViceContainerError):
        print(f"VICE container error: {error}", file=sys.stderr)
        return 4
    print(f"SID-Wizard error: {error}", file=sys.stderr)
    return 5
