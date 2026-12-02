#!/usr/bin/env python3
"""Summarize DC reports and compare the A runs with the archived baselines."""

import argparse
import csv
from decimal import Decimal
from pathlib import Path
import re
import sys


POINTS = ("0p800ns", "2p000ns")
STAGES = ("E3_E4", "E6_E7")
NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
CORE_REPORTS = ("qor", "area", "delay_max", "clock_gating", "power")
FLAGS = re.MULTILINE


def required(pattern, report, label):
    match = re.search(pattern, report, FLAGS)
    if not match:
        raise ValueError(f"missing {label}")
    return match.groups()


def metric(report, label, optional=False):
    pattern = rf"^\s*{re.escape(label)}\s*:\s*({NUMBER})\s*$"
    if optional and not re.search(pattern, report, FLAGS):
        return Decimal(0)  # DC omits a DRC category when it has no violations.
    return Decimal(required(pattern, report, label)[0])


def report(directory, name):
    path = directory / f"mac_core_{name}.rpt"
    return path.read_text(errors="replace")


def core_metrics(directory):
    reports = {name: report(directory, name) for name in CORE_REPORTS}
    qor, area, timing, gating, power = [reports[name] for name in CORE_REPORTS]
    fields = {}
    fields["cell_area_um2"] = metric(area, "Total cell area")
    fields["combinational_area_um2"] = metric(area, "Combinational area")
    fields["noncombinational_area_um2"] = metric(area, "Noncombinational area")
    for kind, design_line in (("setup", r"Design"), ("hold", r"Design \(Hold\)")):
        pattern = (rf"^\s*{design_line}\s+WNS:\s*({NUMBER})\s+TNS:\s*({NUMBER})"
                   r"\s+Number of Violating Paths:\s*(\d+)")
        wns, tns, count = required(pattern, qor, f"{kind} design WNS/TNS")
        fields[f"{kind}_wns_ns"] = Decimal(wns)
        fields[f"{kind}_tns_ns"] = Decimal(tns)
        fields[f"{kind}_violating_paths"] = int(count)
    slacks = re.findall(rf"^\s*slack\s+\((?:MET|VIOLATED)\)\s+({NUMBER})", timing, FLAGS)
    if not slacks:
        raise ValueError("missing setup slack in delay_max")
    fields["worst_reported_setup_slack_ns"] = min(map(Decimal, slacks))
    fields["drc_nets_with_violations"] = metric(qor, "Nets With Violations")
    for constraint in ("Trans", "Cap", "Fanout"):
        fields[f"drc_max_{constraint.lower()}_violations"] = metric(
            qor, f"Max {constraint} Violations", optional=True)
    fields["flip_flops"] = int(required(r"\bTotal number of registers\s*\|\s*(\d+)", gating, "FF count")[0])
    fields["icgs"] = int(required(r"\bNumber of Clock gating elements\s*\|\s*(\d+)", gating, "ICG count")[0])
    # Use the Total column because DC can print the other columns in different units.
    power_value, unit = required(rf"^Total\s+(?:{NUMBER}\s+[munp]?W\s+){{3}}({NUMBER})\s+([munp]?W)",
                                 power, "default-activity total power")
    fields["default_activity_power_mw"] = Decimal(power_value) * {
        "W": Decimal("1000"), "mW": Decimal("1"), "uW": Decimal("0.001"),
        "nW": Decimal("0.000001"), "pW": Decimal("0.000000001"),
    }[unit]
    return fields


