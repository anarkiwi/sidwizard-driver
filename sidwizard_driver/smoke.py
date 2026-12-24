"""Boot smoke for SID-Wizard inside asid-vice.

Boots the editor d64, drives the bootloader through to the live tracker,
discovers TUNEHEADER, prints it. Does not load an SWM or capture writes.
"""

from __future__ import annotations

import argparse
import os
import sys

from vice_driver import BinMon, DiskMount, ViceContainer, ViceContainerError

from .cli import add_vice, configure_logging, report_error
from .fetch import fetch_disk1_d64
from .sidwizard import Sidwizard, SidwizardError


def main(argv: list[str] | None = None) -> int:
    """Boot SID-Wizard and print the tune header address."""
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
    mounts = [DiskMount(d64_path, container_d64, read_only=True)]
    container = ViceContainer(
        image=args.image,
        binmon_port=args.port,
        autostart=container_d64,
        mounts=mounts,
        warp=not args.no_warp,
    )

    try:
        with container:
            with BinMon(*container.binmon_address()) as bm:
                bm.exit()
                sw = Sidwizard(bm)
                tuneheader = sw.wait_for_idle(timeout=args.idle_timeout)
                print(f"SID-Wizard booted; TUNEHEADER = ${tuneheader:04X}")
                return 0
    except (ViceContainerError, SidwizardError) as error:
        return report_error(error)


if __name__ == "__main__":
    raise SystemExit(main())
