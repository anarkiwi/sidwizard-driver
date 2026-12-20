"""Minimal Commodore 1541 .d64 disk image writer (single PRG)."""

from __future__ import annotations

import os

from vagrant_moses import media

_D64 = next(g for g in media.GEOMETRIES if g.name == "d64")
SECTOR_SIZE = media.SECTOR_SIZE
TOTAL_SECTORS = _D64.blocks
D64_SIZE = SECTOR_SIZE * TOTAL_SECTORS
SECTORS_PER_TRACK = list(_D64.sectors)


def _label(name: str) -> str:
    label = name.upper()
    if not all(" " <= c <= "~" for c in label):
        raise ValueError(f"filename has non-printable ASCII: {name!r}")
    if len(label) > 16:
        raise ValueError(f"filename too long (>16 chars): {name!r}")
    return label


def build_d64_with_prg(
    prg_bytes: bytes,
    filename: str,
    disk_name: str = "SIDWIZARD",
    disk_id: bytes = b"01",
) -> bytes:
    """Return a 174848-byte d64 image containing one PRG file."""
    if len(prg_bytes) == 0:
        raise ValueError("prg_bytes is empty")
    image = media.format(_D64, _label(disk_name), disk_id)
    media.write_file(image, _label(filename), prg_bytes)
    return bytes(image)


def write_d64_with_prg(out_path: str, prg_bytes: bytes, filename: str) -> None:
    """Write a single PRG to a fresh disk."""
    image = build_d64_with_prg(prg_bytes, filename)
    with open(out_path, "wb") as fp:
        fp.write(image)


def write_d64_with_swm(out_path: str, swm_path: str, filename: str | None = None) -> str:
    """Copy an on-disk ``.swm`` into a fresh single-file d64.

    SID-Wizard's ``regname`` appends ``.SWM`` to the typed filename, so
    the on-disk name must carry the extension too. Returns the on-disk
    filename (with extension) so the caller can drive the file dialog.
    """
    with open(swm_path, "rb") as fp:
        swm_bytes = fp.read()
    if filename is None:
        stem = os.path.splitext(os.path.basename(swm_path))[0].upper()
        filename = stem + ".SWM"
    write_d64_with_prg(out_path, swm_bytes, filename)
    return filename


__all__ = [
    "D64_SIZE",
    "SECTOR_SIZE",
    "TOTAL_SECTORS",
    "SECTORS_PER_TRACK",
    "build_d64_with_prg",
    "write_d64_with_prg",
    "write_d64_with_swm",
]
