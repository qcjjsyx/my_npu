# Invoked by run_all.sh from a fresh work directory for a single point and variant.
set root $::env(REDUCTION_DC_ROOT)
set period_tag $::env(REDUCTION_DC_POINT)
set variant $::env(REDUCTION_DC_VARIANT)
set top mac_core
set rtl_mac [file join $root rtl $variant]
set max_cores 16
set icg scc28nhkcp_hsc35p140_rvt_tt_v0p9_25c_basic/CLKLANQV4_140P9T35R
set sdc [file join $root dc top_${period_tag}.sdc]
set disable_sdc [file join $root dc disable.sdc]

switch -- $period_tag {
    0p800ns { set CLK_PERIOD 0.800; set high_frequency 1 }
    2p000ns { set CLK_PERIOD 2.000; set high_frequency 0 }
    default { error "Unknown synthesis point $period_tag" }
}

set search_path [list . $rtl_mac]
set target_library [list $::env(SMIC_LIB)]
set synthetic_library {}
foreach lib {dft_jtag dw_foundation dft_lbist standard dft_mbist} {
    lappend synthetic_library [file join $::env(SYNOPSYS_SYN_LIB) ${lib}.sldb]
}
set link_library [concat [list *] $target_library $synthetic_library]
set enable_page_mode false

set order_file [open [file join $root rtl_files.f] r]
set rtl_files {}
foreach name [split [read $order_file] "\n"] {
    set name [string trim $name]
    if {$name ne ""} {
        set path [file join $rtl_mac $name]
        if {![file isfile $path]} { error "Missing RTL file: $path" }
        lappend rtl_files $path
    }
}
close $order_file
set order_log [open ../log/rtl_read_order.txt w]
puts $order_log [join $rtl_files "\n"]
close $order_log
exec sha256sum -- {*}$rtl_files > ../log/rtl.sha256
exec sha256sum -- $disable_sdc $sdc [file join $root dc run_dc.tcl] > ../log/constraints_and_flow.sha256

if {[sizeof_collection [get_lib_cells -quiet */PUL*]] > 0} {
    set_dont_use [get_lib_cells -quiet */PUL*]
}
set hdlin_shorten_long_module_name true
set hdlin_module_name_limit 255
set_svf ../output/${top}.svf
set_host_options -max_cores $max_cores
file mkdir analyze
define_design_lib work -path ./analyze
set_clock_gating_style -positive_edge_logic integrated:$icg \
    -control_point before -minimum_bitwidth 4 -max_fanout 32

analyze -format verilog -lib work $rtl_files > ../log/analyze.log
elaborate $top -lib work
current_design $top
check_design > ../rpts/${top}_read.check
link
write -output ../db/${top}.readrtl.ddc -format ddc -hierarchy
write -output ../output/${top}.readrtl.v -format verilog -hierarchy

set uniquify_naming_style ${top}_%s_%d
current_design $top
uniquify
link
source -echo -verbose $disable_sdc
source -echo -verbose $sdc

if {$high_frequency} {
    set critical_range [expr {0.15 * $CLK_PERIOD}]
    set_critical_range $critical_range [current_design]
    set in_ports [remove_from_collection [all_inputs] [get_ports {clk rst_n}]]
    group_path -name REG2REG -from [all_registers -clock_pins] \
        -to [all_registers -data_pins] -weight 5 -critical_range $critical_range
    group_path -name IN2REG -from $in_ports \
        -to [all_registers -data_pins] -weight 1 -critical_range $critical_range
    group_path -name REG2OUT -from [all_registers -clock_pins] \
        -to [all_outputs] -weight 1 -critical_range $critical_range
    set passes {compile_ultra -gate_clock; compile_ultra -incremental; compile_ultra -incremental -only_design_rule}
} else {
    set critical_range 0.20
    set_critical_range $critical_range [current_design]
    set passes {compile_ultra -gate_clock; optimize_netlist -area; compile_ultra -incremental -only_design_rule}
}

set config [open ../log/config.txt w]
puts $config "variant=$variant"
puts $config "top=$top"
puts $config "period_ns=$CLK_PERIOD"
puts $config "library=$target_library"
puts $config "synthetic_library=$synthetic_library"
puts $config "setup_uncertainty_ns=0.150"
puts $config "hold_uncertainty_ns=0.050"
puts $config "max_input_output_delay_ns=[format %.3f [expr {0.30 * $CLK_PERIOD}]]"
puts $config "min_input_delay_ns=0.080"
puts $config "min_output_delay_ns=0.000"
puts $config "critical_range_ns=$critical_range"
puts $config "icg=$icg"
puts $config "icg_minimum_bitwidth=4"
puts $config "icg_max_fanout=32"
puts $config "max_cores=$max_cores"
puts $config "compile_passes=$passes"
close $config

