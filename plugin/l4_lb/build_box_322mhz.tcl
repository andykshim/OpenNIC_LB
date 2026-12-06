# Sourced by open-nic-shell/script/build.tcl with the working directory set to
# this plugin directory (build.tcl: `cd $user_plugin; source build_box_322mhz.tcl`).
# Our RTL lives in ../../rtl relative to this directory (same layout in WSL and
# on the Windows build drive). No -quiet: a missing file must fail the build.
set lb_rtl_dir [file normalize ../../rtl]
read_verilog -sv [list \
    ${lb_rtl_dir}/lb_pkg.sv \
    ${lb_rtl_dir}/parser.sv \
    ${lb_rtl_dir}/hash.sv \
    ${lb_rtl_dir}/lookup.sv \
    ${lb_rtl_dir}/rewrite.sv \
    ${lb_rtl_dir}/lb_pipeline.sv \
    ${lb_rtl_dir}/lb_axil.sv \
]
read_verilog -sv l4_lb_322mhz.sv

# CDC constraints for lb_axil / lookup (implementation only)
read_xdc -unmanaged [file normalize l4_lb.xdc]
set_property USED_IN_SYNTHESIS false [get_files l4_lb.xdc]
