"""Matrix packing and a cycle oracle for the array of frozen MAC cores."""

from collections import deque
from dataclasses import dataclass
from typing import Sequence

from .forward import Mode
from .input_convert import SourceFormat as Fmt, convert_raw
from .mac_core import TWO_GROUPS, MacCoreModel, MacInput


FORMAT_MODE = (Mode.FP4, Mode.FP8, Mode.FP8, Mode.BF16, Mode.FP16,
               Mode.INT4, Mode.INT8, Mode.INT16)
TERMS_PER_UPDATE = (32, 16, 16, 8, 32, 16, 8)
MX_MODES = (Mode.FP4, Mode.FP8, Mode.INT8)


def input_mode(fmt_a: Fmt, fmt_b: Fmt, mx: bool) -> Mode:
    mode = FORMAT_MODE[Fmt(fmt_a)]
    if mode != FORMAT_MODE[Fmt(fmt_b)] or (mx and mode not in MX_MODES):
        raise ValueError(f"illegal array format pair or MX flag: {fmt_a}, {fmt_b}, {mx}")
    return mode


@dataclass(frozen=True)
class ArrayInput:
    fmt_a: Fmt
    fmt_b: Fmt
    ctx: int
    first: bool
    last: bool
    a: tuple[int, ...]  # One packed input vector per physical row.
    b: tuple[int, ...]  # One packed input vector per physical column.
    mx: bool = False
    scale_a: tuple[int, ...] = ()  # MX: g0, g1 bytes per physical row.
    scale_b: tuple[int, ...] = ()  # MX: g0, g1 bytes per physical column.

    @property
    def mode(self) -> Mode:
        return input_mode(self.fmt_a, self.fmt_b, self.mx)


