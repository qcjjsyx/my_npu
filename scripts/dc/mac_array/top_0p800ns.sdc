# ============================================================================
# 28nm Timing & DRC Constraints for mac_core (High-Frequency / Fmax Sweep)
# Library: scc28nhkcp_hsc35p140_rvt_tt_v0p9_25c_basic (Time: 1ns, Cap: 1pF)
# Differences vs 02_opt_rtl:
#   1. CLK_PERIOD is parameterized (default 0.800 ns / 1.25 GHz, overridden by run_dc.tcl)
#   2. Removed set_max_area 0 and set_max_leakage_power 0 so DC focuses on timing
# ============================================================================

set CLK_NAME "clk"
if {![info exists CLK_PERIOD]} {
    set CLK_PERIOD 0.800
}

puts "INFO (top.sdc): CLK_PERIOD = $CLK_PERIOD ns ([format "%.1f" [expr {1000.0 / $CLK_PERIOD}]] MHz)"

# 1. Clock Definition, Uncertainty (Setup & Hold), and Transition
# Keep 150ps setup / 50ps hold uncertainty aligned with 01_baseline & 02_opt_rtl
create_clock -period $CLK_PERIOD -name $CLK_NAME [get_ports clk]
set_clock_uncertainty -setup 0.150 [get_clocks $CLK_NAME]
set_clock_uncertainty -hold  0.050 [get_clocks $CLK_NAME]
set_clock_transition  0.050 [get_clocks $CLK_NAME]

set_ideal_network -no_propagate [get_ports clk]
set_ideal_network -no_propagate [get_nets clk]
set_dont_touch_network [get_clocks $CLK_NAME]

# 2. Asynchronous Active-Low Reset Network Constraints
set_ideal_network -no_propagate [get_ports rst_n]
set_ideal_network -no_propagate [get_nets rst_n]
set_false_path -from [get_ports rst_n]

# 3. I/O Timing & Electrical Boundary Conditions (Fan-in Drive / Fan-out Load)
set ALL_IN_EX_CLK [remove_from_collection [all_inputs] [get_ports {clk rst_n}]]

# Max I/O delay scales with period (30%); Min I/O delay: 0.080 ns (upstream FF min Tck2q)
set_input_delay  -clock $CLK_NAME -max [expr {0.30 * $CLK_PERIOD}] $ALL_IN_EX_CLK
set_input_delay  -clock $CLK_NAME -min 0.080 $ALL_IN_EX_CLK
set_output_delay -clock $CLK_NAME -max [expr {0.30 * $CLK_PERIOD}] [all_outputs]
set_output_delay -clock $CLK_NAME -min 0.000 [all_outputs]

set_driving_cell -lib_cell BUFV4_140P9T35R -pin Z -no_design_rule $ALL_IN_EX_CLK
set_load [expr {4.0 * [load_of scc28nhkcp_hsc35p140_rvt_tt_v0p9_25c_basic/BUFV4_140P9T35R/I]}] [all_outputs]

# 4. 28nm Design Rule Constraints (kept aligned with 01_baseline & 02_opt_rtl)
set_max_fanout      16    [current_design]
set_max_transition  0.150 [current_design]
set_max_capacitance 0.100 [current_design]
