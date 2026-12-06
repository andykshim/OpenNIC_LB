// l4_lb_322mhz.sv — OpenNIC box_322mhz user plugin: L4 load balancer
//
// Drop-in replacement for the shell's p2p_322mhz (same port list), instantiated
// by box_322mhz/user_plugin_322mhz_inst.vh.
//
// Port 0 TX (host -> wire):
//   adap_tx -> register slice -> lb_pipeline -> register slice -> cmac_tx
// The slices isolate the pipeline from the packet adapter and CMAC (data and
// tready both registered, "full" mode). End-to-end latency 1 + 6 + 1 = 8
// cycles. lb_pipeline never inserts bubbles inside a packet, so CMAC TX still
// sees gap-free packets (the adapter's packet FIFO guarantees its input is).
//
// Port 0 RX and all other ports: passthrough through two register slices,
// exactly like p2p_322mhz.
//
// Control: lb_axil on axil_aclk (AXI-Lite, table writes = lb_pipeline cfg_clk),
// datapath side on cmac_clk[0]. All CDC is inside lb_axil (see its header).
//
// Resets: generic_reset gives one synchronized active-low reset per clock
// (axil_aclk first: it's the slowest) and runs the mod_rstn/mod_rst_done
// handshake. Our RTL uses active-high synchronous resets, so they're inverted.

