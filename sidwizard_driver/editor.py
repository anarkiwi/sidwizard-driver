"""Execution checkpoints for SID-Wizard 1.94's startup and editor routines."""

import re
from dataclasses import dataclass

from vice_driver import BinMon

RAM_START = 0x0800


class SidwizardError(RuntimeError):
    """The editor did not reach the requested state."""


def _unique(ram: bytes, pattern: bytes, name: str) -> re.Match:
    matches = list(re.finditer(pattern, ram, re.DOTALL))
    if len(matches) != 1:
        raise SidwizardError(f"Expected one {name} in editor RAM, found {len(matches)}")
    return matches[0]


def _branch(ram: bytes, offset: int) -> int:
    """Resolve a relative branch given the offset of its displacement byte."""
    return offset + 1 + int.from_bytes(ram[offset : offset + 1], "little", signed=True)


def startup_target(ram: bytes, *, check=False) -> int:
    """Resolve chRetur's BEQ SetPlayer and verify the screen blanking instructions."""
    test = _unique(
        ram, rb"\xc9\xfd\xf0.\xa9\x7f\x8d\x00\xdc\xad\x01\xdc\xc9\xef", "startup RETURN check"
    )
    target = _branch(ram, test.start() + 3)
    if not ram.startswith(bytes.fromhex("a9 00 8d 11 d0 8d 20 d0"), target):
        raise SidwizardError("Invalid SetPlayer branch")
    return RAM_START + (test.start() if check else target)


def load_target(ram: bytes, header: int) -> int:
    """Follow the successful KERNAL.LOAD branch past JSR depackt."""
    lo, hi = header.to_bytes(2, "little")
    load = bytes((0xA2, lo, 0xA0, hi)) + bytes.fromhex("a9 00 20 d5 ff 90")
    test = _unique(ram, re.escape(load), "module loader")
    target = _branch(ram, test.end())
    if not re.match(rb"\x86.\x84.\x20..\x20", ram[target:], re.DOTALL):
        raise SidwizardError("Invalid module unpack routine")
    return RAM_START + target + 7


@dataclass(frozen=True)
class Keyboard:
    """Scanner entry and the point where the editor has decoded a key."""

    scan: int
    decoded: int
    file_loop: int
    menu_cursor: int

    @classmethod
    def discover(cls, ram: bytes):
        """Locate the CIA column scan and the modifier checks after TAY."""
        scan = _unique(
            ram,
            rb"\xa9\xfe\x85.\x20..\xa5.\x8d\x00\xdc\xa0\x00\x84.\xc8\x84.\xad\x01\xdc\xc9\xff",
            "key scanner",
        )
        decoded = _unique(ram, rb"\xa8\xc0\x1e\xf0.\xc0\x68\xf0.\xc0\x7a\xf0", "key dispatch")
        file_loop = _unique(
            ram,
            rb"\xa9\xff\xcd\x12\xd0\xd0\xfb\xa9\x00\x8d..\x20..\x20..\xad..\xc9\xf8",
            "file selector",
        )
        # reter subtracts firstcpos-1 from menucurpos to obtain the menu command.
        cursor = _unique(ram, rb"\xad(..)\x38\xe9\x02\x8d..\x60", "menu cursor")
        return cls(
            RAM_START + scan.start(),
            RAM_START + decoded.start() + 1,
            RAM_START + file_loop.start(),
            int.from_bytes(cursor[1], "little"),
        )


def reach(bm: BinMon, address: int, timeout: float) -> None:
    """Stop execution at the next visit to an editor instruction."""
    if timeout <= 0 or not bm.run_until(address, timeout=timeout):
        raise SidwizardError(f"Editor did not reach ${address:04X}")


def press(bm, keys, target, timeout):
    """Release the matrix as soon as the application consumes the press."""
    with bm.halted():
        bm.keymatrix_set([(row, col, 1) for row, col in keys])
        try:
            reach(bm, target, timeout)
        finally:
            bm.keymatrix_set([(row, col, 0) for row, col in keys])


@dataclass(frozen=True)
class Selector:
    """Operands of setsele and setfnam in the editor's file selector."""

    count: int
    window: int
    filename: int
    length: int

    @classmethod
    def discover(cls, ram: bytes):
        """Resolve file count, active window and filename field operands."""
        layout = _unique(
            ram,
            rb"\xad(..)\xf0.\xa9.\xa2.\x20..\x38\x20..\xa0\x02\xd0."
            rb"\xa9(.)\x85.\xa9(.)\xa2(.)\xa0\x00\x8c(..)",
            "directory selection",
        )
        return cls(
            int.from_bytes(layout[1], "little"),
            int.from_bytes(layout[5], "little"),
            int.from_bytes(layout[3] + layout[4], "little"),
            layout[2][0] + 1,
        )
