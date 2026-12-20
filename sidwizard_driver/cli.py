"""Shared CLI options."""

import logging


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
