"""Cycle-level raw-bus co-simulation and independent matrix-product checks."""

from dataclasses import dataclass, replace
from fractions import Fraction
from itertools import product
from pathlib import Path
from random import Random
import subprocess

import pytest

from reference.new_arch.forward import Mode
from reference.new_arch.input_convert import SourceFormat as Fmt
from reference.new_arch.mac_array import ArrayInput, MacArrayModel, TERMS_PER_UPDATE, input_mode, matrix_update
from reference.new_arch.mac_core import TWO_GROUPS


ROOT = Path(__file__).resolve().parents[3]
FP8_PAIRS = tuple(product((Fmt.E4M3FN, Fmt.E5M2), repeat=2))
BASE_PAIRS = [(fmt, fmt) for fmt in Fmt if fmt not in (Fmt.E4M3FN, Fmt.E5M2)]
FORMATS = [(a, b, False) for a, b in (*BASE_PAIRS, *FP8_PAIRS)] + [
    (a, b, True) for a, b in ((Fmt.FP4, Fmt.FP4), (Fmt.INT8, Fmt.INT8), *FP8_PAIRS)
]
DEFAULT_WRITEBACK_DELAY = 14
FP4_MAGNITUDE = (0, 1, 2, 3, 4, 6, 8, 12)  # Numerator with an implicit denominator of 2.
ONE = {Fmt.FP4: 2, Fmt.E4M3FN: 0x38, Fmt.E5M2: 0x3c, Fmt.BF16: 0x3f80, Fmt.FP16: 0x3c00}


@dataclass(frozen=True)
class Frame:
    txn: ArrayInput | None = None
    selected: int = 3
    row: int = 0
    release: bool = False
    rst_n: bool = True


def pack(words, width):
    return sum(word << (width * index) for index, word in enumerate(words))


def vector_line(frame, rows, cols):
    txn = frame.txn
    if txn is None:
        data = "xxx x x x x"
    else:
        meta = (txn.fmt_a << 8) | (txn.fmt_b << 5) | (txn.mx << 4) | (
            txn.ctx << 2) | (txn.first << 1) | txn.last
        scale_a = pack(txn.scale_a, 8)
        scale_b = pack(txn.scale_b, 8)
        assert len(txn.scale_a) == (2 * rows if txn.mx else 0)
        assert len(txn.scale_b) == (2 * cols if txn.mx else 0)
        data = f"{meta:x} {scale_a:x} {scale_b:x} {pack(txn.a, 256):x} {pack(txn.b, 256):x}"
    meta, inputs = data.split(" ", 1)
    return (f"{int(frame.rst_n)} {int(txn is not None)} {meta} "
            f"{frame.selected:x} {frame.row:x} {int(frame.release)} {inputs}\n")


@pytest.fixture(scope="module")
def compile_image(tmp_path_factory):
    directory = tmp_path_factory.mktemp("mac_array")
    cache = {}

    def image(rows, cols, input_pipe, broadcast_pipe, read_pipe):
        key = (rows, cols, input_pipe, broadcast_pipe, read_pipe)
        if key not in cache:
            output = directory / ("array_%dx%d_%d%d%d.vvp" % key)
            command = ["iverilog", "-g2001", "-s", "tb_mac_array", "-o", str(output),
                       "-f", "hardware/filelists/mac_array.f"]
            parameters = ("ROWS", "COLS", "INPUT_PIPE", "BROADCAST_PIPE", "READ_PIPE")
            for parameter, value in zip(parameters, key, strict=True):
                command.extend(("-P", f"tb_mac_array.{parameter}={value}"))
            command.append("hardware/verification/tb/tb_mac_array.v")
            subprocess.run(command, cwd=ROOT, check=True, timeout=180)
            cache[key] = output
        return cache[key]

    return image


