// hash.sv — Stage 2: 5-tuple -> Maglev table index
//
// Hashes the 5-tuple from the parser with CRC-32 and reduces the result mod
// 65537 to get a table index. Everything else passes through. Outputs are
// registered (1-cycle latency).
//
// Every packet gets an index, including non-LB packets, whose 5-tuple is
// whatever sat at the parser's fixed offsets. Rewrite ignores the index when
// is_lb_packet is low.
//
// The 5-tuple does not go past this stage, except protocol: rewrite needs it
// to find the L4 checksum field (TCP vs UDP offset).
//
// The metadata has no first-beat gating here. The parser holds its fields for
// the whole packet, so registering them on every beat keeps them in step with
// tdata, and parsed_valid stays aligned to the first beat.

module hash
    import lb_pkg::*;
(
    input  logic         clk,
    input  logic         rst,

    // --- AXI-Stream slave (input from parser) ---
    input  logic [511:0] s_axis_tdata,
    input  logic [63:0]  s_axis_tkeep,
    input  logic         s_axis_tvalid,
    input  logic         s_axis_tlast,
    input  logic         s_axis_tuser_err,
    output logic         s_axis_tready,

    // --- Parsed fields from parser (see parser.sv for timing) ---
    input  logic         parsed_valid,
    input  logic         is_lb_packet,
    input  logic         is_vlan,

    input  logic [31:0]  src_ip,
    input  logic [31:0]  dst_ip,
    input  logic [15:0]  src_port,
    input  logic [15:0]  dst_port,
    input  logic [7:0]   protocol,

    input  logic [31:0]  old_dst_ip,
    input  logic [15:0]  old_ip_checksum,
    input  logic [15:0]  old_l4_checksum,

    // --- AXI-Stream master (output to next pipeline stage) ---
    output logic [511:0] m_axis_tdata,
    output logic [63:0]  m_axis_tkeep,
    output logic         m_axis_tvalid,
    output logic         m_axis_tlast,
    output logic         m_axis_tuser_err,
    input  logic         m_axis_tready,

    // --- Metadata bundle, registered with the m_axis beat ---
    output lb_meta_t     m_meta
);

    // ---------------------------------------------------------------
    // CRC-32 (IEEE 802.3, reflected) over the 13-byte 5-tuple
    // ---------------------------------------------------------------
    // Bit-for-bit the same as Python's zlib.crc32:
    //   zlib.crc32(struct.pack("!IIHHB", src_ip, dst_ip, src_port,
    //                          dst_port, protocol))
    // The input length is fixed, so the loops unroll to a pure XOR tree. The
    // all-ones init and final invert fold into it as constants, costing no
    // extra logic.
    localparam logic [31:0] CRC_POLY = 32'hEDB88320;   // 0x04C11DB7 reflected
    localparam int          TUPLE_BYTES = 13;

    function automatic logic [31:0] crc32(input logic [8*TUPLE_BYTES-1:0] tuple);
        logic [31:0] crc;
        crc = 32'hFFFFFFFF;
        // Most significant byte first: tuple[103:96] is the first byte
        for (int i = TUPLE_BYTES - 1; i >= 0; i--) begin
            crc = crc ^ {24'd0, tuple[8*i +: 8]};
            for (int b = 0; b < 8; b++)
                crc = (crc >> 1) ^ (crc[0] ? CRC_POLY : 32'd0);
        end
        return ~crc;
    endfunction

    logic [31:0] crc;
    assign crc = crc32({src_ip, dst_ip, src_port, dst_port, protocol});

    // ---------------------------------------------------------------
    // Reduce mod 65537
    // ---------------------------------------------------------------
    // 2^16 = -1 (mod 65537), so for crc = hi * 2^16 + lo:
    //   crc = lo - hi (mod 65537)
    // lo - hi is in [-65535, 65535], so one conditional add of 65537 puts it
    // in range. This is the exact remainder, not an approximation. 17 bits
    // are needed: lo = 0, hi = 1 gives 65536.
    logic [15:0] crc_lo;
    logic [15:0] crc_hi;
    assign crc_lo = crc[15:0];
    assign crc_hi = crc[31:16];

    // Bit 16 is the sign, set when lo < hi
    logic [16:0] diff;
    assign diff = {1'b0, crc_lo} - {1'b0, crc_hi};

    logic [16:0] table_idx_w;
    assign table_idx_w = diff[16] ? diff + 17'd65537 : diff;

    // ---------------------------------------------------------------
    // Registered outputs (1-cycle pipeline stage)
    // ---------------------------------------------------------------
    logic advance;
    assign advance = m_axis_tready | ~m_axis_tvalid;

    // Backpressure: we accept when output is free
    assign s_axis_tready = advance;

    // Pass-through AXI-Stream — just register it
    always_ff @(posedge clk) begin
        if (rst) begin
            m_axis_tvalid    <= 1'b0;
            m_axis_tlast     <= 1'b0;
            m_axis_tuser_err <= 1'b0;
        end else if (advance) begin
            m_axis_tvalid    <= s_axis_tvalid;
            m_axis_tlast     <= s_axis_tlast;
            m_axis_tuser_err <= s_axis_tuser_err;
        end
    end

    // tdata/tkeep intentionally not reset, same as parser
    always_ff @(posedge clk) begin
        if (advance) begin
            m_axis_tdata <= s_axis_tdata;
            m_axis_tkeep <= s_axis_tkeep;
        end
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            m_meta <= '0;
        end else if (advance) begin
            m_meta.parsed_valid    <= parsed_valid;
            m_meta.is_lb_packet    <= is_lb_packet;
            m_meta.is_vlan         <= is_vlan;
            m_meta.protocol        <= protocol;
            m_meta.old_dst_ip      <= old_dst_ip;
            m_meta.old_ip_checksum <= old_ip_checksum;
            m_meta.old_l4_checksum <= old_l4_checksum;
            m_meta.table_idx       <= table_idx_w;
            // Lookup results: not known yet
            m_meta.backend_idx     <= '0;
            m_meta.be_valid        <= 1'b0;
            m_meta.new_dst_mac     <= '0;
            m_meta.new_dst_ip      <= '0;
        end
    end

endmodule
