# reimpl.tcl — re-place and re-route the full build from its post-opt checkpoint
# with Explore directives, to recover the QDMA h2c_data_aligner axis_aclk paths
# (SLR0, route-dominated; stock build had only +0.078 margin there).
# Our logic (SLR1) already closes: cmac_clk +0.048 in build #2.
#
# Batch:  vivado -mode batch -source X:/scripts/reimpl.tcl
# Output: X:/reimpl/  (original build dir untouched)

set_param general.maxThreads 8
set in  X:/open-nic-shell/build/au55c_lb/open_nic_shell/open_nic_shell.runs/impl_1/open_nic_shell_opt.dcp
set out X:/reimpl
file mkdir $out

proc clk_wns {tag} {
    foreach clk {axis_aclk_0 txoutclk_out[0] clk_out1_qdma_subsystem_clk_div} {
        set c [get_clocks -quiet -filter "NAME == $clk"]
        if {![llength $c]} continue
        set p [get_timing_paths -quiet -setup -to $c -max_paths 1]
        if {[llength $p]} { puts [format "%-8s %-32s WNS %7.3f" $tag $clk [get_property SLACK $p]] }
    }
    set p [get_timing_paths -setup -max_paths 1]
    puts [format "%-8s %-32s WNS %7.3f" $tag "(design)" [get_property SLACK $p]]
    set h [get_timing_paths -hold -max_paths 1]
    puts [format "%-8s %-32s WHS %7.3f" $tag "(design)" [get_property SLACK $h]]
}

open_checkpoint $in
place_design    -directive Explore
clk_wns placed
phys_opt_design -directive AggressiveExplore
clk_wns physopt
write_checkpoint -force $out/placed.dcp
route_design    -directive Explore
clk_wns routed
set p [get_timing_paths -setup -max_paths 1]
if {[get_property SLACK $p] < 0 && [get_property SLACK $p] > -0.5} {
    phys_opt_design -directive AggressiveExplore
    clk_wns postphys
}
write_checkpoint -force $out/open_nic_shell_routed.dcp
report_timing_summary -max_paths 20 -file $out/timing_summary.rpt
report_route_status   -file $out/route_status.rpt
report_utilization    -file $out/utilization.rpt
puts "reimpl done -> $out"