def simulate(compile_image, tmp_path, frames, rows=4, cols=4,
             input_pipe=1, broadcast_pipe=1, read_pipe=1):
    frames = [Frame(rst_n=False), *frames]
    vector_file = tmp_path / "array.txt"
    vector_file.write_text("".join(vector_line(f, rows, cols) for f in frames), encoding="ascii")
    image = compile_image(rows, cols, input_pipe, broadcast_pipe, read_pipe)
    result = subprocess.run(["vvp", str(image), f"+VEC={vector_file}"], cwd=ROOT,
                            capture_output=True, text=True, check=True, timeout=180)
    lines = result.stdout.splitlines()
    assert lines and lines[-1] == f"PASS: {len(frames)} cycles", (lines[-8:], result.stderr)
    assert len(lines) == 2 * len(frames) + 1, result.stdout[-1500:]
    model = MacArrayModel(rows, cols, broadcast_pipe, input_pipe=input_pipe, read_pipe=read_pipe)
    before, after = [], []
    for cycle, frame in enumerate(frames):
        if not frame.rst_n:
            model.reset()
        for offset, (phase, outputs) in enumerate((("B", before), ("A", after))):
            if phase == "A":
                model.step(frame.txn, frame.selected, frame.row, frame.release, frame.rst_n)
            expected = model.outputs(frame.selected, frame.row)
            line = lines[2 * cycle + offset]
            kind, index, *words = line.split()
            assert (kind, int(index)) == (phase, cycle), line
            observed = tuple(int(word, 16) for word in words)
            assert observed == expected, (phase, cycle, frame, observed, expected)
            outputs.append(observed)
    return before[1:], after[1:]


def raw_element(rng, fmt):
    if fmt in (Fmt.INT4, Fmt.INT8, Fmt.INT16):
        width = {Fmt.INT4: 4, Fmt.INT8: 8, Fmt.INT16: 16}[fmt]
        limit = (1 << (width - 1)) - 1
        return rng.randint(-limit, limit)
    if fmt == Fmt.FP4:
        return rng.randrange(16)
    exp_bits, frac_bits, bias = {
        Fmt.E4M3FN: (4, 3, 7), Fmt.E5M2: (5, 2, 15), Fmt.BF16: (8, 7, 127), Fmt.FP16: (5, 10, 15)
    }[fmt]
    sign = rng.randrange(2) << (exp_bits + frac_bits)
    return sign | ((bias + rng.randrange(-3, 4)) << frac_bits) | rng.getrandbits(frac_bits)


def state_value(word, floating):
    def signed(value, width):
        return value - (1 << width) if value >> (width - 1) else value

    if not floating:
        return signed(word, 51)
    mantissa = signed(word % (1 << 41), 41)
    exponent = signed(word >> 41, 10)
    return mantissa * Fraction(2) ** (exponent - 39)


def row_values(outputs, cols, groups, floating):
    return [state_value((outputs[4 + group] >> (51 * col)) % (1 << 51), floating)
            for col in range(cols) for group in range(groups)]


def reads(ctx, rows, release=True):
    return [Frame(selected=ctx, row=row, release=release and row == rows - 1)
            for row in range(rows)]


@pytest.mark.parametrize("fmt_a,fmt_b,mx", FORMATS,
                         ids=[f"{a.name}-{b.name}{'-MX' if mx else ''}" for a, b, mx in FORMATS])