set_app_var compile_seqmap_propagate_constants true
set_app_var compile_seqmap_propagate_high_effort true
set_app_var case_analysis_with_logic_constants true
set_app_var compile_advanced_fix_multiple_port_nets true
set_app_var compile_enable_register_merging true
set_app_var compile_seqmap_enable_output_inversion true
set_app_var access_internal_pins true
set_app_var report_default_significant_digits 3
if {$high_frequency} {
    set_app_var compile_timing_high_effort_tns true
}
set_app_var ungroup_keep_original_design false
set_app_var compile_ultra_ungroup_small_hierarchies true
set_app_var compile_ultra_ungroup_dw true
set_app_var timing_enable_multiple_clocks_per_reg true
if {$high_frequency} {
    catch {set_dp_smartgen_options -optimize_for speed}
}
set_app_var dc_allow_rtl_pg true
set_app_var bind_unused_hierarchical_pins true
set_app_var enable_recovery_removal_arcs true
set_app_var hdlin_check_no_latch true
set_app_var hdlin_reporting_level verbose
set_app_var hdlin_enable_configurations true
set_app_var hdlin_enable_hier_naming true
set_app_var synlib_wait_for_design_license [list "DesignWare"]
set_fix_multiple_port_nets -all -buffer_constants
set_fix_hold [get_clocks clk]
set_app_var write_sdc_output_lumped_net_capacitance false
set_app_var write_sdc_output_net_resistance false
set_app_var sdc_write_unambiguous_names true

if {$high_frequency} {
    set_cost_priority {max_delay max_transition max_fanout max_capacitance}
    compile_ultra -gate_clock
    compile_ultra -incremental
    set_cost_priority {max_transition max_fanout max_capacitance max_delay}
} else {
    set_cost_priority {max_transition max_fanout max_capacitance max_delay}
    compile_ultra -gate_clock
    optimize_netlist -area
}
compile_ultra -incremental -only_design_rule

set_app_var verilogout_no_tri true
change_names -rules verilog -hierarchy
write -format ddc -hierarchy -output ../output/${top}.mapped.ddc
write -f verilog -hierarchy -output ../output/${top}.mapped.v
write_sdf ../output/${top}.sdf
write_sdc ../output/${top}.sdc

report_constraint -all_violators > ../rpts/${top}_all_vios1.rpt
report_constraint -nosp -all_violators > ../rpts/${top}_vio_sum.rpt
report_qor > ../rpts/${top}_qor.rpt
report_power > ../rpts/${top}_power.rpt
report_clock_gating > ../rpts/${top}_clock_gating.rpt
report_area > ../rpts/${top}_area.rpt
report_area -hierarchy > ../rpts/${top}_area_hie.rpt
report_timing -delay max > ../rpts/${top}_delay_max.rpt
report_timing -delay min > ../rpts/${top}_delay_min.rpt
check_design > ../rpts/${top}_check_design.rpt
check_timing > ../rpts/${top}_check_timing.rpt
report_timing -delay max -max_paths 50 -nworst 1 -path_type end -nosplit \
    > ../rpts/${top}_timing_top50.rpt
report_timing -delay max -max_paths 10 -nworst 1 -input_pins -nets -transition_time -capacitance -nosplit \
    > ../rpts/${top}_timing_top10_full.rpt

proc report_stage {tag expr} {
    set cells [filter_collection [all_registers -edge_triggered] $expr]
    set d_pins [filter_collection [all_registers -data_pins] $expr]
    set count [sizeof_collection $d_pins]
    redirect ../rpts/mac_core_${tag}_full.rpt {
        puts "Endpoint filter: $expr"
        puts "Matched FFs: [sizeof_collection $cells]; D pins: $count"
        if {$count > 0} {
            report_timing -delay max -from [all_registers -clock_pins] -to $d_pins \
                -max_paths 10 -nworst 1 -path_type full -input_pins -nets -nosplit
        } else {
            puts "No matching leaf data input pins for $tag"
        }
    }
}

report_stage E3_E4 {full_name =~ *o_tree_a_reg* || full_name =~ *o_tree_b_reg* || full_name =~ *align*o_e_*_reg*}
report_stage E6_E7 {full_name =~ *reduce*o_n_*_reg* || full_name =~ *reduce*o_e_*_reg* || full_name =~ *reduce*o_h_*_reg*}

set_svf -off
puts "INFO: DC ablation complete ($period_tag $variant)"
exit
