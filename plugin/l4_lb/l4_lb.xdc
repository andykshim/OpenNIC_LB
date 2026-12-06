# l4_lb.xdc — clock-crossing constraints for the LB plugin (implementation only)
#
# The shell constrains axis_aclk <-> cmac_clk but not axil_aclk <-> cmac_clk.
# Our crossings between them:
#   lb_axil   enable / cnt_clr / snap_req / snap_ack: 2-flop synchronizers
#   lb_axil   snap -> s_axil_rdata: multi-bit, held stable by the req/ack handshake
#   lookup    maglev_last register (written on axil_aclk, read on cmac_clk);
#             BRAM tables use separate clock ports (no fabric crossing)
# None of these need a same-cycle relationship, so bound them with a
# datapath-only max delay of one cmac_clk period (same style as the shell's
# timing.xdc).

set lb_axil_clk [get_clocks -quiet -of_objects [get_pins -hier -filter {NAME =~ *l4_lb_322mhz_inst/lb_axil_inst/s_axil_rvalid_reg/C}]]
set lb_cmac_clk [get_clocks -quiet -of_objects [get_pins -hier -filter {NAME =~ *l4_lb_322mhz_inst/lb_axil_inst/snap_ack_c_reg/C}]]

if {[llength $lb_axil_clk] == 1 && [llength $lb_cmac_clk] == 1} {
    set_max_delay -datapath_only -from $lb_axil_clk -to $lb_cmac_clk 3.103
    set_max_delay -datapath_only -from $lb_cmac_clk -to $lb_axil_clk 3.103
} else {
    puts "CRITICAL WARNING: l4_lb.xdc could not find the axil/cmac clocks (got '$lb_axil_clk' / '$lb_cmac_clk')"
}
