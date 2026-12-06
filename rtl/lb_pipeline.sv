// lb_pipeline.sv — Full LB datapath: parser -> hash -> lookup -> rewrite
//
// One datapath clock (clk). Table write ports are on cfg_clk and go straight
// to lookup (dual-clock BRAM). No AXI-Lite, CDC or reset polarity handling
// here: that is the box_322mhz wrapper's job. enable and cnt_clr must
// already be synchronized to clk.
//
// Latency: parser 1 + hash 1 + lookup 3 + rewrite 1 = 6 cycles, full
// throughput (one beat per cycle). No beat-alignment FIFO: the metadata
// travels with each beat.
//
// Enable: ANDed into is_lb_packet between parser and hash. Rewrite only looks
// at the metadata on a packet's first beat, so the gate takes effect per
// packet; a toggle mid-packet does not split it. enable = 0 makes every packet
// pass through unmodified (counted as BYPASS).
//
// Counters: one per packet, counted at the output handshake on tlast.
// The class is latched on the first beat, so it matches what rewrite did.
//   ERR         tuser_err on the last beat (counted here only)
//   PKT         every packet without tuser_err  = LB + BYPASS + NO_BACKEND
//   LB          rewritten
//   BYPASS      not an LB packet (non-IPv4, fragment, IP options, runt, or
//               enable = 0)
//   NO_BACKEND  LB packet, but the backend entry is not valid
// Nothing is dropped yet, so there is no drop counter.

module lb_pipeline
    import lb_pkg::*;
