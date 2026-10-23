// parser.sv — Stage 1: 5-tuple extraction from first 512-bit beat
//
// Sits on the 322 MHz AXI-Stream datapath. On the first beat of each packet,
// extracts the 5-tuple and fields needed by the rewrite stage. Subsequent
// beats pass through unmodified. Outputs are registered (1-cycle latency).
//
// Supports untagged IPv4 and 802.1Q VLAN-tagged IPv4. Packets that are not
// IPv4, have IP options (IHL != 5), or are not TCP/UDP are flagged as
// non-LB and passed through without modification downstream.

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
    output logic         parsed_valid,   // first beat parsed this cycle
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

    // Byte helper — extract byte N from tdata (byte 0 = tdata[7:0])
    `define BYTE(n) s_axis_tdata[(8*(n))+7 : 8*(n)]
    `define HALF(n) s_axis_tdata[(8*(n))+15 : 8*(n)]

    // EtherType at bytes 12-13
    logic [15:0] ethertype_raw;
    assign ethertype_raw = `HALF(12);

    // Detect VLAN tag (0x8100 at bytes 12-13)
    logic vlan_detected;
    assign vlan_detected = (ethertype_raw == 16'h0081); // little-endian: 0x8100 stored as 0x0081

    // Shift Ethertype if VLAN tag detected
    logic [15:0] ethertype;
    assign ethertype = vlan_detected ? `HALF(16) : ethertype_raw;

    // IPv4 header offset: 14 (no VLAN) or 18 (with VLAN)
    // All field extractions use a mux based on vlan_detected

    // IHL — low nibble of first IPv4 byte
    logic [3:0] ihl;
    assign ihl = vlan_detected ? s_axis_tdata[8*18+3 : 8*18]
                               : s_axis_tdata[8*14+3 : 8*14];

    // Protocol — byte 9 of IPv4 header (offset 23 or 27)
    logic [7:0] protocol_w;
    assign protocol_w = vlan_detected ? `BYTE(27) : `BYTE(23);

    // IP header checksum — bytes 10-11 of IPv4 header (offset 24-25 or 28-29)
    logic [15:0] ip_checksum_w;
    assign ip_checksum_w = vlan_detected ? `HALF(28) : `HALF(24);

    // Source IP — bytes 12-15 of IPv4 header (offset 26-29 or 30-33)
    logic [31:0] src_ip_w;
    assign src_ip_w = vlan_detected ? s_axis_tdata[8*34-1 : 8*30]
                                    : s_axis_tdata[8*30-1 : 8*26];

    // Destination IP — bytes 16-19 of IPv4 header (offset 30-33 or 34-37)
    logic [31:0] dst_ip_w;
    assign dst_ip_w = vlan_detected ? s_axis_tdata[8*38-1 : 8*34]
                                    : s_axis_tdata[8*34-1 : 8*30];

    // Source port — bytes 0-1 of L4 header (offset 34-35 or 38-39)
    logic [15:0] src_port_w;
    assign src_port_w = vlan_detected ? `HALF(38) : `HALF(34);

    // Destination port — bytes 2-3 of L4 header (offset 36-37 or 40-41)
    logic [15:0] dst_port_w;
    assign dst_port_w = vlan_detected ? `HALF(40) : `HALF(36);

    // L4 checksum — TCP: bytes 16-17 of L4 header, UDP: bytes 6-7
    // TCP checksum at offset 50-51 (no VLAN) or 54-55 (VLAN)
    // UDP checksum at offset 40-41 (no VLAN) or 44-45 (VLAN)
    logic is_tcp;
    assign is_tcp = (protocol_w == 8'd6);

    logic is_udp;
    assign is_udp = (protocol_w == 8'd17);

    logic [15:0] l4_checksum_w;
    always_comb begin
        if (is_tcp)
            l4_checksum_w = vlan_detected ? `HALF(54) : `HALF(50);
        else // UDP (or other — won't be used if not is_lb)
            l4_checksum_w = vlan_detected ? `HALF(44) : `HALF(40);
    end

    // ---------------------------------------------------------------
    // Qualification — is this a packet we should load-balance?
    // ---------------------------------------------------------------
    logic is_ipv4;
    assign is_ipv4 = (ethertype == 16'h0008); // 0x0800 little-endian

    logic ihl_ok;
    assign ihl_ok = (ihl == 4'd5);

    logic is_tcp_udp;
    assign is_tcp_udp = is_tcp | is_udp;

    logic is_lb_w;
    assign is_lb_w = first_beat & is_ipv4 & ihl_ok & is_tcp_udp & ~s_axis_tuser_err;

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

    // Parsed metadata — update only on first beat
    always_ff @(posedge clk) begin
        if (rst) begin
            parsed_valid <= 1'b0;
            is_lb_packet <= 1'b0;
        end else if (m_axis_tready | ~m_axis_tvalid) begin
            parsed_valid <= first_beat & s_axis_tvalid;

            if (first_beat & s_axis_tvalid) begin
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

    `undef BYTE
    `undef HALF

endmodule
