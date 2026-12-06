# postroute_opt.tcl — reports on the routed full build, then a post-route
# phys_opt + re-route pass aimed at the QDMA h2c_data_aligner axis_aclk paths
# (route-dominated, ~84% route delay; shell IP, not our logic).
#
# Batch:  vivado -mode batch -source X:/scripts/postroute_opt.tcl
# Output: X:/postroute_opt/ (original build dir untouched except lb_reports/)

set_param general.maxThreads 8
set lb_build X:/open-nic-shell/build/au55c_lb
set out2 X:/postroute_opt
file mkdir $out2

# 1-4 + utilization; opens the routed checkpoint
source X:/scripts/lb_reports.tcl

# Where is our logic vs the failing QDMA logic?
set lb_cells  [get_cells -hier -filter {NAME =~ *l4_lb_322mhz_inst/* && IS_PRIMITIVE}]
set aln_cells [get_cells -hier -filter {NAME =~ *h2c_data_aligner/* && IS_PRIMITIVE}]
foreach {n c} [list l4_lb $lb_cells aligner $aln_cells] {
    if {[catch {puts "SLRs $n: [get_slrs -of_objects $c]"} e]} { puts "SLR query failed: $e" }
    if {[catch {puts "clock regions $n: [lsort -unique [get_clock_regions -of_objects [get_sites -of_objects $c]]]"} e]} { puts "CR query failed: $e" }
}
catch {report_design_analysis -congestion -file $out2/congestion_before.rpt}

proc clk_wns {tag} {
    foreach clk {axis_aclk_0 txoutclk_out[0] clk_out1_qdma_subsystem_clk_div} {
        set c [get_clocks -quiet -filter "NAME == $clk"]
        if {![llength $c]} continue
        set p [get_timing_paths -quiet -setup -to $c -max_paths 1]
        if {[llength $p]} { puts [format "%-8s %-32s WNS %7.3f" $tag $clk [get_property SLACK $p]] }
    }
    set p [get_timing_paths -setup -max_paths 1]
    puts [format "%-8s %-32s WNS %7.3f" $tag "(design)" [get_property SLACK $p]]
}
clk_wns before

phys_opt_design -directive AggressiveExplore
route_design    -directive AggressiveExplore
clk_wns pass1
set p [get_timing_paths -setup -max_paths 1]
if {[get_property SLACK $p] < 0} {
    phys_opt_design -directive AggressiveFanoutOpt
    route_design    -directive AggressiveExplore
    clk_wns pass2
}

report_timing_summary -max_paths 20 -file $out2/timing_summary.rpt
report_route_status -file $out2/route_status.rpt
write_checkpoint -force $out2/open_nic_shell_routed_opt.dcp
puts "postroute_opt done -> $out2"
