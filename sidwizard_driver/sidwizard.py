"""High-level driver for SID-Wizard running inside asid-vice."""

from __future__ import annotations

import logging

from vice_driver import KEY, BinMon, Clock, StateTimeout, clock_of, wait_for_state
from vice_driver.binmon import MEMSPACE_DRIVE8
from vice_driver.screen import CHARSET_ROM_LOWER, screencode_to_ascii

from .d64 import write_d64_with_swm
from .editor import (
    RAM_START,
    Keyboard,
    Selector,
    SidwizardError,
    load_target,
    press,
    reach,
    startup_target,
)

log = logging.getLogger(__name__)


PLAYER_ENTRY = 0x1003

EDITOR_SCAN_LO = 0x0800
EDITOR_SCAN_HI = 0xC000

# loadtun signature:
#   ldx #<TUNEHEADER ; ldy #>TUNEHEADER ; lda #$00 ; jsr KERNAL.LOAD
# Not unique in SID-Wizard 1.94 — loadins emits the same pattern with a
# different immediate. Disambiguate by checking which candidate points at
# SWM1 magic: only the real TUNEHEADER does.
LOADTUN_TAIL = bytes([0xA9, 0x00, 0x20, 0xD5, 0xFF])
LOADTUN_LDX = 0xA2
LOADTUN_LDY = 0xA0
SWM_MAGIC = b"SWM1"


# wasjamm resetJamIns loop signature (playadapter.inc):
#   lda #0 ; sta wasjamm,x ; txa ; sec ; sbc #7 ; tax ; bpl -
WASJAMM_PATTERN_HEAD = bytes([0xA9, 0x00, 0x9D])
WASJAMM_PATTERN_TAIL = bytes([0x8A, 0x38, 0xE9, 0x07, 0xAA, 0x10])
WASJAMM_PATTERN_LEN = len(WASJAMM_PATTERN_HEAD) + 2 + len(WASJAMM_PATTERN_TAIL)

VOICE_STRIDE = 7
DEFAULT_VOICE_COUNT = 3


