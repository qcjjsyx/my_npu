# Sourced by the block and array entry points from each run's work directory.
set root $::env(MAC_ARRAY_DC_ROOT)
set point $::env(MAC_ARRAY_DC_POINT)
switch -- $point {
    0p800ns { set CLK_PERIOD 0.800; set high_frequency 1 }
    2p000ns { set CLK_PERIOD 2.000; set high_frequency 0 }
    default { error "Unknown synthesis point $point" }
}

set smic scc28nhkcp_hsc35p140_rvt_tt_v0p9_25c_basic
set icg_ref CLKLANQV4_140P9T35R
set search_path [list . $root]
set target_library [list $::env(SMIC_LIB)]
set synthetic_library {}
foreach lib {dft_jtag dw_foundation dft_lbist standard dft_mbist} {
    lappend synthetic_library [file join $::env(SYNOPSYS_SYN_LIB) ${lib}.sldb]
}
set link_library [concat [list *] $target_library $synthetic_library]
set enable_page_mode false
set_app_var auto_wire_load_selection false
set_app_var hdlin_check_no_latch true
set_app_var hdlin_shorten_long_module_name true
set_app_var hdlin_module_name_limit 255
set_app_var compile_seqmap_propagate_constants true
set_app_var compile_seqmap_propagate_high_effort true
set_app_var case_analysis_with_logic_constants true
set_app_var compile_advanced_fix_multiple_port_nets true
set_app_var compile_enable_register_merging true
set_app_var compile_seqmap_enable_output_inversion true
set_app_var access_internal_pins true
set_app_var report_default_significant_digits 3
set_app_var ungroup_keep_original_design false
set_app_var compile_ultra_ungroup_small_hierarchies true
set_app_var compile_ultra_ungroup_dw true
set_app_var timing_enable_multiple_clocks_per_reg true
set_app_var dc_allow_rtl_pg true
set_app_var bind_unused_hierarchical_pins true
set_app_var enable_recovery_removal_arcs true
set_app_var hdlin_reporting_level verbose
set_app_var hdlin_enable_configurations true
set_app_var hdlin_enable_hier_naming true
set_app_var synlib_wait_for_design_license [list DesignWare]
set_app_var write_sdc_output_lumped_net_capacitance false
set_app_var write_sdc_output_net_resistance false
set_app_var sdc_write_unambiguous_names true
if {$high_frequency} {
    set_app_var compile_timing_high_effort_tns true
    catch {set_dp_smartgen_options -optimize_for speed}
}

set_host_options -max_cores 16
define_design_lib work -path ../db
set_clock_gating_style -positive_edge_logic integrated:$smic/$icg_ref \
    -control_point before -minimum_bitwidth 4 -max_fanout 32
if {[sizeof_collection [get_lib_cells -quiet */PUL*]] > 0} {
    set_dont_use [get_lib_cells -quiet */PUL*]
}

proc analyze_sources {filelist} {
    set filelist [open [file join $::root hardware filelists $filelist] r]
    set sources {}
    foreach name [split [read $filelist] "\n"] {
        set name [string trim $name]
        if {$name ne ""} {
            lappend sources [file join $::root $name]
        }
    }
    close $filelist
    set order [open ../log/rtl_read_order.txt w]
    puts $order [join $sources "\n"]
    close $order
    exec sha256sum -- {*}$sources > ../log/rtl.sha256
    analyze -format verilog -lib work $sources > ../log/analyze.log
}

proc constrain_design {} {
    global root point CLK_PERIOD high_frequency smic
    set_operating_conditions -library $smic tt_v0p9_25c
    source -echo -verbose [file join $root dc disable.sdc]
    source -echo -verbose [file join $root dc top_${point}.sdc]
    set_fix_multiple_port_nets -all -buffer_constants
    set_fix_hold [get_clocks clk]

    set range [expr {$high_frequency ? 0.15 * $CLK_PERIOD : 0.20}]
    set_critical_range $range [current_design]
    set in_ports [remove_from_collection [all_inputs] [get_ports {clk rst_n}]]
    set clocks [all_registers -clock_pins]
    set data [all_registers -data_pins]
    group_path -name REG2REG -from $clocks -to $data -weight 5 -critical_range $range
    group_path -name IN2REG -from $in_ports -to $data -weight 1 -critical_range $range
    group_path -name REG2OUT -from $clocks -to [all_outputs] -weight 1 -critical_range $range
}

proc map_design {preserve_hierarchy} {
    set options {}
    if {$preserve_hierarchy} {
        lappend options -no_autoungroup -no_boundary_optimization
    }
    if {$::high_frequency} {
        set_cost_priority {max_delay max_transition max_fanout max_capacitance}
    } else {
        set_cost_priority {max_transition max_fanout max_capacitance max_delay}
    }
    if {![compile_ultra -gate_clock {*}$options]} {
        error "Initial mapping failed"
    }
    if {$::high_frequency} {
        if {![compile_ultra -incremental {*}$options]} {
            error "Timing refinement failed"
        }
        set_cost_priority {max_transition max_fanout max_capacitance max_delay}
    } else {
        optimize_netlist -area
    }
    if {![compile_ultra -incremental -only_design_rule {*}$options]} {
        error "Design rule refinement failed"
    }
}

proc block_instances {reference} {
    return [get_cells -quiet -hierarchical -filter "ref_name == $reference"]
}

proc write_deliverables {tag} {
    set_app_var verilogout_no_tri true
    change_names -rules verilog -hierarchy
    write -format ddc -hierarchy -output ../output/${tag}.mapped.ddc
    write -format verilog -hierarchy -output ../output/${tag}.mapped.v
    write_sdf ../output/${tag}.sdf
    write_sdc ../output/${tag}.sdc

    report_area > ../rpts/area.rpt
    report_area -hierarchy -nosplit > ../rpts/area_hierarchy.rpt
    report_qor > ../rpts/qor.rpt
    report_power > ../rpts/power.rpt
    report_clock_gating > ../rpts/clock_gating.rpt
    report_constraint -all_violators -nosplit > ../rpts/constraints.rpt
    report_timing -delay max -max_paths 10 -nworst 1 -nosplit > ../rpts/delay_max.rpt
    report_timing -delay min -max_paths 10 -nworst 1 -nosplit > ../rpts/delay_min.rpt
    foreach group {REG2REG IN2REG REG2OUT} {
        if {[sizeof_collection [get_path_groups -quiet $group]]} {
            report_timing -group $group -delay max -max_paths 1 -nosplit > ../rpts/${group}.rpt
        } else {
            set report [open ../rpts/${group}.rpt w]
            puts $report "No paths."
            close $report
        }
    }
    check_design > ../rpts/check_design.rpt
    check_timing > ../rpts/check_timing.rpt

    # Count all mapped ICG cells, including those imported from block DDCs.
    set counts [open ../rpts/cell_counts.txt w]
    puts $counts "ff=[sizeof_collection [all_registers -edge_triggered]]"
    puts $counts "icg=[sizeof_collection [block_instances $::icg_ref]]"
    close $counts
    set_svf -off
    puts "INFO: DC mac_array complete $::point $tag"
}
