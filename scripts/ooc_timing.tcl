# ooc_timing.tcl — standalone (out-of-context) timing build of the l4_lb plugin (check 5)
#
# Builds plugin/l4_lb/l4_lb_322mhz.sv + rtl/ on the U55C part with only two
# clocks (cmac_clk 322.27 MHz, axil_aclk 125 MHz). No shell, no shell
# constraints, no CMAC license involved. Port I/O is unconstrained, so only
# internal paths are timed (both stream ports have a register slice).
#
# Run in a Vivado Tcl shell (non-project, ~10-30 min):
#   cd X:/ ; source X:/scripts/ooc_timing.tcl
# Results: X:/ooc_build/

set root  [file normalize [file dirname [info script]]/..]
set shell $root/open-nic-shell/src
set out   $root/ooc_build
file mkdir $out
set part xcu55c-fsvh2892-2L-e

read_verilog -sv [list \
    $root/rtl/lb_pkg.sv $root/rtl/parser.sv $root/rtl/hash.sv $root/rtl/lookup.sv \
    $root/rtl/rewrite.sv $root/rtl/lb_pipeline.sv $root/rtl/lb_axil.sv \
    $shell/utility/generic_reset.sv $shell/utility/axi_stream_register_slice.sv \
    $root/plugin/l4_lb/l4_lb_322mhz.sv ]

synth_design -top l4_lb_322mhz -part $part -mode out_of_context -include_dirs $shell

create_clock -name cmac_clk  -period 3.103 [get_ports {cmac_clk[0]}]
create_clock -name axil_aclk -period 8.000 [get_ports axil_aclk]
set_max_delay -datapath_only -from [get_clocks axil_aclk] -to [get_clocks cmac_clk] 3.103
set_max_delay -datapath_only -from [get_clocks cmac_clk] -to [get_clocks axil_aclk] 3.103

report_utilization -hierarchical -hierarchical_depth 3 -file $out/util_synth_hier.rpt
opt_design
place_design
phys_opt_design
route_design

report_timing_summary -max_paths 20 -file $out/timing_summary.rpt
report_utilization -hierarchical -hierarchical_depth 3 -file $out/util_routed_hier.rpt
report_cdc -details -file $out/cdc.rpt
write_checkpoint -force $out/l4_lb_ooc_routed.dcp

foreach clk {cmac_clk axil_aclk} {
    set s [get_timing_paths -setup -to [get_clocks $clk] -max_paths 1]
    set h [get_timing_paths -hold  -to [get_clocks $clk] -max_paths 1]
    puts [format "OOC %-9s setup WNS %7.3f  hold WHS %7.3f" $clk [get_property SLACK $s] [get_property SLACK $h]]
}
puts "reports in $out"
