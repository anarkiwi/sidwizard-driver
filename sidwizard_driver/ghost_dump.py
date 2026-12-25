"""Dump SID-Wizard's per-frame player ghost-register state to CSV."""

from __future__ import annotations

import argparse
import csv
import logging
import os
import sys
import tempfile

from dejennings.patterns import Pattern, find
from vice_driver import BinMon, ViceContainerError

from .cli import add_capture, capture_session, configure_logging, report_error
from .fetch import fetch_disk1_d64
from .sidwizard import PLAYER_ENTRY, SidwizardError

log = logging.getLogger("sidwizard_driver.ghost_dump")


# Zero-page region covering per-voice ghost-register blocks plus
# FREQMOD/vibrato state. Over-dumps a bit ($10..$80, ~0x71 bytes/frame).
ZP_DUMP_START = 0x10
ZP_DUMP_END = 0x80

# Range scanned for SID-Wizard's filter-program self-modifying operands
# (FLTCTRL / FLTPOSI / CWEPCNT). The 1-SID editor build's player code
# lives between $1000 and ~$1FFF; the FilterProgram macro is emitted
# once, somewhere in that block. We start a few bytes past the
# jump-table to skip the inisub/playsub/mulpsub stubs.
SELFMOD_SCAN_START = 0x1010
SELFMOD_SCAN_LEN = 0x1000

# Labels for the extra player-code bytes carried in the ghost CSV
# alongside the ZP dump. These point at the operand byte of a
# self-modifying instruction (= 1 byte past the opcode).
SELFMOD_LABELS = ("FLTCTRL", "FLTPOSI", "CWEPCNT")

# Per-voice DETUNER labels. DETUNER lives in SID-Wizard's CONST_VAR
# region (= ZP, not part of the INIPVAR-cleared VARIABLES). It's read
# by WRPITCH as part of the ``adc DETUNER,x`` 8-bit ADC chain that
# produces the SID FREQ_LO write. Its base ZP address is build-dependent
# (CONST_VAR placement varies with feature flags), so we discover it
# from the WRPITCH instruction byte sequence.
DETUNER_LABELS = ("DETUNER_v0", "DETUNER_v1", "DETUNER_v2")


# Variable name map for the per-voice zero-page region. Labels are for
# v0; v1 = +7, v2 = +14. Gaps are left unannotated but still dumped.
PLAYER_ZP_LABELS = {
    0x10: "FREQLO",
    0x11: "FREQHI",
    0x12: "PWLOGHO",
    0x13: "PWHIGHO",
    0x14: "WFGHOST",
    0x15: "PTNGATE",
    0x16: "PWEEPCNT",
    0x26: "PACKCNT",
    0x27: "SPDCNT",
    0x28: "SEQPOS",
    0x29: "PTNPOS",
    0x2A: "WFTPOS",
    0x2B: "PWTPOS",
    0x2C: "ARPSCNT",
    0x3A: "CURPTN",
    0x3B: "CURNOT",
    0x3C: "DPITCH",
    0x3D: "CURIFX",
    0x3E: "CURINS",
    0x3F: "CURFX2",
    0x40: "CURVAL",
    0x4F: "SLIDEVIB",
    0x50: "FREQMODL",
    0x51: "FREQMODH",
    0x52: "VIDELCNT",
    0x53: "VIBFREQU",
    0x54: "VIBRACNT",
    0x55: "TRANSP",
    0x68: "CURCHORD",
    0x69: "CHORDPOS",
}

# cpx # / bne / ldy # / lda (),y / bmi / iny / cmp # / beq / inc abs
FILTER_PROGRAM = Pattern("E0 ?? D0 ?? A0 ?? B1 ?? 30 ?? C8 C9 ?? F0 ?? EE {inc:w}")

# lda FREQLO,x / adc DETUNER,x (abs,X and zp,X) and the opcode after it.
WRPITCH_ABS = Pattern("B5 10 7D {detuner:w} {after}")
WRPITCH_ZP = Pattern("B5 10 75 {detuner} {after} ??")
# php (editor build with MIDI) or sta abs,X (exported build). ADDFREQ,
# which begins alike, goes on with sta zp,X.
WRPITCH_AFTER = (0x08, 0x9D)

