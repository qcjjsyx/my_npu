"""Cycle comparison at shared RTL boundaries and a raw-code dot-product oracle."""

from dataclasses import replace
from itertools import product
from pathlib import Path
from random import Random
import subprocess

import pytest

from hardware.verification.tests.test_new_arch_mac_core import (
    MODES,
    ROOT,
    Frame,
    bits,
    compare_trace,
    constant_input,
    random_input,
    raw_input,
    run,
    test_acc_align_and_rne_against_fixed_model_and_exact_oracle,
    test_acc_float_t_minus_one_is_rejected,
    test_core_dot_length_16384,
    test_core_interleaved_all_modes,
    test_core_monitor_rejects_illegal_input,
    test_core_release_accept_and_commit_in_same_cycle,
    test_core_reset_clears_slots_and_cancels_work,
    write_frames,
)
from reference.new_arch.forward import Mode, forward_groups
from reference.new_arch.input_convert import SourceFormat as Fmt
from reference.new_arch.mac_core import MacCoreModel, MacInput


HERE = Path(__file__).resolve().parent
PACKED = (Mode.FP4, Mode.INT4)
FILES = {"A": ROOT / "hardware/filelists/new_arch_mac.f", "B": HERE / "mac_b.f"}
FP4_COEFFICIENT = (0, 1, 2, 3, 4, 6, 8, 12, 0, -1, -2, -3, -4, -6, -8, -12)


def build(directory, filelist, top, monitor=False):
    image = directory / f"{filelist.stem}_{top}.vvp"
    cmd = ["iverilog", "-g2001", "-s", f"tb_new_arch_mac_{top}", "-o", str(image),
           "-f", str(filelist)]
    if monitor:
        cmd += ["-s", "tb_reduction_boundaries", str(HERE / "tb_boundaries.v")]
    cmd += ["hardware/verification/tb/tb_new_arch_mac_forward.v",
            "hardware/verification/tb/tb_new_arch_mac_core.v"]
    subprocess.run(cmd, cwd=ROOT, check=True, timeout=30)
    return image


@pytest.fixture(scope="module")
def images(tmp_path_factory):
    """Run the original full-core suite against the B filelist."""
    directory = tmp_path_factory.mktemp("core_b")
    return {top: build(directory, FILES["B"], top) for top in ("core", "acc_arithmetic")}


@pytest.fixture(scope="module")
def boundary_images(tmp_path_factory):
    directory = tmp_path_factory.mktemp("boundaries")
    return {variant: build(directory, path, "core", monitor=True)
            for variant, path in FILES.items()}


def nibble_word(nibbles):
    return sum(code << (4 * slot) for slot, code in enumerate(nibbles))


def one_product(lane, slot, a_code, b_code):
    a, b = [0] * 16, [0] * 16
    a[lane], b[lane] = a_code << (4 * slot), b_code << (4 * slot)
    return a, b


