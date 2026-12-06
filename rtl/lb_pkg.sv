// lb_pkg.sv — Types shared between pipeline stages
//
// Compile this before any file that imports it.

package lb_pkg;

    localparam int TABLE_SIZE  = 65537;   // Maglev table entries (prime)
    localparam int TABLE_IDX_W = 17;      // 0..65536
    localparam int BE_IDX_W    = 8;       // up to 256 backends

    // Per-packet metadata carried alongside the AXI-Stream beat. Kept as one
    // bundle so an axis_skid can buffer it with the beat through a single
    // META_W-wide port (diary 2026-11-01, item 6).
    //
    // Same conventions as the parser's outputs: fields are in network byte
    // order, are valid on the first beat, and hold until the next packet.
    // parsed_valid is high while the first beat is on the bus, and stays high
    // for as long as that beat is stalled. It is not a one-cycle pulse.
    typedef struct packed {
        logic        parsed_valid;     // current beat is a first beat
        logic        is_lb_packet;     // rewrite this packet
        logic        is_vlan;          // +4 byte header offset
        logic [7:0]  protocol;         // TCP or UDP: picks the L4 checksum offset
        logic [31:0] old_dst_ip;       // incremental checksum inputs
        logic [15:0] old_ip_checksum;
        logic [15:0] old_l4_checksum;
        logic [16:0] table_idx;        // Maglev table index, 0..65536

        // Filled in by lookup; zero before it
        logic [7:0]  backend_idx;      // Maglev table entry
        logic        be_valid;         // backend is active: rewrite only if set
        logic [47:0] new_dst_mac;      // network byte order: [47:40] = first byte
        logic [31:0] new_dst_ip;
    } lb_meta_t;

    localparam int META_W = $bits(lb_meta_t);

endpackage
