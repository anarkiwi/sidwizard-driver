"""Capture SID register writes from SID-Wizard's real player to CSV."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile

from vice_driver import ViceContainerError

from .cli import add_capture, capture_session, configure_logging, report_error
from .dump import PAL_CYCLES_PER_FRAME, decode_dump_file
from .fetch import fetch_disk1_d64
from .sidwizard import SidwizardError

# SWM header: 2-byte PRG load address + 4-byte magic + framespeed byte at +4.
SWM_FRAMESPEED_OFFSET = 2 + 0x04


def _read_swm_framespeed(swm_path: str) -> int:
    with open(swm_path, "rb") as fp:
        head = fp.read(SWM_FRAMESPEED_OFFSET + 1)
    if len(head) <= SWM_FRAMESPEED_OFFSET:
        raise ValueError(f"{swm_path}: too short to read framespeed")
    fs = head[SWM_FRAMESPEED_OFFSET]
    if not 1 <= fs <= 4:
        raise ValueError(f"{swm_path}: unreasonable framespeed value {fs}")
    return fs


log = logging.getLogger("sidwizard_driver.capture")


def _parse_args(argv: list[str] | None) -> argparse.Namespace:  # pragma: no cover - CLI glue
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_capture(p)
    p.add_argument("--swm", help="SWM module to play (required unless --smoke or --dump-only)")
    p.add_argument("--frames", type=int, default=1500, help="number of PAL frames to capture")
    p.add_argument(
        "--smoke", action="store_true", help="skip SWM load; capture default editor state"
    )
    p.add_argument("--dump-only", metavar="PATH", help="re-decode an existing dump file")
    p.add_argument(
        "--no-dedup", action="store_true", help="don't collapse consecutive duplicate writes"
    )
    p.add_argument("--capture-timeout", type=float, default=120.0)
    return p.parse_args(argv)


def _decode_to_csv(
    dump_path: str, out_path: str, dedup: bool
) -> int:  # pragma: no cover - CLI glue
    with open(out_path, "w", encoding="utf-8", newline="") as fp:
        return decode_dump_file(dump_path, fp, dedup=dedup)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - CLI entry point
    """Run the capture command."""
    args = _parse_args(argv)
    configure_logging(args.verbose)

    if args.dump_only:
        if not os.path.isfile(args.dump_only):
            print(f"not a file: {args.dump_only}", file=sys.stderr)
            return 2
        n = _decode_to_csv(args.dump_only, args.out, dedup=not args.no_dedup)
        print(f"wrote {n} rows to {args.out}")
        return 0

    if not args.smoke and not args.swm:
        print("--swm is required (or pass --smoke)", file=sys.stderr)
        return 2

    if not args.d64:
        args.d64 = str(fetch_disk1_d64())

    return _run_live(args)


def _run_live(args: argparse.Namespace) -> int:  # pragma: no cover - requires live VICE
    if not os.path.isfile(args.d64):
        print(f"not a file: {args.d64}", file=sys.stderr)
        return 2
    if args.swm and not os.path.isfile(args.swm):
        print(f"not a file: {args.swm}", file=sys.stderr)
        return 2

    host_work_dir = tempfile.mkdtemp(prefix="sidwizard-driver-")
    host_dump = os.path.join(host_work_dir, "trace.txt")
    framespeed = _read_swm_framespeed(args.swm) if args.swm else 1
    cycles_per_frame = PAL_CYCLES_PER_FRAME // framespeed
    try:
        with capture_session(
            args, host_work_dir, sounddev="dump", sounddump_path="/tmp/sidwizard-driver/trace.txt"
        ) as (sw, start_cycle):
            _, end_cycle = sw.wait_for_cycles(
                args.frames * cycles_per_frame, timeout=args.capture_timeout
            )
            log.info("captured %d cycles", end_cycle - start_cycle)
    except (ViceContainerError, SidwizardError) as error:
        return report_error(error)

    if not os.path.isfile(host_dump):
        print(f"no dump file produced at {host_dump}", file=sys.stderr)
        return 6

    with open(args.out, "w", encoding="utf-8", newline="") as fp:
        n = decode_dump_file(
            host_dump,
            fp,
            cycles_per_frame=cycles_per_frame,
            dedup=not args.no_dedup,
            start_cycle=start_cycle,
            max_frame=args.frames - 1,
        )
    print(f"wrote {n} rows to {args.out} (workdir preserved at {host_work_dir})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
