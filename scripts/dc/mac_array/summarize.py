#!/usr/bin/env python3
"""Read one mac_array DC run and emit structured TT logical-synthesis metrics."""

import argparse
import json
from pathlib import Path
import re


PERIOD_NS = {"0p800ns": 0.8, "2p000ns": 2.0}
PATH_GROUPS = ("REG2REG", "IN2REG", "REG2OUT")
DESIGN_RULES = ("max_fanout", "max_transition", "max_capacitance")
MULTIPLIES_PER_CORE = {
    "FP4": 64, "MXFP4": 64, "INT4": 64,
    "FP8": 32, "MXFP8": 32, "INT8": 32, "MXINT8": 32,
    "BF16": 16, "FP16": 8, "INT16": 8,
}
NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?"


def metric(text, pattern):
    match = re.search(pattern, text, re.MULTILINE)
    if match is None:
        raise ValueError(f"Missing report field: {pattern}")
    return match.groups()


def read_report(directory, name):
    path = directory / name
    text = path.read_text(encoding="utf-8")
    if not text.strip() or re.search(r"^\s*Error:", text, re.MULTILINE):
        raise ValueError(f"Empty or errored report: {path}")
    return text


def parse_timing(text, hold=False):
    design = r"Design\s+\(Hold\)" if hold else "Design"
    values = metric(text, rf"^\s*{design}\s+WNS:\s*({NUMBER})\s+TNS:\s*({NUMBER})"
                          r"\s+Number of Violating Paths:\s*(\d+)")
    # DC versions report violation magnitudes with or without a minus sign.
    wns, tns = (float(value) for value in values[:2])
    return dict(wns_ns=-abs(wns) if wns else 0.0, tns_ns=-abs(tns) if tns else 0.0,
                violations=int(values[2]))


def parse_path(text):
    if re.search(r"\bNo paths(?: found)?\b", text, re.IGNORECASE):
        return None
    return {
        "startpoint": metric(text, r"^\s*Startpoint:\s*(\S+)")[0],
        "endpoint": metric(text, r"^\s*Endpoint:\s*(\S+)")[0],
        "data_arrival_ns": float(metric(text, rf"^\s*data arrival time[ \t]+({NUMBER})")[0]),
        "slack_ns": float(metric(text, rf"^\s*slack\s+\([^)]+\)\s+({NUMBER})")[0]),
    }


def parse_drc(text):
    if "Report : constraint" not in text:
        raise ValueError("Missing DC constraint report header")
    counts = dict.fromkeys(DESIGN_RULES, 0)
    rule = None
    for line in text.splitlines():
        stripped = line.strip()
        if re.fullmatch(r"(?:max|min)_[a-z_]+", stripped):
            rule = stripped
        elif (rule in counts and stripped.endswith("(VIOLATED)")
              and not re.match(r"^PIN\s*:", stripped)):
            counts[rule] += 1
    return dict(total=sum(counts.values()), **counts)


def parse_power(text):
    value, unit = metric(text, rf"^\s*Total\s+{NUMBER}\s+\S+\s+{NUMBER}\s+\S+"
                              rf"\s+{NUMBER}\s+\S+\s+({NUMBER})\s+([munp]?W)\b")
    return float(value) * {"W": 1000, "mW": 1, "uW": 1e-3, "nW": 1e-6, "pW": 1e-9}[unit]


def area_breakdown(text, total, rows, cols):
    expected_counts = {"mac_core": rows * cols, "mac_input_convert": 16 * (rows + cols)}
    areas = {}
    for ref, count in expected_counts.items():
        entries = []
        for line in text.splitlines():
            words = line.split()
            # Global area (absolute and percent), local area (three fields), design ref.
            if len(words) >= 6 and words[-1] == ref and re.fullmatch(NUMBER, words[-6]):
                entries.append(float(words[-6]))
        if len(entries) != count:
            raise ValueError(f"Expected {count} {ref} rows in hierarchy report, got {len(entries)}")
        areas[ref] = sum(entries)
    wrapper = total - sum(areas.values())
    # The displayed hierarchy totals are rounded individually.
    if wrapper < -0.1:
        raise ValueError(f"Block areas exceed array cell area by {-wrapper:.3f} um²")
    areas["broadcast_readout_wrapper"] = max(wrapper, 0)
    return {name: {"area_um2": value, "percent": value / total * 100} for name, value in areas.items()}


def summarize_target(directory, period):
    name = directory.name
    reports = directory / "rpts"
    area_report = read_report(reports, "area.rpt")
    area = {field: float(metric(area_report, rf"^{label}:\s*({NUMBER})")[0]) for field, label in (
        ("cell_area_um2", "Total cell area"),
        ("combinational_area_um2", "Combinational area"),
        ("sequential_area_um2", "Noncombinational area"),
    )}
    counts = read_report(reports, "cell_counts.txt")
    qor = read_report(reports, "qor.rpt")
    target = {
        **area,
        "ff": int(metric(counts, r"^ff=(\d+)$")[0]),
        "icg": int(metric(counts, r"^icg=(\d+)$")[0]),
        "setup": parse_timing(qor),
        "hold": parse_timing(qor, hold=True),
        "drc": parse_drc(read_report(reports, "constraints.rpt")),
        "worst_setup_paths": {group: parse_path(read_report(reports, f"{group}.rpt"))
                              for group in PATH_GROUPS},
        "estimated_power_mw": parse_power(read_report(reports, "power.rpt")),
    }
    array = re.fullmatch(r"array_(\d+)x(\d+)(_flat)?", name)
    cores = 1 if name == "mac_core" else 0
    if array:
        rows, cols = (int(value) for value in array.groups()[:2])
        cores = rows * cols
        hierarchy = read_report(reports, "area_hierarchy.rpt")
        target["flow"] = "flat" if array[3] else "hier"
        target["area_breakdown"] = (None if array[3]
                                    else area_breakdown(hierarchy, area["cell_area_um2"], rows, cols))
    if cores:
        target["peak_at_target_clock"] = {}
        for mode, terms in MULTIPLIES_PER_CORE.items():
            tops = 2 * terms * cores / period / 1000  # II=1, two ops per MAC, period in ns.
            target["peak_at_target_clock"][mode] = {
                "tops": tops,
                "tops_per_mm2": tops * 1e6 / area["cell_area_um2"],
            }
    return target


def summarize_run(directory):
    points = {}
    for point, period in PERIOD_NS.items():
        path = directory / point
        if path.is_dir():
            points[point] = {
                "period_ns": period,
                "targets": {target.name: summarize_target(target, period)
                            for target in sorted(path.iterdir()) if target.is_dir()},
            }
    if not points or any(not point["targets"] for point in points.values()):
        raise ValueError(f"No complete synthesis targets at {directory}")
    return points


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="Server run directory containing point/target/rpts")
    args = parser.parse_args()
    try:
        print(json.dumps(summarize_run(args.run), indent=2, allow_nan=False))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