PER_VOICE_STRIDE = 7
N_VOICES = 3


def annotated_name(addr: int) -> str:
    """Label a known player address with its voice index."""
    for base, name in PLAYER_ZP_LABELS.items():
        for v in range(N_VOICES):
            if base + v * PER_VOICE_STRIDE == addr:
                return f"{name}_v{v}"
    return ""


def find_filter_selfmod_addrs(player_code: bytes, base_addr: int) -> tuple[int, int, int]:
    """Locate SID-Wizard's filter-program self-modifying operand bytes
    inside a dump of the loaded player code.

    SID-Wizard's player.asm (FilterProgram macro) emits this unique
    instruction sequence inside its filter routine::

        FLTCTRL cpx #selfmod    ; E0 ??
                bne SwUpEnd     ; D0 ??
        FLTPOSI ldy #selfmod    ; A0 ??
                lda (PLAYERZP),y ; B1 ??
                bmi NOCWEEP     ; 30 ??
        FISWEEP iny             ; C8
        CWEPCNT cmp #selfmod    ; C9 ??
                beq FLADVAN     ; F0 ??
                inc CWEPCNT+1   ; EE LO HI

    The 18-byte signature (with three wildcard operands and a free
    relative branch) is unique enough in the player code that scanning
    locates it reliably. The trailing ``inc CWEPCNT+1`` doubles as a
    sanity check: the absolute target of the ``inc`` must equal the
    address we computed for the CWEPCNT operand.

    Returns ``(fltctrl_addr, fltposi_addr, cwepcnt_addr)`` — the
    absolute addresses of the THREE self-modifying operand bytes,
    each one byte past its respective opcode.

    Raises ``ValueError`` if the signature is not found, or if the
    ``inc`` sanity check disagrees.
    """
    match = next(iter(find(player_code, FILTER_PROGRAM)), None)
    if match is None:
        raise ValueError("filter-program self-mod signature not found in player code")
    at = base_addr + match.addr
    fltctrl, fltposi, cwepcnt = at + 1, at + 5, at + 12
    if match.captures["inc"] != cwepcnt:
        raise ValueError(
            f"FLTPOSI signature matched at offset {match.addr} but the "
            f"`inc abs` target ${match.captures['inc']:04X} disagrees with the "
            f"computed CWEPCNT address ${cwepcnt:04X}"
        )
    return fltctrl, fltposi, cwepcnt


def find_detuner_base_addr(player_code: bytes, base_addr: int) -> int:
    """Locate the absolute address of ``DETUNER`` (v0) inside a dump
    of the loaded player code.

    SID-Wizard's player.asm WRPITCH (line ~2051) begins::

        WRPITCH lda FREQLO,x       ; B5 10  (zp,X — FREQLO at $10)
                adc DETUNER,x      ; 7D LO HI (abs,X)  or  75 ZP (zp,X)
                [php; clc; adc pitchShiftLo,x]  ; editor build w/ MIDI
                sta SIDG.FREQ+0,x  ; 9D LO HI (abs,X) — SID register

    Two variants are seen in the wild:

    - **abs,X (``7D LO HI``).** SID-Wizard 1.94's compiled editor build
      places ``DETUNER`` in the player-code area (e.g. ``$1050``)
      rather than zero page; the assembler picks abs,X addressing. The
      disambiguator byte sits at offset+5 (one past the 3-byte adc).
    - **zp,X (``75 ZP``).** Hypothetical leaner build where DETUNER
      fits in zero page. The disambiguator byte sits at offset+4.

    In either form ``ADDFREQ`` (PORTAUP's ZP-FREQLO advance, ~1715)
    is the ambiguity to reject: it shares ``B5 10 75 50`` (ZP form)
    with WRPITCH and continues with ``95 10`` (sta zp,X). Real
    WRPITCH continues with ``$08`` (php — editor MIDI build) or
    ``$9D`` (sta abs,X — clean exported build).

    Returns the ABSOLUTE 16-bit address of DETUNER_v0. Per-voice
    stride is 7 (v1 = base+7, v2 = base+14).

    Raises ``ValueError`` if no instance of the disambiguated
    signature is found.
    """
    matches = [
        (match.addr, match.captures["detuner"], pattern)
        for pattern in (WRPITCH_ABS, WRPITCH_ZP)
        for match in find(player_code, pattern)
        if match.captures["after"] in WRPITCH_AFTER
    ]
    if not matches:
        raise ValueError(
            "WRPITCH (lda FREQLO; adc DETUNER; php|sta-abs) signature not found in player code"
        )
    offset, detuner, pattern = min(matches, key=lambda m: m[0])
    # CONST_VAR lies above the per-voice VARIABLES block ($10..$5F).
    if pattern is WRPITCH_ZP and not 0x60 <= detuner <= 0xFE:
        raise ValueError(
            f"WRPITCH zp,X signature matched but DETUNER operand "
            f"${detuner:02X} is outside the expected ZP range "
            f"$60..$FE — likely a false-positive at "
            f"offset ${base_addr + offset:04X}"
        )
    return detuner


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_capture(p)
    p.add_argument("--swm", required=True, help="SWM module to play")
    p.add_argument("--frames", type=int, default=60)
    p.add_argument("--annotate", action="store_true", help="add SID-Wizard variable names")
    return p.parse_args(argv)


