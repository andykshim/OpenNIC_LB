# lb_reports.tcl — timing/utilization evidence for the l4_lb plugin (checks 1-4)
#
# Run in a Vivado Tcl shell after the plugin build has routed:
#   source X:/scripts/lb_reports.tcl
# Optional: set lb_build <dir>, or lb_dcp / lb_out, before sourcing (default X:/open-nic-shell/build/au55c_lb)
# Writes <build>/lb_reports/*.rpt and prints a short summary.

if {![info exists lb_build]} { set lb_build X:/open-nic-shell/build/au55c_lb }
if {![info exists lb_dcp]} { set lb_dcp $lb_build/open_nic_shell/open_nic_shell.runs/impl_1/open_nic_shell_routed.dcp }
if {![info exists lb_out]} { set lb_out $lb_build/lb_reports }
set dcp $lb_dcp
set out $lb_out
file mkdir $out
open_checkpoint $dcp

set lb      [get_cells -hier -filter {NAME =~ *l4_lb_322mhz_inst}]
set lb_seq  [get_cells -hier -filter {NAME =~ *l4_lb_322mhz_inst/* && IS_SEQUENTIAL}]
set lb_bram [get_cells -hier -filter {NAME =~ *l4_lb_322mhz_inst/* && PRIMITIVE_TYPE =~ BLOCKRAM.*}]
set lb_end  [concat $lb_seq $lb_bram]

# 1. Worst slack into / out of our logic, per clock
report_timing -setup -to   $lb_end -max_paths 20 -nworst 1 -sort_by group -file $out/timing_setup_into_lb.rpt
report_timing -hold  -to   $lb_end -max_paths 20 -nworst 1 -sort_by group -file $out/timing_hold_into_lb.rpt
report_timing -setup -from $lb_end -max_paths 20 -nworst 1 -sort_by group -file $out/timing_setup_from_lb.rpt
report_timing -hold  -from $lb_end -max_paths 20 -nworst 1 -sort_by group -file $out/timing_hold_from_lb.rpt

# 2. Clock definitions
report_clocks -file $out/clocks.rpt

# 3. Must be empty: any path between our cells and axis_aclk
set axis [get_clocks -quiet axis_aclk*]
report_timing -from $lb_end -to $axis -file $out/lb_to_axis_aclk.rpt
report_timing -from $axis -to $lb_end -file $out/axis_aclk_to_lb.rpt

# 4. Constraints applied / unconstrained / CDC structure
report_exceptions -file $out/exceptions.rpt
check_timing -verbose -file $out/check_timing.rpt
report_cdc -details -file $out/cdc.rpt

# Utilization of our hierarchy (did synthesis keep every stage?)
report_utilization -hierarchical -hierarchical_depth 4 -cells $lb -file $out/util_lb_hier.rpt
report_timing_summary -max_paths 10 -file $out/timing_summary.rpt

puts "\n===== l4_lb summary ====="
foreach k {setup hold} {
    foreach dir {-to -from} {
        set p [get_timing_paths -$k $dir $lb_end -max_paths 1 -nworst 1]
        if {[llength $p]} {
            puts [format "%-5s %-5s l4_lb: slack %7.3f ns  (%s -> %s)" $k $dir \
                [get_property SLACK $p] [get_property STARTPOINT_CLOCK $p] [get_property ENDPOINT_CLOCK $p]]
        }
    }
}
puts "paths lb<->axis_aclk: [llength [get_timing_paths -quiet -from $lb_end -to $axis]] / [llength [get_timing_paths -quiet -from $axis -to $lb_end]] (want 0 / 0)"
puts "reports in $out"
