// *************************************************************************
//
// Copyright 2020 Xilinx, Inc.
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.
//
// *************************************************************************
wire        axil_lb_awvalid;
wire [31:0] axil_lb_awaddr;
wire        axil_lb_awready;
wire        axil_lb_wvalid;
wire [31:0] axil_lb_wdata;
wire        axil_lb_wready;
wire        axil_lb_bvalid;
wire  [1:0] axil_lb_bresp;
wire        axil_lb_bready;
wire        axil_lb_arvalid;
wire [31:0] axil_lb_araddr;
wire        axil_lb_arready;
wire        axil_lb_rvalid;
wire [31:0] axil_lb_rdata;
wire  [1:0] axil_lb_rresp;
wire        axil_lb_rready;

wire        axil_dummy_awvalid;
wire [31:0] axil_dummy_awaddr;
wire        axil_dummy_awready;
wire        axil_dummy_wvalid;
wire [31:0] axil_dummy_wdata;
wire        axil_dummy_wready;
wire        axil_dummy_bvalid;
wire  [1:0] axil_dummy_bresp;
wire        axil_dummy_bready;
wire        axil_dummy_arvalid;
wire [31:0] axil_dummy_araddr;
wire        axil_dummy_arready;
wire        axil_dummy_rvalid;
wire [31:0] axil_dummy_rdata;
wire  [1:0] axil_dummy_rresp;
wire        axil_dummy_rready;

box_322mhz_address_map address_map_inst (
  .s_axil_awvalid       (s_axil_awvalid),
  .s_axil_awaddr        (s_axil_awaddr),
  .s_axil_awready       (s_axil_awready),
  .s_axil_wvalid        (s_axil_wvalid),
  .s_axil_wdata         (s_axil_wdata),
  .s_axil_wready        (s_axil_wready),
  .s_axil_bvalid        (s_axil_bvalid),
  .s_axil_bresp         (s_axil_bresp),
  .s_axil_bready        (s_axil_bready),
  .s_axil_arvalid       (s_axil_arvalid),
  .s_axil_araddr        (s_axil_araddr),
  .s_axil_arready       (s_axil_arready),
  .s_axil_rvalid        (s_axil_rvalid),
  .s_axil_rdata         (s_axil_rdata),
  .s_axil_rresp         (s_axil_rresp),
  .s_axil_rready        (s_axil_rready),

  .m_axil_lb_awvalid   (axil_lb_awvalid),
  .m_axil_lb_awaddr    (axil_lb_awaddr),
  .m_axil_lb_awready   (axil_lb_awready),
  .m_axil_lb_wvalid    (axil_lb_wvalid),
  .m_axil_lb_wdata     (axil_lb_wdata),
  .m_axil_lb_wready    (axil_lb_wready),
  .m_axil_lb_bvalid    (axil_lb_bvalid),
  .m_axil_lb_bresp     (axil_lb_bresp),
  .m_axil_lb_bready    (axil_lb_bready),
  .m_axil_lb_arvalid   (axil_lb_arvalid),
  .m_axil_lb_araddr    (axil_lb_araddr),
  .m_axil_lb_arready   (axil_lb_arready),
  .m_axil_lb_rvalid    (axil_lb_rvalid),
  .m_axil_lb_rdata     (axil_lb_rdata),
  .m_axil_lb_rresp     (axil_lb_rresp),
  .m_axil_lb_rready    (axil_lb_rready),

  .m_axil_dummy_awvalid (axil_dummy_awvalid),
  .m_axil_dummy_awaddr  (axil_dummy_awaddr),
  .m_axil_dummy_awready (axil_dummy_awready),
  .m_axil_dummy_wvalid  (axil_dummy_wvalid),
  .m_axil_dummy_wdata   (axil_dummy_wdata),
  .m_axil_dummy_wready  (axil_dummy_wready),
  .m_axil_dummy_bvalid  (axil_dummy_bvalid),
  .m_axil_dummy_bresp   (axil_dummy_bresp),
  .m_axil_dummy_bready  (axil_dummy_bready),
  .m_axil_dummy_arvalid (axil_dummy_arvalid),
  .m_axil_dummy_araddr  (axil_dummy_araddr),
  .m_axil_dummy_arready (axil_dummy_arready),
  .m_axil_dummy_rvalid  (axil_dummy_rvalid),
  .m_axil_dummy_rdata   (axil_dummy_rdata),
  .m_axil_dummy_rresp   (axil_dummy_rresp),
  .m_axil_dummy_rready  (axil_dummy_rready),

  .aclk                 (axil_aclk),
  .aresetn              (internal_box_rstn)
);

// Sink for the unused dummy register interface
axi_lite_slave #(
  .REG_ADDR_W (12),
  .REG_PREFIX (16'hD000)
) dummy_reg_inst (
  .s_axil_awvalid (axil_dummy_awvalid),
  .s_axil_awaddr  (axil_dummy_awaddr),
  .s_axil_awready (axil_dummy_awready),
  .s_axil_wvalid  (axil_dummy_wvalid),
  .s_axil_wdata   (axil_dummy_wdata),
  .s_axil_wready  (axil_dummy_wready),
  .s_axil_bvalid  (axil_dummy_bvalid),
  .s_axil_bresp   (axil_dummy_bresp),
  .s_axil_bready  (axil_dummy_bready),
  .s_axil_arvalid (axil_dummy_arvalid),
  .s_axil_araddr  (axil_dummy_araddr),
  .s_axil_arready (axil_dummy_arready),
  .s_axil_rvalid  (axil_dummy_rvalid),
  .s_axil_rdata   (axil_dummy_rdata),
  .s_axil_rresp   (axil_dummy_rresp),
  .s_axil_rready  (axil_dummy_rready),

  .aresetn        (internal_box_rstn),
  .aclk           (axil_aclk)
);

