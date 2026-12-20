"""Boot smoke for SID-Wizard inside asid-vice.

Boots the editor d64, drives the bootloader through to the live tracker,
discovers TUNEHEADER, prints it. Does not load an SWM or capture writes.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile

from vice_driver import BinMon, DiskMount, ViceContainer, ViceContainerError

from .cli import add_vice, configure_logging
from .fetch import fetch_disk1_d64
from .sidwizard import Sidwizard, SidwizardError

# anarkiwi/asid-vice's x64sc writes its log to $HOME/.local/state/vice,
# which doesn't exist in the image; without a writable bind mount here the
# process exits before binding the binmon port.
VICE_STATE_DIR = "/root/.local/state/vice"

log = logging.getLogger("sidwizard_driver.smoke")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_vice(parser)
    parser.add_argument("--no-warp", action="store_true")
    parser.add_argument("-v", "--verbose", action="count", default=0)
    args = parser.parse_args(argv)

    configure_logging(args.verbose)

    d64_path = args.d64 or str(fetch_disk1_d64())
    if not os.path.isfile(d64_path):
        print(f"not a file: {d64_path}", file=sys.stderr)
        return 2

    container_d64 = "/tmp/sidwizard.d64"
    vice_state = tempfile.mkdtemp(prefix="sidwizard-driver-vice-")
    mounts = [
        DiskMount(host_path=d64_path, container_path=container_d64, read_only=True),
        DiskMount(host_path=vice_state, container_path=VICE_STATE_DIR, read_only=False),
    ]
    container = ViceContainer(
        image=args.image,
        binmon_port=args.port,
        autostart=container_d64,
        mounts=mounts,
        warp=not args.no_warp,
    )

    try:
        with container:
            with BinMon(port=args.port) as bm:
                bm.exit()
                sw = Sidwizard(bm)
                tuneheader = sw.wait_for_idle(timeout=args.idle_timeout)
                print(f"SID-Wizard booted; TUNEHEADER = ${tuneheader:04X}")
                return 0
    except ViceContainerError as e:
        print(f"VICE container error: {e}", file=sys.stderr)
        return 4
    except SidwizardError as e:
        print(f"SID-Wizard error: {e}", file=sys.stderr)
        return 5


if __name__ == "__main__":
    raise SystemExit(main())
