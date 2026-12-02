# The hierarchical flow uses fully mapped and protected blocks at the same point.
source [file join $::env(MAC_ARRAY_DC_ROOT) dc dc_common.tcl]

set rows $::env(MAC_ARRAY_DC_ROWS)
set cols $::env(MAC_ARRAY_DC_COLS)
set flow $::env(MAC_ARRAY_DC_FLOW)
set tag $::env(MAC_ARRAY_DC_TARGET)
set_svf ../output/${tag}.svf
set references {mac_core mac_input_convert}

switch -- $flow {
    hier {
        foreach block $references {
            set ddc [file join $::env(MAC_ARRAY_DC_BLOCKS) $block output ${block}.mapped.ddc]
            read_ddc $ddc
            current_design $block
            # The assembled array's clock and I/O constraints apply at its own boundary.
            reset_design
        }
        analyze_sources mac_array_top.f
    }
    flat {
        if {$rows != 4 || $cols != 4} { error "The flat flow is scoped to the 4x4 array" }
        analyze_sources mac_array.f
    }
    default { error "Unknown array flow $flow" }
}

elaborate mac_array -lib work -parameters "ROWS=$rows,COLS=$cols,INPUT_PIPE=1,BROADCAST_PIPE=1,READ_PIPE=1"
set top [get_object_name [current_design]]
if {![string match mac_array* $top] || ![link]} { error "Unable to link the array ($top)" }

if {$flow eq "hier"} {
    set protected_counts [list [expr {$rows * $cols}] [expr {16 * ($rows + $cols)}]]
    foreach block $references count $protected_counts {
        set instances [block_instances $block]
        if {[sizeof_collection $instances] != $count} {
            error "Expected $count linked $block instances"
        }
        set_dont_touch [get_designs $block]
        set_dont_touch $instances
    }
} else {
    uniquify
    ungroup -all -flatten
}

constrain_design
map_design [expr {$flow eq "hier"}]
if {$flow eq "hier"} {
    foreach block $references count $protected_counts {
        if {[sizeof_collection [block_instances $block]] != $count} {
            error "Compilation did not preserve $count $block instances"
        }
    }
}
write_deliverables $tag
exit
