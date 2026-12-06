# bram_map.tcl — list BRAM primitives in lookup (which table, width, cascade)
# Batch: vivado -mode batch -source scripts/bram_map.tcl   (read-only)
set dcp C:/Users/andyk/Desktop/MY_DOCUMENTS/ECE509/vivado_build/ooc_build/l4_lb_ooc_routed.dcp
open_checkpoint $dcp
set fh [open C:/Users/andyk/Desktop/MY_DOCUMENTS/ECE509/vivado_build/ooc_build/bram_map.rpt w]
foreach c [lsort [get_cells -hier -filter {PRIMITIVE_GROUP == BLOCKRAM}]] {
    set l [list [get_property NAME $c] [get_property REF_NAME $c]]
    foreach p {RAM_MODE READ_WIDTH_A READ_WIDTH_B WRITE_WIDTH_A WRITE_WIDTH_B CASCADE_ORDER_A CASCADE_ORDER_B DOA_REG DOB_REG} {
        if {![catch {get_property $p $c} v]} { lappend l "$p=$v" }
    }
    lappend l "LOC=[get_property LOC $c]"
    puts $fh [join $l "  "]
}
close $fh
puts "bram_map done"