def _discover_selfmod_addrs(bm: BinMon) -> tuple[int, int, int]:
    """Read the player code from VICE and locate FLTCTRL / FLTPOSI /
    CWEPCNT. Wrapper around :func:`find_filter_selfmod_addrs` that
    handles the live ``BinMon`` read.

    Must be called while VICE is halted (typical caller is
    ``_dump_loop`` at the first player entry before the ZP
    capture).
    """
    code = bm.mem_get(SELFMOD_SCAN_START, SELFMOD_SCAN_START + SELFMOD_SCAN_LEN - 1)
    return find_filter_selfmod_addrs(bytes(code), SELFMOD_SCAN_START)


def _discover_detuner_addrs(bm: BinMon) -> tuple[int, int, int]:
    """Read the player code from VICE and locate the per-voice DETUNER
    ZP addresses. Returns ``(DETUNER_v0, DETUNER_v1, DETUNER_v2)`` —
    stride 7 starting from the base discovered via
    :func:`find_detuner_base_addr`.

    Must be called while VICE is halted (typical caller is
    ``_dump_loop`` at the first player entry before the ZP
    capture).
    """
    code = bm.mem_get(SELFMOD_SCAN_START, SELFMOD_SCAN_START + SELFMOD_SCAN_LEN - 1)
    base = find_detuner_base_addr(bytes(code), SELFMOD_SCAN_START)
    return base, base + 7, base + 14


def _dump_loop(bm: BinMon, frames: int) -> tuple[
    list[tuple[int, bytes]],
    "tuple[int, int, int] | None",
    list[bytes],
    "tuple[int, int, int] | None",
    list[bytes],
]:
    """Run ``frames`` PLAYER ticks; capture ZP + filter self-mod bytes
    + per-voice DETUNER bytes per frame.

    Returns ``(zp_snapshots, selfmod_addrs, selfmod_snapshots,
    detuner_addrs, detuner_snapshots)``:

    * ``zp_snapshots`` — ``[(frame, zp_bytes), ...]`` (per-frame ZP
      window, same as before).
    * ``selfmod_addrs`` — ``(fltctrl_addr, fltposi_addr, cwepcnt_addr)``
      or ``None`` if discovery was skipped (frames=0).
    * ``selfmod_snapshots`` — list of length ``frames``; each entry is
      a 3-byte sequence ``(fltctrl_val, fltposi_val, cwepcnt_val)`` for
      that frame.
    * ``detuner_addrs`` — ``(DETUNER_v0_zp, DETUNER_v1_zp,
      DETUNER_v2_zp)`` or ``None``. These are ZP addresses (in $60..$FE)
      discovered from the WRPITCH instruction's ``adc DETUNER,X``
      operand.
    * ``detuner_snapshots`` — list of length ``frames``; each entry is
      a 3-byte ``(DETUNER_v0, DETUNER_v1, DETUNER_v2)`` capture.
    """
    zp_snapshots: list[tuple[int, bytes]] = []
    selfmod_snapshots: list[bytes] = []
    detuner_snapshots: list[bytes] = []
    selfmod_addrs: "tuple[int, int, int] | None" = None
    detuner_addrs: "tuple[int, int, int] | None" = None
    for frame in range(frames):
        if frame and not bm.run_until(PLAYER_ENTRY):
            raise SidwizardError(f"Player stopped before tick {frame}")
        with bm.halted():
            if selfmod_addrs is None:
                selfmod_addrs = _discover_selfmod_addrs(bm)
            if detuner_addrs is None:
                detuner_addrs = _discover_detuner_addrs(bm)
            zp = bm.mem_get(ZP_DUMP_START, ZP_DUMP_END)
            sm_bytes = bytes(bm.mem_get(addr, addr)[0] for addr in selfmod_addrs)
            det_bytes = bytes(bm.mem_get(addr, addr)[0] for addr in detuner_addrs)
        zp_snapshots.append((frame, bytes(zp)))
        selfmod_snapshots.append(sm_bytes)
        detuner_snapshots.append(det_bytes)
    return (
        zp_snapshots,
        selfmod_addrs,
        selfmod_snapshots,
        detuner_addrs,
        detuner_snapshots,
    )