#(
    parameter int CNT_W = 64
)(
    input  logic         clk,
    input  logic         rst,

    // --- Control (clk domain) ---
    input  logic         enable,
    input  logic         cnt_clr,

    // --- AXI-Stream slave (from CMAC side) ---
    input  logic [511:0] s_axis_tdata,
    input  logic [63:0]  s_axis_tkeep,
    input  logic         s_axis_tvalid,
    input  logic         s_axis_tlast,
    input  logic         s_axis_tuser_err,
    output logic         s_axis_tready,

    // --- AXI-Stream master ---
    output logic [511:0] m_axis_tdata,
    output logic [63:0]  m_axis_tkeep,
    output logic         m_axis_tvalid,
    output logic         m_axis_tlast,
    output logic         m_axis_tuser_err,
    input  logic         m_axis_tready,

    // --- Counters (clk domain) ---
    output logic [CNT_W-1:0] cnt_pkt,
    output logic [CNT_W-1:0] cnt_lb,
    output logic [CNT_W-1:0] cnt_bypass,
    output logic [CNT_W-1:0] cnt_no_backend,
    output logic [CNT_W-1:0] cnt_err,

    // --- Table write ports (cfg_clk domain) ---
    input  logic                   cfg_clk,

    input  logic                   tbl_wr_en,
    input  logic [TABLE_IDX_W-1:0] tbl_wr_addr,
    input  logic [BE_IDX_W-1:0]    tbl_wr_data,

    input  logic                   be_wr_en,
    input  logic [BE_IDX_W-1:0]    be_wr_addr,
    input  logic                   be_wr_valid,
    input  logic [47:0]            be_wr_mac,
    input  logic [31:0]            be_wr_ip
);

    // ---------------------------------------------------------------
    // Stage wiring
    // ---------------------------------------------------------------
    // parser -> hash
    logic [511:0] p_tdata;
    logic [63:0]  p_tkeep;
    logic         p_tvalid, p_tlast, p_tuser_err, p_tready;
    logic         p_parsed_valid, p_is_lb_packet, p_is_vlan;
    logic [31:0]  p_src_ip, p_dst_ip, p_old_dst_ip;
    logic [15:0]  p_src_port, p_dst_port, p_old_ip_checksum, p_old_l4_checksum;
    logic [7:0]   p_protocol;

    // hash -> lookup
    logic [511:0] h_tdata;
    logic [63:0]  h_tkeep;
    logic         h_tvalid, h_tlast, h_tuser_err, h_tready;
    lb_meta_t     h_meta;

    // lookup -> rewrite
    logic [511:0] l_tdata;
    logic [63:0]  l_tkeep;
    logic         l_tvalid, l_tlast, l_tuser_err, l_tready;
    lb_meta_t     l_meta;

    // rewrite -> output
    lb_meta_t     r_meta;
    logic         r_rewritten;

    parser u_parser (
        .clk, .rst,
        .s_axis_tdata, .s_axis_tkeep, .s_axis_tvalid, .s_axis_tlast,
        .s_axis_tuser_err, .s_axis_tready,
        .m_axis_tdata     (p_tdata),
        .m_axis_tkeep     (p_tkeep),
        .m_axis_tvalid    (p_tvalid),
        .m_axis_tlast     (p_tlast),
        .m_axis_tuser_err (p_tuser_err),
        .m_axis_tready    (p_tready),
        .parsed_valid     (p_parsed_valid),
        .is_lb_packet     (p_is_lb_packet),
        .is_vlan          (p_is_vlan),
        .src_ip           (p_src_ip),
        .dst_ip           (p_dst_ip),
        .src_port         (p_src_port),
        .dst_port         (p_dst_port),
        .protocol         (p_protocol),
        .old_dst_ip       (p_old_dst_ip),
        .old_ip_checksum  (p_old_ip_checksum),
        .old_l4_checksum  (p_old_l4_checksum)
    );

    hash u_hash (
        .clk, .rst,
        .s_axis_tdata     (p_tdata),
        .s_axis_tkeep     (p_tkeep),
        .s_axis_tvalid    (p_tvalid),
        .s_axis_tlast     (p_tlast),
        .s_axis_tuser_err (p_tuser_err),
        .s_axis_tready    (p_tready),
        .parsed_valid     (p_parsed_valid),
        .is_lb_packet     (p_is_lb_packet & enable),   // enable gate
        .is_vlan          (p_is_vlan),
        .src_ip           (p_src_ip),
        .dst_ip           (p_dst_ip),
        .src_port         (p_src_port),
        .dst_port         (p_dst_port),
        .protocol         (p_protocol),
        .old_dst_ip       (p_old_dst_ip),
        .old_ip_checksum  (p_old_ip_checksum),
        .old_l4_checksum  (p_old_l4_checksum),
        .m_axis_tdata     (h_tdata),
        .m_axis_tkeep     (h_tkeep),
        .m_axis_tvalid    (h_tvalid),
        .m_axis_tlast     (h_tlast),
        .m_axis_tuser_err (h_tuser_err),
        .m_axis_tready    (h_tready),
        .m_meta           (h_meta)
    );

    lookup u_lookup (
        .clk, .rst,
        .s_axis_tdata     (h_tdata),
        .s_axis_tkeep     (h_tkeep),
        .s_axis_tvalid    (h_tvalid),
        .s_axis_tlast     (h_tlast),
        .s_axis_tuser_err (h_tuser_err),
        .s_axis_tready    (h_tready),
        .s_meta           (h_meta),
        .m_axis_tdata     (l_tdata),
        .m_axis_tkeep     (l_tkeep),
        .m_axis_tvalid    (l_tvalid),
        .m_axis_tlast     (l_tlast),
        .m_axis_tuser_err (l_tuser_err),
        .m_axis_tready    (l_tready),
        .m_meta           (l_meta),
        .cfg_clk,
        .tbl_wr_en, .tbl_wr_addr, .tbl_wr_data,
        .be_wr_en, .be_wr_addr, .be_wr_valid, .be_wr_mac, .be_wr_ip
    );

    rewrite u_rewrite (
        .clk, .rst,
        .s_axis_tdata     (l_tdata),
        .s_axis_tkeep     (l_tkeep),
        .s_axis_tvalid    (l_tvalid),
        .s_axis_tlast     (l_tlast),
        .s_axis_tuser_err (l_tuser_err),
        .s_axis_tready    (l_tready),
        .s_meta           (l_meta),
        .m_axis_tdata, .m_axis_tkeep, .m_axis_tvalid, .m_axis_tlast,
        .m_axis_tuser_err, .m_axis_tready,
        .m_meta           (r_meta),
        .m_rewritten      (r_rewritten)
    );

    // ---------------------------------------------------------------
    // Counters
    // ---------------------------------------------------------------
    // Packet class as {is_lb, rewritten}: 11 = LB, 10 = NO_BACKEND,
    // 00 = BYPASS (rewritten implies is_lb, so 01 cannot happen)
    logic       out_hs;
    logic [1:0] cls_now, cls_q, cls;

    assign out_hs = m_axis_tvalid & m_axis_tready;

    // Class of the beat on the bus, meaningful on the first beat only
    assign cls_now = {r_meta.is_lb_packet, r_rewritten};

    // First beat: use it directly (one-beat packets). Later beats: latched.
    assign cls = r_meta.parsed_valid ? cls_now : cls_q;

    always_ff @(posedge clk) begin
        if (out_hs && r_meta.parsed_valid)
            cls_q <= cls_now;
    end

    always_ff @(posedge clk) begin
        if (rst || cnt_clr) begin
            cnt_pkt        <= '0;
            cnt_lb         <= '0;
            cnt_bypass     <= '0;
            cnt_no_backend <= '0;
            cnt_err        <= '0;
        end else if (out_hs && m_axis_tlast) begin
            if (m_axis_tuser_err) begin
                cnt_err <= cnt_err + 1'b1;
            end else begin
                cnt_pkt <= cnt_pkt + 1'b1;
                if (cls[0])      cnt_lb         <= cnt_lb + 1'b1;
                else if (cls[1]) cnt_no_backend <= cnt_no_backend + 1'b1;
                else             cnt_bypass     <= cnt_bypass + 1'b1;
            end
        end
    end

endmodule