class Sidwizard:
    """High-level driver for a running SID-Wizard inside asid-vice."""

    def __init__(self, bm: BinMon):
        self.bm = bm
        self._keyboard: Keyboard | None = None

    @property
    def clock(self) -> Clock:
        """The clock the monitor's waits and this driver's deadlines share."""
        return clock_of(self.bm)

    def wait_for_startup_menu(  # pragma: no cover - requires live VICE
        self, timeout: float = 30.0, poll_interval: float = 0.5
    ) -> None:
        """Stop at the startup keyboard check once its code has unpacked."""
        del poll_interval
        self._reach_handler(lambda: startup_target(self._ram(), check=True), timeout)

    def _reach_handler(self, locate, timeout):
        deadline = self.clock.monotonic() + timeout

        def located():
            try:
                return locate()
            except SidwizardError:
                return None

        try:
            check = wait_for_state(
                self.bm, located, lambda address: address is not None, timeout=timeout
            )
        except StateTimeout as error:
            raise SidwizardError("Keyboard handler unavailable") from error
        reach(self.bm, check, deadline - self.clock.monotonic())

    def dismiss_startup_menu(self) -> None:  # pragma: no cover - requires live VICE
        """Accept the current startup selection."""
        with self.bm.halted():
            target = startup_target(self._ram())
            press(self.bm, [KEY.RETURN], target, 5.0)
        self.bm.exit()

    def wait_for_editor(  # pragma: no cover - requires live VICE
        self, timeout: float = 30.0, poll_interval: float = 0.5
    ) -> int:
        """Verify the module header at the editor keyboard scan."""
        del poll_interval
        self._reach_handler(lambda: self.keyboard.scan, timeout)
        return self.discover_tuneheader()

    def wait_for_idle(  # pragma: no cover - requires live VICE
        self, timeout: float = 60.0, poll_interval: float = 0.5
    ) -> int:
        """Boot the editor within one shared deadline and return the tune header address."""
        deadline = self.clock.monotonic() + timeout
        self.wait_for_startup_menu(timeout=timeout, poll_interval=poll_interval)
        self.dismiss_startup_menu()
        return self.wait_for_editor(
            timeout=max(0.0, deadline - self.clock.monotonic()), poll_interval=poll_interval
        )

    def discover_tuneheader(self) -> int:
        """Locate the tune header using the load routine and module signature."""
        ram = self.bm.mem_get(EDITOR_SCAN_LO, EDITOR_SCAN_HI - 1)
        candidates: list[int] = []
        for i in range(len(ram) - (4 + len(LOADTUN_TAIL)) + 1):
            if (
                ram[i] == LOADTUN_LDX
                and ram[i + 2] == LOADTUN_LDY
                and ram[i + 4 : i + 4 + len(LOADTUN_TAIL)] == LOADTUN_TAIL
            ):
                lo = ram[i + 1]
                hi = ram[i + 3]
                candidates.append(lo | (hi << 8))
        if not candidates:
            raise SidwizardError(
                "loadtun signature not found in editor RAM "
                f"({EDITOR_SCAN_LO:#06x}-{EDITOR_SCAN_HI:#06x}); "
                "editor may not have finished loading"
            )
        unique = sorted(set(candidates))
        if len(unique) == 1:
            return unique[0]

        valid = [addr for addr in unique if self.bm.mem_get(addr, addr + 3) == SWM_MAGIC]
        if len(valid) == 1:
            return valid[0]
        if not valid:
            raise SidwizardError(
                f"loadtun signature found at {len(unique)} addresses but "
                f"none point at SWM1 magic: "
                f"{', '.join(f'${a:04X}' for a in unique)}"
            )
        raise SidwizardError(
            f"loadtun signature is ambiguous AND multiple candidates "
            f"point at SWM1: {', '.join(f'${a:04X}' for a in valid)}"
        )

    def discover_wasjamm(self) -> int:
        """Locate the per-voice jam state in editor memory."""
        ram = self.bm.mem_get(EDITOR_SCAN_LO, EDITOR_SCAN_HI - 1)
        head = WASJAMM_PATTERN_HEAD
        tail = WASJAMM_PATTERN_TAIL
        tail_offset = len(head) + 2
        candidates: set[int] = set()
        for i in range(len(ram) - WASJAMM_PATTERN_LEN + 1):
            if ram[i : i + len(head)] != head:
                continue
            if ram[i + tail_offset : i + tail_offset + len(tail)] != tail:
                continue
            lo = ram[i + len(head)]
            hi = ram[i + len(head) + 1]
            addr = lo | (hi << 8)
            if not EDITOR_SCAN_LO <= addr < EDITOR_SCAN_HI:
                continue
            candidates.add(addr)
        if not candidates:
            raise SidwizardError(
                "wasjamm resetJamIns signature not found in editor RAM "
                f"({EDITOR_SCAN_LO:#06x}-{EDITOR_SCAN_HI:#06x})"
            )
        if len(candidates) > 1:
            raise SidwizardError(
                f"wasjamm signature is ambiguous: "
                f"{', '.join(f'${a:04X}' for a in sorted(candidates))}"
            )
        return next(iter(candidates))

    def clear_sid_registers(self) -> None:
        """Zero $D400-$D418. Call while halted at the pre-F1 checkpoint
        so the player's first tick writes onto a clean register file."""
        self.bm.mem_set(0xD400, b"\x00" * 0x19)

    def mute_editor_voices(
        self,
        voice_count: int = DEFAULT_VOICE_COUNT,
        clear_sid: bool = True,
    ) -> int:
        """Zero ``wasjamm[v]`` for v in 0..voice_count-1, optionally
        clearing $D400-$D418 too. For race-free pre-song muting prefer
        :meth:`clear_sid_registers` at the pre-F1 checkpoint halt."""
        if voice_count < 1:
            raise ValueError(f"voice_count must be >= 1, got {voice_count}")
        wasjamm = self.discover_wasjamm()
        for v in range(voice_count):
            self.bm.mem_set(wasjamm + v * VOICE_STRIDE, b"\x00")
        if clear_sid:
            self.clear_sid_registers()
        return wasjamm

    def play(self) -> None:  # pragma: no cover - requires live VICE
        """Start playback with F1."""
        self._tap([KEY.F1], until=PLAYER_ENTRY)

    def _ram(self):
        return self.bm.mem_get(RAM_START, 0xFFFF, bank="ram")

    @property
    def keyboard(self) -> Keyboard:
        """Execution points in the loaded editor's keyboard routines."""
        if self._keyboard is None:
            self._keyboard = Keyboard.discover(self._ram())
        return self._keyboard

    def _tap(self, keys, timeout=5.0, *, until=None):
        deadline = self.clock.monotonic() + timeout
        with self.bm.halted():
            reach(self.bm, self.keyboard.scan, deadline - self.clock.monotonic())
            press(self.bm, keys, self.keyboard.decoded, deadline - self.clock.monotonic())
            if until is not None:
                reach(self.bm, until, deadline - self.clock.monotonic())
        if self.bm.auto_resume:
            self.bm.exit()

    def enter_load_menu(
        self, timeout: float = 10.0
    ) -> None:  # pragma: no cover - requires live VICE
        """Open the module selection dialog."""
        deadline = self.clock.monotonic() + timeout
        self._tap([KEY.LSHIFT, KEY.F7], timeout, until=self.keyboard.scan)
        cursor = self.keyboard.menu_cursor
        seen = set()
        # Menu rows start at 3 (Save Tune), followed by Load Tune.
        while (row := self.bm.mem_get(cursor, cursor)[0]) != 4:
            if row in seen:
                raise SidwizardError(f"Load Tune unreachable from menu row {row}")
            seen.add(row)
            self._tap([KEY.CRSRUD], deadline - self.clock.monotonic(), until=self.keyboard.scan)
        with self.bm.halted():
            self._tap(
                [KEY.RETURN], deadline - self.clock.monotonic(), until=self.keyboard.file_loop
            )
            self._check_directory()
        if self.bm.auto_resume:
            self.bm.exit()

    def _check_directory(self):
        """Read the 1541 job slots and KERNAL ST at the selector checkpoint."""
        jobs = self.bm.mem_get(0, 5, memspace=MEMSPACE_DRIVE8)
        status = self.bm.mem_get(0x90, 0x90)[0]
        if any(job & 0x80 for job in jobs) or status & ~0x40:
            raise SidwizardError(f"Directory I/O failed: ST=${status:02X}, jobs={jobs.hex()}")

    def _current_filename_selection(self) -> str | None:
        selector = Selector.discover(self._ram())
        if (
            self.bm.mem_get(selector.window, selector.window)[0] != 2
            or not self.bm.mem_get(selector.count, selector.count)[0]
        ):
            return None
        start = selector.filename
        raw = self.bm.mem_get(start, start + selector.length - 1, bank="ram")
        return (
            "".join(screencode_to_ascii(code, CHARSET_ROM_LOWER) for code in raw)
            .rstrip(" ")
            .upper()
        )

    # pylint: disable-next=too-many-arguments,too-many-positional-arguments
    def load_swm_via_menu(  # pragma: no cover - requires live VICE
        self,
        swm_path: str,
        host_d64_path: str,
        container_d64_path: str,
        tuneheader: int,
        load_timeout: float = 10.0,
        max_nav_steps: int = 32,
    ) -> None:
        """Attach a module disk and select its file in the editor."""
        filename = write_d64_with_swm(host_d64_path, swm_path)
        self.attach_writable_disk(container_d64_path, load_timeout)

        self.load_attached(filename, tuneheader, load_timeout, max_nav_steps)

    def attach_writable_disk(self, path: str, timeout: float = 10.0) -> None:
        """Wait for the 1541 firmware to observe insertion of a writable D64."""
        deadline = self.clock.monotonic() + timeout
        with self.bm.halted():
            self.bm.attach_drive(path, unit=8, drive=0)
            for sensor in (0, 0x10):
                try:
                    wait_for_state(
                        self.bm,
                        lambda: self.bm.mem_get(0x1E, 0x1E, memspace=MEMSPACE_DRIVE8)[0],
                        lambda seen, sensor=sensor: seen == sensor,
                        timeout=deadline - self.clock.monotonic(),
                        checkpoint=self.keyboard.scan,
                    )
                except StateTimeout as error:
                    raise SidwizardError(f"Drive 8 saw no disk change: {error}") from error
        if self.bm.auto_resume:
            self.bm.exit()

    def load_attached(
        self, filename: str, tuneheader: int, load_timeout: float = 10.0, max_nav_steps: int = 32
    ) -> None:
        """Load a module from the disk already in drive 8."""
        target = filename.upper().removesuffix(".SWM")
        unpacked = load_target(self._ram(), tuneheader)
        self.enter_load_menu(load_timeout)

        seen = set()
        for _ in range(max_nav_steps):
            current = self._current_filename_selection()
            if current == target:
                break
            if current is None or current in seen:
                raise SidwizardError(f"Cannot select {target!r} in the file dialog: {current!r}")
            seen.add(current)
            self._tap([KEY.CRSRLR], load_timeout, until=self.keyboard.file_loop)
        else:
            raise SidwizardError(f"Did not find {target!r} in {max_nav_steps} entries")

        with self.bm.halted():
            self._tap([KEY.RETURN], load_timeout, until=unpacked)
            reach(self.bm, self.keyboard.scan, load_timeout)
        if self.bm.auto_resume:
            self.bm.exit()

    def cycle(self) -> int:  # pragma: no cover - requires live VICE
        """Read the most recent CPU cycle from monitor history."""
        history = self.bm.cpuhistory_get(count=1)
        if not history:
            raise SidwizardError("cpuhistory_get returned empty list")
        return history[0].cycle

    def wait_for_cycles(
        self,
        cycle_count: int,
        timeout: float = 120.0,
        poll_interval: float = 0.5,
    ) -> tuple[int, int]:
        """Return the starting and ending cycle counts after the requested interval."""
        del poll_interval
        start = self.cycle()
        target = start + cycle_count
        try:
            return start, wait_for_state(
                self.bm, self.cycle, lambda cur: cur >= target, timeout=timeout
            )
        except StateTimeout as error:
            raise SidwizardError(
                f"wait_for_cycles({cycle_count}) timed out after {timeout:.1f}s; "
                f"only {error.last - start} cycles elapsed"
            ) from error
