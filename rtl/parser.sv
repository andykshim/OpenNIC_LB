// parser.sv — Stage 1: 5-tuple extraction from first 512-bit beat
//
// Sits on the 322 MHz AXI-Stream datapath. On the first beat of each packet,
// extracts the 5-tuple and fields needed by the rewrite stage. Subsequent
// beats pass through unmodified. Outputs are registered (1-cycle latency).
//
// Supports untagged IPv4 and 802.1Q VLAN-tagged IPv4. Packets that are not
// IPv4, have IP options (IHL != 5), are IP fragments, or are not TCP/UDP are
// flagged as non-LB and passed through without modification downstream.
//
// tuser_err is NOT used for classification: the MAC flags errors on the last
// beat, after the first-beat decision is made. It is passed through aligned
// with its beat; downstream stages must carry it to the end of the pipeline
// so the errored frame is dropped there.

module parser (
    input  logic        clk,
    input  logic        rst,

    // --- AXI-Stream slave (input from CMAC / packet adapter) ---
    input  logic [511:0] s_axis_tdata,
    input  logic [63:0]  s_axis_tkeep,
    input  logic         s_axis_tvalid,
    input  logic         s_axis_tlast,
    input  logic         s_axis_tuser_err,
    output logic         s_axis_tready,

    // --- AXI-Stream master (output to next pipeline stage) ---
    output logic [511:0] m_axis_tdata,
    output logic [63:0]  m_axis_tkeep,
    output logic         m_axis_tvalid,
    output logic         m_axis_tlast,
    output logic         m_axis_tuser_err,
    input  logic         m_axis_tready,

    // --- Parsed fields (valid on first beat, held until next packet) ---
    // All fields reset to 0. m_axis_tdata/tkeep are intentionally not reset
    // (only meaningful while m_axis_tvalid is high).
    // All multi-byte fields are in network byte order (MSB = first byte on
    // the wire), e.g. 192.168.0.1 -> 32'hC0A80001. A stage that writes a
    // field back into tdata must swap it back to little-endian lane order.
    // parsed_valid is aligned to the m_axis beat, like tlast: high while the
    // first beat of a packet is on m_axis, and held for as long as that beat
    // is stalled (m_axis_tvalid & ~m_axis_tready). It is NOT a one-cycle
    // pulse. For a once-per-packet event, qualify it with the handshake:
    //   parsed_valid & m_axis_tvalid & m_axis_tready
    output logic         parsed_valid,   // m_axis beat is a first beat
    output logic         is_lb_packet,   // all checks passed — downstream should modify
    output logic         is_vlan,        // VLAN tag present (rewrite needs offset)

    // 5-tuple for hash stage
    output logic [31:0]  src_ip,
    output logic [31:0]  dst_ip,
    output logic [15:0]  src_port,
    output logic [15:0]  dst_port,
    output logic [7:0]   protocol,

    // Old values for rewrite stage (incremental checksum)
    output logic [31:0]  old_dst_ip,
    output logic [15:0]  old_ip_checksum,
    output logic [15:0]  old_l4_checksum
);

    // ---------------------------------------------------------------
    // Beat tracking — identify the first beat of each packet
    // ---------------------------------------------------------------
    logic first_beat;
    logic is_first_beat_reg;

    // A transfer occurs when both valid and ready are asserted
    logic transfer;
    assign transfer = s_axis_tvalid & s_axis_tready;

    // Track whether the next valid beat is the first beat of a new packet.
    // After reset or after tlast, the next beat is a first beat.
    always_ff @(posedge clk) begin
        if (rst)
            is_first_beat_reg <= 1'b1;
        else if (transfer)
            is_first_beat_reg <= s_axis_tlast;
    end

    assign first_beat = is_first_beat_reg & s_axis_tvalid;

    // ---------------------------------------------------------------
    // Combinational field extraction with VLAN mux
    // ---------------------------------------------------------------

    // Byte helpers — tdata is little-endian (byte 0 = tdata[7:0]), so
    // half_at and word_at reassemble bytes in network order (byte n is the
    // MSB). Local functions instead of `define macros so the names stay
    // scoped to this module. tdata is passed in explicitly (not read from
    // module scope) so continuous assigns re-evaluate when it changes.
    function automatic logic [7:0] byte_at(input logic [511:0] d, input int n);
        return d[8*n +: 8];
    endfunction

    function automatic logic [15:0] half_at(input logic [511:0] d, input int n);
        return {byte_at(d, n), byte_at(d, n+1)};
    endfunction

    function automatic logic [31:0] word_at(input logic [511:0] d, input int n);
        return {half_at(d, n), half_at(d, n+2)};
    endfunction

    // EtherType at bytes 12-13
    logic [15:0] ethertype_raw;
    assign ethertype_raw = half_at(s_axis_tdata, 12);

    // Detect VLAN tag (0x8100 at bytes 12-13)
    logic vlan_detected;
    assign vlan_detected = (ethertype_raw == 16'h8100);

    // Shift Ethertype if VLAN tag detected
    logic [15:0] ethertype;
    assign ethertype = vlan_detected ? half_at(s_axis_tdata, 16) : ethertype_raw;

    // IPv4 header offset: 14 (no VLAN) or 18 (with VLAN)
    // All field extractions use a mux based on vlan_detected

    // Version — high nibble of first IPv4 byte
    logic [3:0] ip_version;
    assign ip_version = vlan_detected ? s_axis_tdata[8*18+7 : 8*18+4]
                                      : s_axis_tdata[8*14+7 : 8*14+4];

    // IHL — low nibble of first IPv4 byte
    logic [3:0] ihl;
    assign ihl = vlan_detected ? s_axis_tdata[8*18+3 : 8*18]
                               : s_axis_tdata[8*14+3 : 8*14];

    // Flags + fragment offset — bytes 6-7 of IPv4 header (offset 20-21 or 24-25)
    // First byte: [7] reserved, [6] DF, [5] MF, [4:0] offset[12:8]
    // Fragment if MF set (first/middle) or offset != 0 (middle/last).
    // Mask 0x3F drops reserved and DF — DF says nothing about this packet.
    logic is_frag;
    assign is_frag = vlan_detected
        ? ((byte_at(s_axis_tdata, 24) & 8'h3F) != 0) || (byte_at(s_axis_tdata, 25) != 0)
        : ((byte_at(s_axis_tdata, 20) & 8'h3F) != 0) || (byte_at(s_axis_tdata, 21) != 0);

    // Protocol — byte 9 of IPv4 header (offset 23 or 27)
    logic [7:0] protocol_w;
    assign protocol_w = vlan_detected ? byte_at(s_axis_tdata, 27)
                                      : byte_at(s_axis_tdata, 23);

    // IP header checksum — bytes 10-11 of IPv4 header (offset 24-25 or 28-29)
    logic [15:0] ip_checksum_w;
    assign ip_checksum_w = vlan_detected ? half_at(s_axis_tdata, 28)
                                         : half_at(s_axis_tdata, 24);

    // Source IP — bytes 12-15 of IPv4 header (offset 26-29 or 30-33)
    logic [31:0] src_ip_w;
    assign src_ip_w = vlan_detected ? word_at(s_axis_tdata, 30)
                                    : word_at(s_axis_tdata, 26);

    // Destination IP — bytes 16-19 of IPv4 header (offset 30-33 or 34-37)
    logic [31:0] dst_ip_w;
    assign dst_ip_w = vlan_detected ? word_at(s_axis_tdata, 34)
                                    : word_at(s_axis_tdata, 30);

    // Source port — bytes 0-1 of L4 header (offset 34-35 or 38-39)
    logic [15:0] src_port_w;
    assign src_port_w = vlan_detected ? half_at(s_axis_tdata, 38)
                                      : half_at(s_axis_tdata, 34);

    // Destination port — bytes 2-3 of L4 header (offset 36-37 or 40-41)
    logic [15:0] dst_port_w;
    assign dst_port_w = vlan_detected ? half_at(s_axis_tdata, 40)
                                      : half_at(s_axis_tdata, 36);

    // L4 checksum — TCP: bytes 16-17 of L4 header, UDP: bytes 6-7
    // TCP checksum at offset 50-51 (no VLAN) or 54-55 (VLAN)
    // UDP checksum at offset 40-41 (no VLAN) or 44-45 (VLAN)
    logic is_tcp;
    assign is_tcp = (protocol_w == 8'd6);

    logic is_udp;
    assign is_udp = (protocol_w == 8'd17);

    // UDP branch also covers non-TCP/UDP — value unused when not is_lb
    logic [15:0] l4_checksum_w;
    assign l4_checksum_w = is_tcp
        ? (vlan_detected ? half_at(s_axis_tdata, 54) : half_at(s_axis_tdata, 50))
        : (vlan_detected ? half_at(s_axis_tdata, 44) : half_at(s_axis_tdata, 40));

    // ---------------------------------------------------------------
    // Qualification — is this a packet we should load-balance?
    // ---------------------------------------------------------------
    // EtherType alone isn't enough — a malformed header (e.g. first byte
    // 0x65 or 0x05) would otherwise pass with ethertype 0x0800
    logic is_ipv4;
    assign is_ipv4 = (ethertype == 16'h0800)
                   & (ip_version == 4'd4);

    logic ihl_ok;
    assign ihl_ok = (ihl == 4'd5);

    logic is_tcp_udp;
    assign is_tcp_udp = is_tcp | is_udp;

    // Runt/truncated frames — fields past the end of the frame come from
    // invalid byte lanes. Highest byte the parse depends on: TCP cksum end
    // = 51/55, UDP = 41/45. Multi-beat frames always have a full first beat,
    // so only check on tlast. tkeep is contiguous, so one bit is enough.
    logic [5:0] needed_idx;
    assign needed_idx = is_tcp ? (vlan_detected ? 6'd55 : 6'd51)
                               : (vlan_detected ? 6'd45 : 6'd41);

    logic len_ok;
    assign len_ok = ~s_axis_tlast | s_axis_tkeep[needed_idx];

    logic is_lb_w;
    // Fragments rejected: non-first fragments have payload where the L4
    // header would be (bogus ports, and rewrite would corrupt payload).
    // No first_beat term: is_lb_packet only latches on a first beat.
    assign is_lb_w = is_ipv4 & ihl_ok & ~is_frag & is_tcp_udp & len_ok;

    // ---------------------------------------------------------------
    // Registered outputs (1-cycle pipeline stage)
    // ---------------------------------------------------------------

    // Pass-through AXI-Stream — just register it
    always_ff @(posedge clk) begin
        if (rst) begin
            m_axis_tvalid    <= 1'b0;
            m_axis_tlast     <= 1'b0;
            m_axis_tuser_err <= 1'b0;
        end else if (m_axis_tready | ~m_axis_tvalid) begin
            m_axis_tvalid    <= s_axis_tvalid;
            m_axis_tlast     <= s_axis_tlast;
            m_axis_tuser_err <= s_axis_tuser_err;
        end
    end

    always_ff @(posedge clk) begin
        if (m_axis_tready | ~m_axis_tvalid) begin
            m_axis_tdata <= s_axis_tdata;
            m_axis_tkeep <= s_axis_tkeep;
        end
    end

    // Backpressure: we accept when output is free
    assign s_axis_tready = m_axis_tready | ~m_axis_tvalid;

    // Parsed metadata — update only on first beat. All fields reset to 0 so
    // they are never X; downstream should still only sample them when
    // parsed_valid is high.
    always_ff @(posedge clk) begin
        if (rst) begin
            parsed_valid     <= 1'b0;
            is_lb_packet     <= 1'b0;
            is_vlan          <= 1'b0;
            src_ip           <= 32'd0;
            dst_ip           <= 32'd0;
            src_port         <= 16'd0;
            dst_port         <= 16'd0;
            protocol         <= 8'd0;
            old_dst_ip       <= 32'd0;
            old_ip_checksum  <= 16'd0;
            old_l4_checksum  <= 16'd0;
        end else if (m_axis_tready | ~m_axis_tvalid) begin
            // first_beat already includes s_axis_tvalid
            parsed_valid <= first_beat;

            if (first_beat) begin
                is_lb_packet     <= is_lb_w;
                is_vlan          <= vlan_detected;
                src_ip           <= src_ip_w;
                dst_ip           <= dst_ip_w;
                src_port         <= src_port_w;
                dst_port         <= dst_port_w;
                protocol         <= protocol_w;
                old_dst_ip       <= dst_ip_w;
                old_ip_checksum  <= ip_checksum_w;
                old_l4_checksum  <= l4_checksum_w;
            end
        end
    end

endmodule
