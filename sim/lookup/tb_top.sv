// tb_top.sv — parser -> hash -> lookup, for sim/lookup/test_lookup.py
//
// The tests send real frames, and the parser and hash produce table_idx. The
// fields of m_meta that the bench checks get one port each, so cocotb can read
// them by name without hard-coding the struct's bit offsets.

module tb_top
    import lb_pkg::*;
(
    input  logic         clk,
    input  logic         rst,

    input  logic [511:0] s_axis_tdata,
    input  logic [63:0]  s_axis_tkeep,
    input  logic         s_axis_tvalid,
    input  logic         s_axis_tlast,
    input  logic         s_axis_tuser_err,
    output logic         s_axis_tready,

    output logic [511:0] m_axis_tdata,
    output logic [63:0]  m_axis_tkeep,
    output logic         m_axis_tvalid,
    output logic         m_axis_tlast,
    output logic         m_axis_tuser_err,
    input  logic         m_axis_tready,

    output logic         parsed_valid,
    output logic         is_lb_packet,
    output logic [16:0]  table_idx,
    output logic [7:0]   backend_idx,
    output logic         be_valid,
    output logic [47:0]  new_dst_mac,
    output logic [31:0]  new_dst_ip,

    // Table write ports
    input  logic         cfg_clk,
    input  logic         tbl_wr_en,
    input  logic [16:0]  tbl_wr_addr,
    input  logic [7:0]   tbl_wr_data,
    input  logic         be_wr_en,
    input  logic [7:0]   be_wr_addr,
    input  logic         be_wr_valid,
    input  logic [47:0]  be_wr_mac,
    input  logic [31:0]  be_wr_ip
);

    // parser -> hash
    logic [511:0] p_tdata;
    logic [63:0]  p_tkeep;
    logic         p_tvalid;
    logic         p_tlast;
    logic         p_tuser_err;
    logic         p_tready;

    logic         p_parsed_valid;
    logic         p_is_lb_packet;
    logic         p_is_vlan;
    logic [31:0]  p_src_ip;
    logic [31:0]  p_dst_ip;
    logic [15:0]  p_src_port;
    logic [15:0]  p_dst_port;
    logic [7:0]   p_protocol;
    logic [31:0]  p_old_dst_ip;
    logic [15:0]  p_old_ip_checksum;
    logic [15:0]  p_old_l4_checksum;

    // hash -> lookup
    logic [511:0] h_tdata;
    logic [63:0]  h_tkeep;
    logic         h_tvalid;
    logic         h_tlast;
    logic         h_tuser_err;
    logic         h_tready;
    lb_meta_t     h_meta;

    lb_meta_t     meta;

    parser u_parser (
        .clk,
        .rst,
        .s_axis_tdata,
        .s_axis_tkeep,
        .s_axis_tvalid,
        .s_axis_tlast,
        .s_axis_tuser_err,
        .s_axis_tready,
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
        .clk,
        .rst,
        .s_axis_tdata     (p_tdata),
        .s_axis_tkeep     (p_tkeep),
        .s_axis_tvalid    (p_tvalid),
        .s_axis_tlast     (p_tlast),
        .s_axis_tuser_err (p_tuser_err),
        .s_axis_tready    (p_tready),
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
        .clk,
        .rst,
        .s_axis_tdata     (h_tdata),
        .s_axis_tkeep     (h_tkeep),
        .s_axis_tvalid    (h_tvalid),
        .s_axis_tlast     (h_tlast),
        .s_axis_tuser_err (h_tuser_err),
        .s_axis_tready    (h_tready),
        .s_meta           (h_meta),
        .m_axis_tdata,
        .m_axis_tkeep,
        .m_axis_tvalid,
        .m_axis_tlast,
        .m_axis_tuser_err,
        .m_axis_tready,
        .m_meta           (meta),
        .cfg_clk,
        .tbl_wr_en,
        .tbl_wr_addr,
        .tbl_wr_data,
        .be_wr_en,
        .be_wr_addr,
        .be_wr_valid,
        .be_wr_mac,
        .be_wr_ip
    );

    assign parsed_valid = meta.parsed_valid;
    assign is_lb_packet = meta.is_lb_packet;
    assign table_idx    = meta.table_idx;
    assign backend_idx  = meta.backend_idx;
    assign be_valid     = meta.be_valid;
    assign new_dst_mac  = meta.new_dst_mac;
    assign new_dst_ip   = meta.new_dst_ip;

endmodule
