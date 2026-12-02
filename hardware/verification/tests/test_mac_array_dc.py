"""Offline tests for the SMIC DC report parser, without a DC installation."""

from pathlib import Path
import runpy

import pytest


ROOT = Path(__file__).resolve().parents[3]
DC = runpy.run_path(str(ROOT / "scripts/dc/mac_array/summarize.py"))


def make_reports(directory, total, hierarchy="", *, no_reg2reg=False):
    reports = directory / "rpts"
    reports.mkdir(parents=True)
    files = {
        "area.rpt": f"Combinational area: {total - 10}\nNoncombinational area: 10\nTotal cell area: {total}\n",
        "area_hierarchy.rpt": "Hierarchical area distribution\n" + hierarchy,
        "cell_counts.txt": "ff=32\nicg=4\n",
        "qor.rpt": (
            "  Design  WNS: 0.042  TNS: 0.087   Number of Violating Paths: 3\n"
            "  Design (Hold)  WNS: -0.010  TNS: -0.018   Number of Violating Paths: 2\n"
        ),
        "constraints.rpt": (
            "Report : constraint\n"
            "   max_transition\n   net1  0.150  0.153  -0.003  (VIOLATED)\n"
            "   max_fanout\n   net2  16.000  31.000  -15.000  (VIOLATED)\n"
            "   max_capacitance\n   net3  0.100  0.110  -0.010  (VIOLATED)\n"
            "   max_leakage_power\n   mac_array 0.000 127.454 -127.454 (VIOLATED)\n"
        ),
        "power.rpt": "Total 8.7040 mW 2.6444 mW 105.7182 uW 11.4541 mW\n",
    }
    # The v2 array reports have no combinational IN2OUT path group.
    for group in ("REG2REG", "IN2REG", "REG2OUT"):
        files[f"{group}.rpt"] = (
            "  Startpoint: source_reg (rising edge-triggered flip-flop clocked by clk)\n"
            "  Endpoint: sink_reg (rising edge-triggered flip-flop clocked by clk)\n"
            "  data arrival time                                 0.638\n"
            "  data arrival time                                -0.638\n"
            "  slack (VIOLATED)                                 -0.042\n"
        )
    if no_reg2reg:
        files["REG2REG.rpt"] = "No paths.\n"
    for name, content in files.items():
        (reports / name).write_text(content, encoding="utf-8")
    return reports


def test_summarize_two_points(tmp_path):
    for point, side in (("0p800ns", 4), ("2p000ns", 8)):
        start = tmp_path / point
        cores = side * side
        converters = 32 * side
        make_reports(start / "mac_core", 200)
        make_reports(start / "mac_input_convert", 20, no_reg2reg=True)
        hierarchy = "".join(f"core{i} 200.0000 0.0 100.0000 100.0000 0.0000 mac_core\n"
                            for i in range(cores))
        hierarchy += "".join(f"convert{i} 20.0000 0.0 10.0000 10.0000 0.0000 mac_input_convert\n"
                             for i in range(converters))
        make_reports(start / f"array_{side}x{side}", 200 * cores + 20 * converters + 100, hierarchy)

    out = DC["summarize_run"](tmp_path)
    high = out["0p800ns"]["targets"]
    low = out["2p000ns"]["targets"]
    array = high["array_4x4"]
    assert array["cell_area_um2"] == 5860
    assert array["combinational_area_um2"] == 5850
    assert array["sequential_area_um2"] == 10
    assert array["ff"] == 32 and array["icg"] == 4
    assert array["drc"] == {"total": 3, "max_transition": 1, "max_fanout": 1, "max_capacitance": 1}
    assert array["setup"] == {"wns_ns": -0.042, "tns_ns": -0.087, "violations": 3}
    assert array["hold"] == {"wns_ns": -0.010, "tns_ns": -0.018, "violations": 2}
    assert array["estimated_power_mw"] == 11.4541
    assert set(array["worst_setup_paths"]) == {"REG2REG", "IN2REG", "REG2OUT"}
    assert array["worst_setup_paths"]["REG2OUT"] == {
        "startpoint": "source_reg", "endpoint": "sink_reg", "data_arrival_ns": 0.638, "slack_ns": -0.042,
    }
    assert array["area_breakdown"]["mac_core"]["area_um2"] == 3200
    assert array["area_breakdown"]["mac_input_convert"]["area_um2"] == 2560
    assert array["area_breakdown"]["broadcast_readout_wrapper"]["area_um2"] == 100
    assert sum(row["percent"] for row in array["area_breakdown"].values()) == pytest.approx(100)
    assert high["mac_input_convert"]["worst_setup_paths"]["REG2REG"] is None
    assert high["mac_core"]["peak_at_target_clock"]["INT16"]["tops"] == 0.020
    assert len(array["peak_at_target_clock"]) == 10
    assert array["peak_at_target_clock"]["MXFP4"]["tops"] == 2.56
    assert array["peak_at_target_clock"]["MXFP4"]["tops_per_mm2"] == pytest.approx(2.56e6 / 5860)
    assert low["array_8x8"]["peak_at_target_clock"]["FP8"]["tops"] == 2.048


def test_flat_has_total_metrics_without_fabricating_hierarchy(tmp_path):
    path = tmp_path / "array_4x4_flat"
    make_reports(path, 6000)
    target = DC["summarize_target"](path, 0.8)
    assert target["flow"] == "flat"
    assert target["cell_area_um2"] == 6000
    assert target["area_breakdown"] is None
    assert target["peak_at_target_clock"]["BF16"]["tops"] == 0.64


def test_missing_or_broken_reports_fail(tmp_path):
    path = tmp_path / "mac_core"
    reports = make_reports(path, 200)
    (reports / "power.rpt").write_text("Error: could not calculate power\n", encoding="utf-8")
    with pytest.raises(ValueError, match="power.rpt"):
        DC["summarize_target"](path, 0.8)
    with pytest.raises(ValueError, match="No complete synthesis"):
        DC["summarize_run"](tmp_path)


def test_hierarchy_requires_every_mapped_block(tmp_path):
    path = tmp_path / "array_4x4"
    make_reports(path, 6000, "core0 200.0000 0.0 100.0000 100.0000 0.0000 mac_core\n")
    with pytest.raises(ValueError, match="Expected 16 mac_core rows"):
        DC["summarize_target"](path, 0.8)


def test_constraint_report_without_rule_violations():
    assert DC["parse_drc"]("Report : constraint\n\n1\n") == {
        "total": 0, "max_transition": 0, "max_fanout": 0, "max_capacitance": 0,
    }


def test_transition_drc_counts_net_once_with_pin_details():
    report = (
        "Report : constraint\n"
        "   max_transition\n"
        "   n12452             0.150  0.153  -0.003  (VIOLATED)\n"
        "       PIN : U19814/B1 0.150  0.153  -0.003  (VIOLATED)\n"
        "       PIN:  U19813/ZN 0.150  0.153  -0.003  (VIOLATED)\n"
    )
    assert DC["parse_drc"](report) == {
        "total": 1, "max_fanout": 0, "max_transition": 1, "max_capacitance": 0,
    }


def test_path_parses_annotated_slack():
    report = (
        "  Startpoint: source_reg\n"
        "  Endpoint: sink_reg\n"
        "  data arrival time 0.638\n"
        "  slack (VIOLATED: increase significant digits) -0.000\n"
    )
    assert DC["parse_path"](report) == {
        "startpoint": "source_reg", "endpoint": "sink_reg", "data_arrival_ns": 0.638, "slack_ns": -0.0,
    }
