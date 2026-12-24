"""Shared CLI options."""

import logging
import os
import sys
from contextlib import contextmanager

from vice_driver import BinMon, DiskMount, ViceContainer, ViceContainerError

from .sidwizard import Sidwizard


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
def capture_session(args, workdir, **options):
    """Boot the editor, load an optional module and halt on the first player tick."""
    root = "/tmp/sidwizard-driver"
    editor = "/tmp/sidwizard-editor.d64"
    mounts = [
        DiskMount(args.d64, editor, read_only=True),
        DiskMount(workdir, root, read_only=False),
    ]
    with (
        ViceContainer(
            image=args.image,
            binmon_port=args.port,
            autostart=editor,
            mounts=mounts,
            warp=True,
            **options,
        ) as container,
        BinMon(*container.binmon_address()) as bm,
    ):
        bm.exit()
        sw = Sidwizard(bm)
        header = sw.wait_for_idle(timeout=args.idle_timeout)
        logging.info("TUNEHEADER = $%04X", header)
        if args.swm:
            sw.load_swm_via_menu(
                swm_path=args.swm,
                host_d64_path=os.path.join(workdir, "tune.d64"),
                container_d64_path=f"{root}/tune.d64",
                tuneheader=header,
                load_timeout=args.load_timeout,
            )
        checkpoint = bm.checkpoint_set(0x1003, stop_when_hit=True)
        sw.play()
        start = sw.cycle() if options.get("sounddev") == "dump" else 0
        if args.mute_editor:
            sw.clear_sid_registers()
        bm.checkpoint_delete(checkpoint.checknum)
        yield sw, start


def report_error(error):
    """Report a failed emulator session and return its CLI status."""
    if isinstance(error, ViceContainerError):
        print(f"VICE container error: {error}", file=sys.stderr)
        return 4
    print(f"SID-Wizard error: {error}", file=sys.stderr)
    return 5
