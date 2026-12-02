# Each invocation maps one standalone building block at the requested frequency.
source [file join $::env(MAC_ARRAY_DC_ROOT) dc dc_common.tcl]

set top $::env(MAC_ARRAY_DC_TARGET)
switch -- $top {
    mac_input_convert { set filelist new_arch_convert.f }
    mac_core { set filelist new_arch_mac.f }
    default { error "Unknown block $top" }
}

set_svf ../output/${top}.svf
analyze_sources $filelist
elaborate $top -lib work
current_design $top
if {![link]} { error "Unable to link $top" }
set uniquify_naming_style ${top}_%s_%d
uniquify
constrain_design
map_design 0
write_deliverables $top
exit