`include "open_nic_shell_macros.vh"
`timescale 1ns/1ps
module l4_lb_322mhz #(
  parameter int NUM_CMAC_PORT = 1
) (
  input                          s_axil_awvalid,
  input                   [31:0] s_axil_awaddr,
  output                         s_axil_awready,
  input                          s_axil_wvalid,
  input                   [31:0] s_axil_wdata,
  output                         s_axil_wready,
  output                         s_axil_bvalid,
  output                   [1:0] s_axil_bresp,
  input                          s_axil_bready,
  input                          s_axil_arvalid,
  input                   [31:0] s_axil_araddr,
  output                         s_axil_arready,
  output                         s_axil_rvalid,
  output                  [31:0] s_axil_rdata,
  output                   [1:0] s_axil_rresp,
  input                          s_axil_rready,

  input      [NUM_CMAC_PORT-1:0] s_axis_adap_tx_322mhz_tvalid,
  input  [512*NUM_CMAC_PORT-1:0] s_axis_adap_tx_322mhz_tdata,
  input   [64*NUM_CMAC_PORT-1:0] s_axis_adap_tx_322mhz_tkeep,
  input      [NUM_CMAC_PORT-1:0] s_axis_adap_tx_322mhz_tlast,
  input      [NUM_CMAC_PORT-1:0] s_axis_adap_tx_322mhz_tuser_err,
  output     [NUM_CMAC_PORT-1:0] s_axis_adap_tx_322mhz_tready,

  output     [NUM_CMAC_PORT-1:0] m_axis_adap_rx_322mhz_tvalid,
  output [512*NUM_CMAC_PORT-1:0] m_axis_adap_rx_322mhz_tdata,
  output  [64*NUM_CMAC_PORT-1:0] m_axis_adap_rx_322mhz_tkeep,
  output     [NUM_CMAC_PORT-1:0] m_axis_adap_rx_322mhz_tlast,
  output     [NUM_CMAC_PORT-1:0] m_axis_adap_rx_322mhz_tuser_err,

  output     [NUM_CMAC_PORT-1:0] m_axis_cmac_tx_tvalid,
  output [512*NUM_CMAC_PORT-1:0] m_axis_cmac_tx_tdata,
  output  [64*NUM_CMAC_PORT-1:0] m_axis_cmac_tx_tkeep,
  output     [NUM_CMAC_PORT-1:0] m_axis_cmac_tx_tlast,
  output     [NUM_CMAC_PORT-1:0] m_axis_cmac_tx_tuser_err,
  input      [NUM_CMAC_PORT-1:0] m_axis_cmac_tx_tready,

  input      [NUM_CMAC_PORT-1:0] s_axis_cmac_rx_tvalid,
  input  [512*NUM_CMAC_PORT-1:0] s_axis_cmac_rx_tdata,
  input   [64*NUM_CMAC_PORT-1:0] s_axis_cmac_rx_tkeep,
  input      [NUM_CMAC_PORT-1:0] s_axis_cmac_rx_tlast,
  input      [NUM_CMAC_PORT-1:0] s_axis_cmac_rx_tuser_err,

  input                          mod_rstn,
  output                         mod_rst_done,

  input                          axil_aclk,
  input      [NUM_CMAC_PORT-1:0] cmac_clk
);

  wire                     axil_aresetn;
  wire [NUM_CMAC_PORT-1:0] cmac_rstn;

  generic_reset #(
    .NUM_INPUT_CLK  (1 + NUM_CMAC_PORT),
    .RESET_DURATION (100)
  ) reset_inst (
    .mod_rstn     (mod_rstn),
    .mod_rst_done (mod_rst_done),
    .clk          ({cmac_clk, axil_aclk}),
    .rstn         ({cmac_rstn, axil_aresetn})
  );

  // ---------------------------------------------------------------
  // Control: AXI-Lite slave + CDC
  // ---------------------------------------------------------------
  logic        lb_enable, lb_cnt_clr;
  logic [63:0] cnt_pkt, cnt_lb, cnt_bypass, cnt_no_backend, cnt_err;

  logic                           tbl_wr_en;
  logic [lb_pkg::TABLE_IDX_W-1:0] tbl_wr_addr;
  logic [lb_pkg::BE_IDX_W-1:0]    tbl_wr_data;
  logic                           be_wr_en;
  logic [lb_pkg::BE_IDX_W-1:0]    be_wr_addr;
  logic                           be_wr_valid;
  logic [47:0]                    be_wr_mac;
  logic [31:0]                    be_wr_ip;

  lb_axil lb_axil_inst (
    .aclk            (axil_aclk),
    .arst            (~axil_aresetn),

    .s_axil_awvalid  (s_axil_awvalid),
    .s_axil_awaddr   (s_axil_awaddr),
    .s_axil_awready  (s_axil_awready),
    .s_axil_wvalid   (s_axil_wvalid),
    .s_axil_wdata    (s_axil_wdata),
    .s_axil_wready   (s_axil_wready),
    .s_axil_bvalid   (s_axil_bvalid),
    .s_axil_bresp    (s_axil_bresp),
    .s_axil_bready   (s_axil_bready),
    .s_axil_arvalid  (s_axil_arvalid),
    .s_axil_araddr   (s_axil_araddr),
    .s_axil_arready  (s_axil_arready),
    .s_axil_rvalid   (s_axil_rvalid),
    .s_axil_rdata    (s_axil_rdata),
    .s_axil_rresp    (s_axil_rresp),
    .s_axil_rready   (s_axil_rready),

    .tbl_wr_en       (tbl_wr_en),
    .tbl_wr_addr     (tbl_wr_addr),
    .tbl_wr_data     (tbl_wr_data),
    .be_wr_en        (be_wr_en),
    .be_wr_addr      (be_wr_addr),
    .be_wr_valid     (be_wr_valid),
    .be_wr_mac       (be_wr_mac),
    .be_wr_ip        (be_wr_ip),

    .clk             (cmac_clk[0]),
    .rst             (~cmac_rstn[0]),
    .enable          (lb_enable),
    .cnt_clr         (lb_cnt_clr),
    .cnt_pkt         (cnt_pkt),
    .cnt_lb          (cnt_lb),
    .cnt_bypass      (cnt_bypass),
    .cnt_no_backend  (cnt_no_backend),
    .cnt_err         (cnt_err)
  );

  // ---------------------------------------------------------------
  // Port 0 TX: slice -> lb_pipeline -> slice
  // ---------------------------------------------------------------
  logic         lb_in_tvalid,  lb_in_tlast,  lb_in_tuser_err,  lb_in_tready;
  logic [511:0] lb_in_tdata;
  logic  [63:0] lb_in_tkeep;
  logic         lb_out_tvalid, lb_out_tlast, lb_out_tuser_err, lb_out_tready;
  logic [511:0] lb_out_tdata;
  logic  [63:0] lb_out_tkeep;

  axi_stream_register_slice #(
    .TDATA_W (512),
    .TUSER_W (1),
    .MODE    ("full")
  ) tx_in_slice_inst (
    .s_axis_tvalid (s_axis_adap_tx_322mhz_tvalid[0]),
    .s_axis_tdata  (s_axis_adap_tx_322mhz_tdata[511:0]),
    .s_axis_tkeep  (s_axis_adap_tx_322mhz_tkeep[63:0]),
    .s_axis_tlast  (s_axis_adap_tx_322mhz_tlast[0]),
    .s_axis_tid    (0),
    .s_axis_tdest  (0),
    .s_axis_tuser  (s_axis_adap_tx_322mhz_tuser_err[0]),
    .s_axis_tready (s_axis_adap_tx_322mhz_tready[0]),
    .m_axis_tvalid (lb_in_tvalid),
    .m_axis_tdata  (lb_in_tdata),
    .m_axis_tkeep  (lb_in_tkeep),
    .m_axis_tlast  (lb_in_tlast),
    .m_axis_tid    (),
    .m_axis_tdest  (),
    .m_axis_tuser  (lb_in_tuser_err),
    .m_axis_tready (lb_in_tready),
    .aclk          (cmac_clk[0]),
    .aresetn       (cmac_rstn[0])
  );

  lb_pipeline lb_pipeline_inst (
    .clk              (cmac_clk[0]),
    .rst              (~cmac_rstn[0]),
    .enable           (lb_enable),
    .cnt_clr          (lb_cnt_clr),

    .s_axis_tdata     (lb_in_tdata),
    .s_axis_tkeep     (lb_in_tkeep),
    .s_axis_tvalid    (lb_in_tvalid),
    .s_axis_tlast     (lb_in_tlast),
    .s_axis_tuser_err (lb_in_tuser_err),
    .s_axis_tready    (lb_in_tready),

    .m_axis_tdata     (lb_out_tdata),
    .m_axis_tkeep     (lb_out_tkeep),
    .m_axis_tvalid    (lb_out_tvalid),
    .m_axis_tlast     (lb_out_tlast),
    .m_axis_tuser_err (lb_out_tuser_err),
    .m_axis_tready    (lb_out_tready),

    .cnt_pkt          (cnt_pkt),
    .cnt_lb           (cnt_lb),
    .cnt_bypass       (cnt_bypass),
    .cnt_no_backend   (cnt_no_backend),
    .cnt_err          (cnt_err),

    .cfg_clk          (axil_aclk),
    .tbl_wr_en        (tbl_wr_en),
    .tbl_wr_addr      (tbl_wr_addr),
    .tbl_wr_data      (tbl_wr_data),
    .be_wr_en         (be_wr_en),
    .be_wr_addr       (be_wr_addr),
    .be_wr_valid      (be_wr_valid),
    .be_wr_mac        (be_wr_mac),
    .be_wr_ip         (be_wr_ip)
  );

  axi_stream_register_slice #(
    .TDATA_W (512),
    .TUSER_W (1),
    .MODE    ("full")
  ) tx_out_slice_inst (
    .s_axis_tvalid (lb_out_tvalid),
    .s_axis_tdata  (lb_out_tdata),
    .s_axis_tkeep  (lb_out_tkeep),
    .s_axis_tlast  (lb_out_tlast),
    .s_axis_tid    (0),
    .s_axis_tdest  (0),
    .s_axis_tuser  (lb_out_tuser_err),
    .s_axis_tready (lb_out_tready),
    .m_axis_tvalid (m_axis_cmac_tx_tvalid[0]),
    .m_axis_tdata  (m_axis_cmac_tx_tdata[511:0]),
    .m_axis_tkeep  (m_axis_cmac_tx_tkeep[63:0]),
    .m_axis_tlast  (m_axis_cmac_tx_tlast[0]),
    .m_axis_tid    (),
    .m_axis_tdest  (),
    .m_axis_tuser  (m_axis_cmac_tx_tuser_err[0]),
    .m_axis_tready (m_axis_cmac_tx_tready[0]),
    .aclk          (cmac_clk[0]),
    .aresetn       (cmac_rstn[0])
  );

  // ---------------------------------------------------------------
  // Passthrough: TX on ports >= 1, RX on all ports (as p2p_322mhz)
  // ---------------------------------------------------------------
  generate for (genvar i = 0; i < NUM_CMAC_PORT; i++) begin: port
    wire         rx_tvalid, rx_tlast, rx_tuser_err;
    wire [511:0] rx_tdata;
    wire  [63:0] rx_tkeep;

    axi_stream_register_slice #(
      .TDATA_W (512),
      .TUSER_W (1),
      .MODE    ("full")
    ) rx_slice_0_inst (
      .s_axis_tvalid (s_axis_cmac_rx_tvalid[i]),
      .s_axis_tdata  (s_axis_cmac_rx_tdata[`getvec(512, i)]),
      .s_axis_tkeep  (s_axis_cmac_rx_tkeep[`getvec(64, i)]),
      .s_axis_tlast  (s_axis_cmac_rx_tlast[i]),
      .s_axis_tid    (0),
      .s_axis_tdest  (0),
      .s_axis_tuser  (s_axis_cmac_rx_tuser_err[i]),
      .s_axis_tready (),
      .m_axis_tvalid (rx_tvalid),
      .m_axis_tdata  (rx_tdata),
      .m_axis_tkeep  (rx_tkeep),
      .m_axis_tlast  (rx_tlast),
      .m_axis_tid    (),
      .m_axis_tdest  (),
      .m_axis_tuser  (rx_tuser_err),
      .m_axis_tready (1'b1),
      .aclk          (cmac_clk[i]),
      .aresetn       (cmac_rstn[i])
    );

    axi_stream_register_slice #(
      .TDATA_W (512),
      .TUSER_W (1),
      .MODE    ("full")
    ) rx_slice_1_inst (
      .s_axis_tvalid (rx_tvalid),
      .s_axis_tdata  (rx_tdata),
      .s_axis_tkeep  (rx_tkeep),
      .s_axis_tlast  (rx_tlast),
      .s_axis_tid    (0),
      .s_axis_tdest  (0),
      .s_axis_tuser  (rx_tuser_err),
      .s_axis_tready (),
      .m_axis_tvalid (m_axis_adap_rx_322mhz_tvalid[i]),
      .m_axis_tdata  (m_axis_adap_rx_322mhz_tdata[`getvec(512, i)]),
      .m_axis_tkeep  (m_axis_adap_rx_322mhz_tkeep[`getvec(64, i)]),
      .m_axis_tlast  (m_axis_adap_rx_322mhz_tlast[i]),
      .m_axis_tid    (),
      .m_axis_tdest  (),
      .m_axis_tuser  (m_axis_adap_rx_322mhz_tuser_err[i]),
      .m_axis_tready (1'b1),
      .aclk          (cmac_clk[i]),
      .aresetn       (cmac_rstn[i])
    );

    if (i > 0) begin: tx_pass
      wire         tx_tvalid, tx_tlast, tx_tuser_err, tx_tready;
      wire [511:0] tx_tdata;
      wire  [63:0] tx_tkeep;

      axi_stream_register_slice #(
        .TDATA_W (512),
        .TUSER_W (1),
        .MODE    ("full")
      ) tx_slice_0_inst (
        .s_axis_tvalid (s_axis_adap_tx_322mhz_tvalid[i]),
        .s_axis_tdata  (s_axis_adap_tx_322mhz_tdata[`getvec(512, i)]),
        .s_axis_tkeep  (s_axis_adap_tx_322mhz_tkeep[`getvec(64, i)]),
        .s_axis_tlast  (s_axis_adap_tx_322mhz_tlast[i]),
        .s_axis_tid    (0),
        .s_axis_tdest  (0),
        .s_axis_tuser  (s_axis_adap_tx_322mhz_tuser_err[i]),
        .s_axis_tready (s_axis_adap_tx_322mhz_tready[i]),
        .m_axis_tvalid (tx_tvalid),
        .m_axis_tdata  (tx_tdata),
        .m_axis_tkeep  (tx_tkeep),
        .m_axis_tlast  (tx_tlast),
        .m_axis_tid    (),
        .m_axis_tdest  (),
        .m_axis_tuser  (tx_tuser_err),
        .m_axis_tready (tx_tready),
        .aclk          (cmac_clk[i]),
        .aresetn       (cmac_rstn[i])
      );

      axi_stream_register_slice #(
        .TDATA_W (512),
        .TUSER_W (1),
        .MODE    ("full")
      ) tx_slice_1_inst (
        .s_axis_tvalid (tx_tvalid),
        .s_axis_tdata  (tx_tdata),
        .s_axis_tkeep  (tx_tkeep),
        .s_axis_tlast  (tx_tlast),
        .s_axis_tid    (0),
        .s_axis_tdest  (0),
        .s_axis_tuser  (tx_tuser_err),
        .s_axis_tready (tx_tready),
        .m_axis_tvalid (m_axis_cmac_tx_tvalid[i]),
        .m_axis_tdata  (m_axis_cmac_tx_tdata[`getvec(512, i)]),
        .m_axis_tkeep  (m_axis_cmac_tx_tkeep[`getvec(64, i)]),
        .m_axis_tlast  (m_axis_cmac_tx_tlast[i]),
        .m_axis_tid    (),
        .m_axis_tdest  (),
        .m_axis_tuser  (m_axis_cmac_tx_tuser_err[i]),
        .m_axis_tready (m_axis_cmac_tx_tready[i]),
        .aclk          (cmac_clk[i]),
        .aresetn       (cmac_rstn[i])
      );
    end
  end
  endgenerate

endmodule: l4_lb_322mhz