def full_path(path):
    # One SMIC leaf instance per combinational level, deduplicating input/output pins.
    start = path.split()[0]
    end = required(r"^\s*Endpoint:\s*(\S+)", path, "endpoint")[0]
    group = required(r"^\s*Path Group:\s*(\S+)", path, "path group")[0]
    arrival = required(rf"^\s*data arrival time\s*({NUMBER})", path, "data arrival")[0]
    slack = required(rf"^\s*slack\s+\((?:MET|VIOLATED)\)\s*({NUMBER})", path, "path slack")[0]
    data_rows = path.split("data arrival time", maxsplit=1)[0]
    smic_pins = set(re.findall(r"^\s*(\S+)/\S+\s+\([^\s()]*140P9T35R\)", data_rows, FLAGS))
    if start not in smic_pins or end not in smic_pins:
        raise ValueError(f"missing mapped launch or capture cell in path {start} -> {end}")
    levels = len(smic_pins - {start, end})
    return start, end, group, levels, Decimal(arrival), Decimal(slack)


def worst_full_path(text):
    paths = re.split(r"^\s*Startpoint:\s*", text, flags=FLAGS)[1:]
    if not paths:
        raise ValueError("no full timing path")
    return min(map(full_path, paths), key=lambda path: (path[-1], -path[-2]))


def read_fingerprints(path):
    fingerprints = []
    for line in path.read_text().splitlines():
        digest, name = line.split(maxsplit=1)
        fingerprints.append((Path(name).name, digest))
    return fingerprints


def differences(point, baseline, other):
    for metric_name, value in baseline.items():
        new_value = other[metric_name]
        delta = new_value - value
        percent = f"{Decimal(delta) * 100 / Decimal(value):.4f}" if value else ""
        yield point, metric_name, value, new_value, delta, percent


def write_csv(path, columns, rows):
    with path.open("w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(columns)
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="run directory containing <period>/<A|B>/rpts and log")
    args = parser.parse_args()
    bundle = Path(__file__).resolve().parent
    comparison, reproduction, paths = [], [], []
    errors = []

    for point in POINTS:
        metrics = {}
        archive = bundle / "archive" / point
        for variant in ("A", "B"):
            result = args.run / point / variant
            print(f"{point} {variant}: {result}")
            try:
                metrics[variant] = core_metrics(result / "rpts")
            except (OSError, ValueError) as exc:
                errors.append(f"{result}: {exc}")

            try:
                expected = read_fingerprints(bundle / f"rtl_{variant}.sha256")
                actual = read_fingerprints(result / "log/rtl.sha256")
                if actual != expected:
                    raise ValueError("RTL hashes or read order differ from the bundle")
                if variant == "A" and actual != read_fingerprints(archive / "rtl.sha256"):
                    raise ValueError("A RTL hashes or read order differ from the archive")
            except (OSError, ValueError) as exc:
                errors.append(f"{result}: {exc}")

            for stage in STAGES:
                try:
                    stage_report = report(result / "rpts", f"{stage}_full")
                    matched, pins = required(r"^Matched FFs: (\d+); D pins: (\d+)", stage_report, "probe counts")
                    if not int(pins):
                        raise ValueError("no matched D pins")
                    paths.append((point, variant, stage, matched, pins, *worst_full_path(stage_report)))
                except (OSError, ValueError) as exc:
                    errors.append(f"{result} {stage}: {exc}")

        if "A" in metrics and "B" in metrics:
            comparison.extend(differences(point, metrics["A"], metrics["B"]))
        if "A" in metrics:
            try:
                reproduction.extend(differences(point, core_metrics(archive / "rpts"), metrics["A"]))
            except (OSError, ValueError) as exc:
                errors.append(f"{archive}: {exc}")

    write_csv(args.run / "summary.csv", ("point", "metric", "a", "b", "b_minus_a", "delta_pct_of_a"), comparison)
    write_csv(args.run / "a_vs_archive.csv", ("point", "metric", "archive", "a", "a_minus_archive",
                                              "delta_pct_of_archive"), reproduction)
    write_csv(args.run / "stage_paths.csv", ("point", "variant", "stage", "matched_ffs", "matched_d_pins",
                                             "startpoint", "endpoint", "path_group", "comb_cell_levels",
                                             "data_arrival_ns", "slack_ns"), paths)
    for error in errors:
        print(f"ERROR: {error}", file=sys.stderr)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