def _extra_rows(groups, index):
    """Yield the optional player operands for one frame."""
    for (addresses, snapshots), labels in groups:
        yield from zip(addresses, snapshots[index], labels, strict=True)


def _write_csv(
    zp_snapshots: list[tuple[int, bytes]],
    out_path: str,
    annotate: bool,
    *,
    selfmod=None,
    detuner=None,
) -> int:
    """Write the per-frame ghost dump to CSV.

    Each optional group pairs three addresses with per-frame bytes.
    """
    groups = [
        (group, labels)
        for group, labels in ((selfmod, SELFMOD_LABELS), (detuner, DETUNER_LABELS))
        if group is not None and group[0] is not None
    ]
    rows = 0
    with open(out_path, "w", encoding="utf-8", newline="") as fp:
        writer = csv.writer(fp)
        writer.writerow(["frame", "addr", "value"] + (["label"] if annotate else []))
        for index, (frame, data) in enumerate(zp_snapshots):
            for addr, value in enumerate(data, ZP_DUMP_START):
                writer.writerow([frame, addr, value] + ([annotated_name(addr)] if annotate else []))
            rows += len(data)
            for addr, value, label in _extra_rows(groups, index):
                writer.writerow([frame, addr, value] + ([label] if annotate else []))
                rows += 1
    return rows


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - live VICE
    """Run the capture command."""
    args = _parse_args(argv)
    configure_logging(args.verbose)

    if not args.d64:
        args.d64 = str(fetch_disk1_d64())
    if not os.path.isfile(args.d64):
        print(f"not a file: {args.d64}", file=sys.stderr)
        return 2
    if not os.path.isfile(args.swm):
        print(f"not a file: {args.swm}", file=sys.stderr)
        return 2

    host_work_dir = tempfile.mkdtemp(prefix="sidwizard-driver-ghost-")
    try:
        with capture_session(args, host_work_dir) as (sw, _):
            zp_snapshots, selfmod_addrs, selfmod_snapshots, detuner_addrs, detuner_snapshots = (
                _dump_loop(sw.bm, args.frames)
            )
            if selfmod_addrs is not None:
                log.info(
                    "filter self-mod addrs: FLTCTRL=$%04X FLTPOSI=$%04X CWEPCNT=$%04X",
                    *selfmod_addrs,
                )
            if detuner_addrs is not None:
                log.info("DETUNER ZP addrs: v0=$%02X v1=$%02X v2=$%02X", *detuner_addrs)
    except (ViceContainerError, SidwizardError) as error:
        return report_error(error)

    rows = _write_csv(
        zp_snapshots,
        args.out,
        annotate=args.annotate,
        selfmod=(selfmod_addrs, selfmod_snapshots),
        detuner=(detuner_addrs, detuner_snapshots),
    )
    print(f"wrote {rows} rows to {args.out} (workdir preserved at {host_work_dir})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