def test_interleaved_matrix(compile_image, tmp_path, fmt_a, fmt_b, mx):
    rows, cols, total_k = 4, 4, 128
    mode = input_mode(fmt_a, fmt_b, mx)
    terms = TERMS_PER_UPDATE[mode]
    groups = 2 if mode in TWO_GROUPS else 1
    logical_cols = groups * cols
    rng = Random(0xa700 + int(fmt_a) * 32 + int(fmt_b) * 2 + mx)
    a = [[raw_element(rng, fmt_a) for _ in range(total_k)] for _ in range(3 * rows)]
    b = [[raw_element(rng, fmt_b) for _ in range(logical_cols)] for _ in range(total_k)]
    frames = []
    for start in range(0, total_k, terms):
        stop = start + terms
        block = start // 32
        sb = tuple(119 + (block * 5 + c * 3) % 11 for c in range(logical_cols)) if mx else ()
        for ctx in range(3):
            sa = tuple(123 + (block * 3 + ctx * 2 + r) % 7 for r in range(rows)) if mx else ()
            tile_a = [row[start:stop] for row in a[ctx * rows:(ctx + 1) * rows]]
            txn = matrix_update(tile_a, b[start:stop], fmt_a, fmt_b, ctx, start == 0, stop == total_k,
                                mx=mx, scale_a=sa, scale_b=sb, layout="n")
            frames.append(Frame(txn, selected=ctx, row=ctx))
    last_feed = len(frames) - 1
    frames.extend([Frame()] * DEFAULT_WRITEBACK_DELAY)
    first_read = len(frames)
    for ctx in range(3):
        frames.extend(reads(ctx, rows))
    _, after = simulate(compile_image, tmp_path, frames)
    first_done = last_feed + DEFAULT_WRITEBACK_DELAY - 2
    assert after[first_done - 1][1] == 0
    assert [out[1] for out in after[first_done:first_done + 3]] == [1, 3, 7]
    assert all(out[3] for out in after[first_read:])

    if mode in (Mode.FP4, Mode.INT4, Mode.INT8, Mode.INT16):
        def fp4(raw):
            return Fraction(FP4_MAGNITUDE[raw & 7] * (-1 if raw & 8 else 1), 2)

        for r, row in enumerate(a):
            for c, column in enumerate(zip(*b, strict=True)):
                expected = 0
                for k, (left, right) in enumerate(zip(row, column, strict=True)):
                    value = fp4(left) * fp4(right) if mode == Mode.FP4 else left * right
                    if mx:
                        block = k // 32
                        sa = 123 + (block * 3 + (r // rows) * 2 + r % rows) % 7
                        sb = 119 + (block * 5 + c * 3) % 11
                        value *= Fraction(2) ** (sa + sb - 254 - (12 if mode == Mode.INT8 else 0))
                    expected += value
                values = row_values(after[first_read + r], cols, groups, mx or mode == Mode.FP4)
                assert values[c] == expected, (r, c, values[c], expected)


def exact_element(raw, fmt):
    """Decode the signed integers and finite normal FP8 samples used in this test."""
    if fmt == Fmt.FP4:
        return Fraction(FP4_MAGNITUDE[raw & 7] * (-1 if raw & 8 else 1), 2)
    if fmt in (Fmt.E4M3FN, Fmt.E5M2):
        bits, bias = (3, 7) if fmt == Fmt.E4M3FN else (2, 15)
        exponent = ((raw & 0x7f) >> bits) - bias
        significand = (1 << bits) + (raw & ((1 << bits) - 1))
        return (-1 if raw & 0x80 else 1) * significand * Fraction(2) ** (exponent - bits)
    return raw


@pytest.mark.parametrize("layout", ["m", "independent"])
@pytest.mark.parametrize("fmt_a,fmt_b,mx", [
    (Fmt.FP4, Fmt.FP4, False), (Fmt.FP4, Fmt.FP4, True),
    (Fmt.E4M3FN, Fmt.E5M2, True), (Fmt.INT8, Fmt.INT8, True),
    (Fmt.INT4, Fmt.INT4, False), (Fmt.INT8, Fmt.INT8, False),
], ids=["FP4", "MXFP4", "MX-E4M3xE5M2", "MXINT8", "INT4", "INT8"])
def test_group_matrix_products(compile_image, tmp_path, fmt_a, fmt_b, mx, layout):
    rows, cols, total_k = 2, 3, 64
    mode = input_mode(fmt_a, fmt_b, mx)
    terms = TERMS_PER_UPDATE[mode]
    rng = Random(731 + mode)
    # Keep the mathematical operands separate from the interleaved bus order.
    a = [[[raw_element(rng, fmt_a) for _ in range(total_k)] for _ in range(rows)]
         for _ in range(2)]
    b = [[[raw_element(rng, fmt_b) for _ in range(cols)] for _ in range(total_k)]
         for _ in range(2 if layout == "independent" else 1)]

    def sa(group, row, block):
        return 124 + 2 * group + row + block

    def sb(group, col, block):
        return 129 - 3 * group - col - 2 * block

    frames = []
    for start in range(0, total_k, terms):
        stop = start + terms
        block = start // 32
        tile_a = [a[g][r][start:stop] for r in range(rows) for g in range(2)]
        tile_b = [[matrix[k][c] for c in range(cols) for matrix in b] for k in range(start, stop)]
        scale_a = tuple(sa(g, r, block) for r in range(rows) for g in range(2)) if mx else ()
        scale_b = tuple(sb(g, c, block) for c in range(cols) for g in range(len(b))) if mx else ()
        txn = matrix_update(tile_a, tile_b, fmt_a, fmt_b, 0, start == 0, stop == total_k,
                            mx=mx, scale_a=scale_a, scale_b=scale_b, layout=layout)
        frames.extend((Frame(txn), Frame(), Frame()))  # Same context can issue every third cycle.
    frames.extend([Frame()] * DEFAULT_WRITEBACK_DELAY)
    frames.extend(reads(0, rows))
    _, after = simulate(compile_image, tmp_path, frames, rows, cols)
    for r, output in enumerate(after[-rows:]):
        assert output[3]
        actual = row_values(output, cols, 2, mx or mode == Mode.FP4)
        for c, g in product(range(cols), range(2)):
            bg = g if layout == "independent" else 0
            expected = 0
            for k in range(total_k):
                value = exact_element(a[g][r][k], fmt_a) * exact_element(b[bg][k][c], fmt_b)
                if mx:
                    power = sa(g, r, k // 32) + sb(bg, c, k // 32) - 254
                    value *= Fraction(2) ** (power - (12 if mode == Mode.INT8 else 0))
                expected += value
            assert actual[2*c + g] == expected, (r, c, g)


def single_product(rows, cols, row, col, group=0, *, fmt=Fmt.INT4, ctx=0, last=True, layout="n"):
    mode = input_mode(fmt, fmt, False)
    groups = 2 if mode in TWO_GROUPS else 1
    terms = TERMS_PER_UPDATE[mode]
    row_groups, col_groups = (groups, 1) if layout == "m" else (1, groups)
    a = [[0] * terms for _ in range(rows * row_groups)]
    b = [[0] * (cols * col_groups) for _ in range(terms)]
    a[row * row_groups + (group if layout == "m" else 0)][-1] = ONE.get(fmt, 1)
    b[-1][col * col_groups + (group if layout == "n" else 0)] = ONE.get(fmt, 1)
    return matrix_update(a, b, fmt, fmt, ctx, True, last, layout=layout)


@pytest.mark.parametrize("layout", ["n", "m"])
def test_single_coordinate(compile_image, tmp_path, layout):
    frames, checks = [], []
    for row, col, group in product(range(4), range(4), range(2)):
        frames.append(Frame(single_product(4, 4, row, col, group, layout=layout)))
        frames.extend([Frame()] * DEFAULT_WRITEBACK_DELAY)
        checks.append((len(frames), row, col, group))
        frames.extend(reads(0, 4))
    _, after = simulate(compile_image, tmp_path, frames)
    for start, row, col, group in checks:
        actual = [value for r in range(4) for value in row_values(after[start + r], 4, 2, False)]
        expected = [0] * 32
        expected[row * 8 + 2 * col + group] = 1
        assert actual == expected


def test_reset_drain_and_concurrent_read(compile_image, tmp_path):
    a0 = single_product(4, 4, 2, 1, ctx=0, last=False)
    a1 = single_product(4, 4, 1, 3, 1, ctx=1, last=False)
    a2 = single_product(4, 4, 3, 2, ctx=2, last=False)
    # Put a transaction in each front-end stage and the core, then reset between edges.
    frames = [Frame(a0), Frame(a1), Frame(a2), Frame(replace(a0, first=False, last=True))]
    assert_reset = len(frames)
    frames.append(Frame(rst_n=False, selected=0, release=True))
    frames.extend([Frame()] * DEFAULT_WRITEBACK_DELAY)
    # Restart in a different mode. Ingress remains busy while all rows of ctx 0 are read.
    a0 = single_product(4, 4, 3, 1, 1, ctx=0, fmt=Fmt.INT8)
    a1 = single_product(4, 4, 1, 3, 1, ctx=1, last=False, fmt=Fmt.INT8)
    a2 = single_product(4, 4, 3, 2, ctx=2, last=False, fmt=Fmt.INT8)
    frames.extend((Frame(a0), Frame(a1), Frame(a2)))
    for _ in range(4):
        frames.extend((Frame(), Frame(replace(a1, first=False)), Frame(replace(a2, first=False))))
    concurrent = len(frames)
    frames.extend((
        Frame(selected=0, row=0),
        Frame(selected=0, row=1),
        Frame(replace(a2, first=False), selected=0, row=2),
        Frame(replace(a1, first=False), selected=0, row=3, release=True),
        Frame(a0),
        Frame(replace(a2, first=False, last=True)),
        Frame(replace(a1, first=False, last=True)),
    ))
    frames.extend([Frame()] * DEFAULT_WRITEBACK_DELAY)
    for ctx in (1, 2, 0):
        frames.extend(reads(ctx, 4))
    drained = len(frames) - 1
    frames.append(Frame(single_product(4, 4, 3, 1, fmt=Fmt.BF16)))
    frames.extend([Frame()] * DEFAULT_WRITEBACK_DELAY)
    frames.extend(reads(0, 4))
    # Reset with a nonzero released row still in the output register.
    frames.append(Frame(rst_n=False))
    before, after = simulate(compile_image, tmp_path, frames)
    reset_outputs = (7, 0, 1, 0, 0, 0, 0, 0)
    assert before[assert_reset] == reset_outputs
    assert [after[concurrent + row][3] for row in range(4)] == [1] * 4
    assert all(after[concurrent + row][2] == 0 for row in range(4))
    assert after[concurrent + 3][0] == 1
    assert after[concurrent + 4][0] == 0

    old_result = (1, 0, 1 << 51, Mode.INT8, 0)
    assert after[drained] == (7, 0, 1, *old_result)
    assert before[drained + 1] == (7, 0, 1, *old_result)
    assert after[drained + 1] == (6, 0, 0, 0, 0, 0, 0, 0)
    assert after[-2][3] == 1 and after[-2][6] == Mode.BF16
    assert row_values(after[-2], 4, 1, True) == [0, 1, 0, 0]
    assert before[-1] == reset_outputs


@pytest.mark.parametrize("rows,cols,input_pipe,broadcast_pipe,read_pipe", [
    *((2, 2, *pipes) for pipes in product((0, 1), repeat=3)),
    (8, 8, 1, 1, 1), (3, 2, 1, 1, 1), (1, 1, 0, 0, 0),
])
def test_parameterized_smoke(compile_image, tmp_path, rows, cols, input_pipe, broadcast_pipe, read_pipe):
    delay = 12 + input_pipe + broadcast_pipe
    txn = single_product(rows, cols, rows - 1, cols - 1, fmt=Fmt.INT16)
    frames = [Frame(txn), *([Frame()] * delay)]
    if rows & (rows - 1) or rows == 1:
        frames.append(Frame(selected=0, row=rows, release=True))
    frames.extend(reads(0, rows))
    before, after = simulate(compile_image, tmp_path, frames, rows, cols,
                             input_pipe, broadcast_pipe, read_pipe)
    assert after[0][:3] == (6, 0, 0)
    assert all(out[1] == 0 for out in after[:delay])
    assert after[delay][:3] == (6, 1, 1)
    assert after[-1][:3] == (7, 0, 1)
    result = after[-1] if read_pipe else before[-1]
    assert result[3] == 1
    assert row_values(result, cols, 1, False) == [0] * (cols - 1) + [1]
    assert result[5] == 0