def _pack_terms(terms: Sequence[int], mode: Mode) -> int:
    """Place consecutive K terms for one matrix row or column onto the bus."""
    if mode in (Mode.FP4, Mode.INT4):
        width, shifts = 4, (16 * (k // 2) + 4 * (k % 2) for k in range(32))
    elif mode in (Mode.FP8, Mode.INT8):
        width, shifts = 8, range(0, 256, 16)
    elif mode == Mode.BF16:
        width, shifts = 16, range(0, 256, 16)
    else:
        width, shifts = 16, range(0, 256, 32)
    return sum((value % (1 << width)) << shift for value, shift in zip(terms, shifts, strict=True))


def _pack_axis(vectors, scales, mode, mx, *, mirror):
    """Pack logical rows or columns and their block scales onto one physical edge."""
    words = tuple(_pack_terms(vector, mode) for vector in vectors)
    if len(scales) != (len(words) if mx else 0):
        raise ValueError("expected one scale per logical vector in MX mode, none otherwise")
    if mode not in TWO_GROUPS:
        return words, ()
    if mirror:
        return tuple(word | (word << 8) for word in words), tuple(s for s in scales for _ in range(2))
    if len(words) % 2:
        raise ValueError("packing independent g0/g1 bytes requires an even number of logical vectors")
    return tuple(lo | (hi << 8) for lo, hi in zip(words[::2], words[1::2])), tuple(scales)


def matrix_update(a: Sequence[Sequence[int]], b: Sequence[Sequence[int]],
                  fmt_a: Fmt, fmt_b: Fmt, ctx: int, first: bool, last: bool,
                  *, mx: bool = False, scale_a: tuple[int, ...] = (),
                  scale_b: tuple[int, ...] = (), layout: str = "n") -> ArrayInput:
    """Pack one K slice, with scales in logical row/column order.

    For G=2, 'n' shares A and pairs adjacent B columns, 'm' pairs adjacent
    A rows and shares B. 'independent' pairs both axes: interleave the two
    matrices' corresponding A rows and B columns (group 0 first).
    """
    mode = input_mode(fmt_a, fmt_b, mx)
    if layout not in ("n", "m", "independent") or (mode not in TWO_GROUPS and layout != "n"):
        raise ValueError(f"unsupported layout {layout!r} for {mode.name}")
    if len(b) != TERMS_PER_UPDATE[mode]:
        raise ValueError(f"{mode.name} requires {TERMS_PER_UPDATE[mode]} terms per update")
    packed_a, sa = _pack_axis(a, scale_a, mode, mx, mirror=layout == "n")
    packed_b, sb = _pack_axis(zip(*b, strict=True), scale_b, mode, mx, mirror=layout == "m")
    return ArrayInput(fmt_a, fmt_b, ctx, first, last, packed_a, packed_b, mx, sa, sb)


def _converted(bus: int, fmt: Fmt) -> tuple[int, ...]:
    return tuple(convert_raw((bus >> bit) & 0xffff, fmt) for bit in range(0, 256, 16))


def _core_scales(scales, count, mx):
    if len(scales) != (2 * count if mx else 0) or any(not 0 <= code < 255 for code in scales):
        raise ValueError(f"expected {2 * count if mx else 0} E8M0 bytes in [0, 254]")
    if not mx:
        return (0,) * count
    return tuple(lo | (hi << 8) for lo, hi in zip(scales[::2], scales[1::2]))


class MacArrayModel:
    """Schedule raw array updates ahead of the independent per-coordinate MAC oracle."""

    def __init__(self, rows: int = 4, cols: int = 4, broadcast_pipe: int = 1,
                 *, input_pipe: int = 1, read_pipe: int = 1):
        if rows < 1 or cols < 1:
            raise ValueError("expected positive rows and cols")
        for name, value in (("input_pipe", input_pipe), ("broadcast_pipe", broadcast_pipe),
                            ("read_pipe", read_pipe)):
            if value not in (0, 1):
                raise ValueError(f"{name} must be 0 or 1")
        self.rows, self.cols = rows, cols
        self.pre_stages = 1 + input_pipe + broadcast_pipe
        self.read_pipe = read_pipe
        self.cores = [[MacCoreModel() for _ in range(cols)] for _ in range(rows)]
        self.reset()

    def reset(self):
        self.inflight = deque([None] * self.pre_stages)
        self.read_response = (0, 0, 0, 0, 0)
        for row in self.cores:
            for core in row:
                core.reset()

    def outputs(self, selected: int, result_row: int) -> tuple[int, ...]:
        free, done, empty = self.cores[0][0].outputs(selected)[:3]
        for txn in self.inflight:
            if txn is not None and txn.first:
                free &= ~(1 << txn.ctx)
        empty = int(empty and not any(self.inflight))
        response = self.read_response if self.read_pipe else self._read_row(selected, result_row)
        return free, done, empty, *response

    def _read_row(self, selected: int, result_row: int) -> tuple[int, ...]:
        _, _, _, valid, _, _, mode, mx = self.cores[0][0].outputs(selected)
        if not valid or not 0 <= result_row < self.rows:
            return 0, 0, 0, 0, 0

        words = [core.outputs(selected)[4:6] for core in self.cores[result_row]]
        state0, state1 = (sum(word << (51 * col) for col, word in enumerate(group))
                          for group in zip(*words, strict=True))
        return 1, state0, state1, mode, mx

    def step(self, txn: ArrayInput | None, selected: int, result_row: int,
             release: bool = False, rst_n: bool = True):
        if not rst_n:
            self.reset()
            return

        if txn is not None:
            assert 0 <= txn.ctx < 3 and len(txn.a) == self.rows and len(txn.b) == self.cols
            free = self.outputs(selected, result_row)[0]
            assert bool(free & (1 << txn.ctx)) == txn.first, (free, txn)
        if self.read_pipe:
            # Snapshot the completed row before the cores apply any release at this edge.
            self.read_response = self._read_row(selected, result_row)
        ready = release and 0 <= result_row < self.rows
        accepted = self.inflight.popleft()
        self.inflight.append(txn)
        updates = self._core_updates(accepted) if accepted else ((None,) * self.cols,) * self.rows
        for core_row, update_row in zip(self.cores, updates, strict=True):
            for core, update in zip(core_row, update_row, strict=True):
                core.step(update, selected, ready)

    def _core_updates(self, txn: ArrayInput) -> tuple[tuple[MacInput, ...], ...]:
        a = tuple(_converted(bus, txn.fmt_a) for bus in txn.a)
        b = tuple(_converted(bus, txn.fmt_b) for bus in txn.b)
        scale_a = _core_scales(txn.scale_a, self.rows, txn.mx)
        scale_b = _core_scales(txn.scale_b, self.cols, txn.mx)
        return tuple(tuple(
            MacInput(txn.mode, txn.ctx, txn.first, txn.last, a_row, b_col, txn.mx,
                     scale_a[r], scale_b[c])
            for c, b_col in enumerate(b)) for r, a_row in enumerate(a))