def packed_patterns(mode, rng):
    neg = 15 if mode == Mode.FP4 else 9
    a = [0x7777] * 16
    for slots in ((7, 7, 7, 7), (neg, neg, neg, neg),
                  (7, 7, neg, neg), (neg, neg, 7, 7), (7, neg, neg, 7)):
        yield a, [nibble_word(slots)] * 16

    # A single signed product in every (group, front end, product) position.
    for lane, slot in product(range(16), range(4)):
        yield one_product(lane, slot, 7, neg)

    # Exhaust all legal scalar code pairs. The site rotates across the core.
    codes = [code for code in range(16) if mode == Mode.FP4 or code != 8]
    for index, (a_code, b_code) in enumerate(product(codes, repeat=2)):
        yield one_product(index // 4 % 16, index % 4, a_code, b_code)

    for _ in range(256):
        yield tuple([nibble_word(rng.choices(codes, k=4)) for _ in range(16)] for _ in range(2))


def raw_dot(mode, a_words, b_words):
    # E2M1 coefficients are in units of 1/2. INT4 codes are two's complement.
    coefficients = FP4_COEFFICIENT if mode == Mode.FP4 else tuple(range(8)) + tuple(range(-8, 0))
    groups = [0, 0]
    for a_word, b_word in zip(a_words, b_words, strict=True):
        for slot in range(4):
            a = coefficients[(a_word >> (4 * slot)) & 15]
            b = coefficients[(b_word >> (4 * slot)) & 15]
            groups[slot // 2] += a * b
    return groups


def transactions(mode, mx):
    rng = Random(0xA811 + 2 * mode + mx)
    if mode in PACKED:
        return [(raw_input(MacInput(mode, 0, mx=mx), a, b), raw_dot(mode, a, b))
                for a, b in packed_patterns(mode, rng)]

    txn = MacInput(mode, 0, mx=mx)
    formats = list(product((Fmt.E4M3FN, Fmt.E5M2), repeat=2))
    samples = [(random_input(txn, rng, formats[i % 4] if mode == Mode.FP8 else None), None)
               for i in range(96)]
    if mode == Mode.FP16:
        # A negative high limb and a low sum that carries across bit 19.
        samples[:0] = [(constant_input(txn, 0x6FFF, 0xEFFF), None)]
    return samples


def sum_records(txn, exact_n):
    if exact_n is None:
        return [group.sum_record() for group in forward_groups(
            txn.mode, txn.mx, txn.a, txn.b, txn.scale_a, txn.scale_b)]
    records = []
    for group, n in enumerate(exact_n):
        shift = 8 * group
        h = ((txn.scale_a >> shift) & 255) + ((txn.scale_b >> shift) & 255) - 254 if txn.mx else 0
        records.append((n, -2 if txn.mode == Mode.FP4 else 0, h) if n else (0, 0, 0))
    return records


@pytest.mark.parametrize("mode,mx", MODES)
def test_shared_boundaries(boundary_images, tmp_path, mode, mx):
    samples = transactions(mode, mx)
    # Reset with pending work before R_SUM, then after R_SUM but before E11.
    vectors = [(Frame(rst_n=False), None)]
    for wait in (0, 5):
        for ctx, (txn, n) in enumerate(samples[:3]):
            vectors.append((Frame(replace(txn, ctx=ctx)), n))
        vectors.extend([(Frame(), None)] * wait)
        vectors.append((Frame(samples[0][0], rst_n=False), samples[0][1]))

    for index, (txn, n) in enumerate(samples):
        ctx = index % 3
        if mode == Mode.FP4:
            # Different extrema for both groups, with per-block variation.
            sa, sb = ((0xFE00, 0xFE00), (0x00FE, 0x00FE))[index % 2]
        else:
            # Keep the two halves of every MX dot32 under the same scales.
            sa, sb = 0xFE00 + ctx, 0x0102 + (ctx << 8)
        txn = replace(txn, ctx=ctx, first=index < 3, last=index >= len(samples) - 3,
                      scale_a=sa, scale_b=sb)
        vectors.append((Frame(txn, selected=ctx, x_unused=mode in (Mode.BF16, Mode.FP16, Mode.INT16)), n))
        if index % 11 == 10:
            vectors.append((Frame(), None))

    vectors.extend([(Frame(selected=0), None)] * 12)
    vectors.extend((Frame(selected=ctx, ready=True), None) for ctx in range(3))
    path = tmp_path / "frames.txt"
    write_frames(path, [frame for frame, _ in vectors])

    expected_sum, expected_wb, expected_prod, expected_max = [], [], [], []
    pipeline = [None] * 8
    last_sum = (0,) * 7
    model = MacCoreModel()
    for cycle, (frame, n) in enumerate(vectors):
        if frame.rst_n:
            pipeline = [(frame.txn, n) if frame.txn is not None else None, *pipeline[:7]]
        else:
            pipeline = [None] * 8
            last_sum = (0,) * 7
        if pipeline[2] is not None:
            expected_prod.append(cycle)
        if pipeline[3] is not None:
            expected_max.append(cycle)
        valid = pipeline[7] is not None
        if valid:
            txn, exact_n = pipeline[7]
            words = [bits(value, width) for record in sum_records(txn, exact_n)
                     for value, width in zip(record, (41, 10, 9), strict=True)]
            last_sum = (txn.meta, *words)
        expected_sum.append(("S", cycle, (int(valid), *last_sum)))
        commit = model.step(frame.txn, frame.selected, frame.ready, frame.rst_n)
        if commit is not None:
            expected_wb.append(("W", cycle, (commit.txn.meta, int(commit.txn.group_count == 2), *commit.states)))

    traces = {}
    for name, image in boundary_images.items():
        lines = run(image, path)
        (tmp_path / f"{name}.log").write_text("\n".join(lines) + "\n")
        assert f"PASS: {len(vectors)} cycles" in lines, lines[-10:]
        assert not any(line.startswith(("FAIL", "REJECT")) for line in lines)
        compare_trace([line for line in lines if line.startswith("S ")], expected_sum)
        compare_trace([line for line in lines if line.startswith("W ")], expected_wb)
        for kind, cycles in (("R_PROD", expected_prod), ("R_MAX", expected_max)):
            assert [int(line.split()[1]) for line in lines if line.startswith(kind + " ")] == cycles
        traces[name] = [line for line in lines if line.startswith(("B ", "W ", "P ", "A ", "R_", "S "))]
    assert traces["A"] == traces["B"]
    print(f"{mode.name}/mx={int(mx)}: {len(samples)} main inputs, {len(vectors)} cycles per variant, "
          f"{sum(values[0] for _, _, values in expected_sum)} valid R_SUM, {len(expected_wb)} E11 writes")
