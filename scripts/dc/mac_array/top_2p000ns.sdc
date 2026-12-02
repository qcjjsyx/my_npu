# ============================================================================
# 28nm Timing & DRC Constraints for mac_core (500 MHz / 2.000 ns)
# Library: scc28nhkcp_hsc35p140_rvt_tt_v0p9_25c_basic (Time: 1ns, Cap: 1pF)
# Kept aligned with 01_baseline for controlled A/B comparison.
# ============================================================================

set CLK_NAME   "clk"
set CLK_PERIOD 2.000

# 1. Clock Definition, Uncertainty (Setup & Hold), and Transition
create_clock -period $CLK_PERIOD -name $CLK_NAME [get_ports clk]
set_clock_uncertainty -setup 0.150 [get_clocks $CLK_NAME]
set_clock_uncertainty -hold  0.050 [get_clocks $CLK_NAME]
set_clock_transition  0.050 [get_clocks $CLK_NAME]

set_ideal_network -no_propagate [get_ports clk]
set_ideal_network -no_propagate [get_nets clk]
set_dont_touch_network [get_clocks $CLK_NAME]

# 2. Asynchronous Active-Low Reset Network Constraints
# Note: false_path matches 01_baseline; for signoff recovery/removal check on
# synchronously released rst_n, replace false_path with reset input_delay.
set_ideal_network -no_propagate [get_ports rst_n]
set_ideal_network -no_propagate [get_nets rst_n]
set_false_path -from [get_ports rst_n]

# 3. I/O Timing & Electrical Boundary Conditions (Fan-in Drive / Fan-out Load)
set ALL_IN_EX_CLK [remove_from_collection [all_inputs] [get_ports {clk rst_n}]]

# Max I/O delay: 30% of period (0.600 ns); Min I/O delay: 0.080 ns (upstream FF min Tck2q)
set_input_delay  -clock $CLK_NAME -max [expr {0.30 * $CLK_PERIOD}] $ALL_IN_EX_CLK
set_input_delay  -clock $CLK_NAME -min 0.080 $ALL_IN_EX_CLK
set_output_delay -clock $CLK_NAME -max [expr {0.30 * $CLK_PERIOD}] [all_outputs]
set_output_delay -clock $CLK_NAME -min 0.000 [all_outputs]

set_driving_cell -lib_cell BUFV4_140P9T35R -pin Z -no_design_rule $ALL_IN_EX_CLK
set_load [expr {4.0 * [load_of scc28nhkcp_hsc35p140_rvt_tt_v0p9_25c_basic/BUFV4_140P9T35R/I]}] [all_outputs]

# 4. 28nm Design Rule Constraints (Fanout, Transition, Capacitance)
set_max_fanout      16    [current_design]
set_max_transition  0.150 [current_design]
set_max_capacitance 0.100 [current_design]

# 5. Area & Leakage Power Optimization Targets
set_max_area          0
set_max_leakage_power 0
