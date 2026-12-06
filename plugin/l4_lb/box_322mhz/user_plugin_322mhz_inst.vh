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
localparam C_NUM_USER_BLOCK = 1;

// Make sure for all the unused reset pair, corresponding bits in
// "mod_rst_done" are tied to 0
assign mod_rst_done[7:C_NUM_USER_BLOCK] = {(8-C_NUM_USER_BLOCK){1'b1}};

l4_lb_322mhz #(
  .NUM_CMAC_PORT (NUM_CMAC_PORT)
) l4_lb_322mhz_inst (
  .s_axil_awvalid                  (axil_lb_awvalid),
  .s_axil_awaddr                   (axil_lb_awaddr),
  .s_axil_awready                  (axil_lb_awready),
  .s_axil_wvalid                   (axil_lb_wvalid),
  .s_axil_wdata                    (axil_lb_wdata),
  .s_axil_wready                   (axil_lb_wready),
  .s_axil_bvalid                   (axil_lb_bvalid),
  .s_axil_bresp                    (axil_lb_bresp),
  .s_axil_bready                   (axil_lb_bready),
  .s_axil_arvalid                  (axil_lb_arvalid),
  .s_axil_araddr                   (axil_lb_araddr),
  .s_axil_arready                  (axil_lb_arready),
  .s_axil_rvalid                   (axil_lb_rvalid),
  .s_axil_rdata                    (axil_lb_rdata),
  .s_axil_rresp                    (axil_lb_rresp),
  .s_axil_rready                   (axil_lb_rready),

  .s_axis_adap_tx_322mhz_tvalid    (s_axis_adap_tx_322mhz_tvalid),
  .s_axis_adap_tx_322mhz_tdata     (s_axis_adap_tx_322mhz_tdata),
  .s_axis_adap_tx_322mhz_tkeep     (s_axis_adap_tx_322mhz_tkeep),
  .s_axis_adap_tx_322mhz_tlast     (s_axis_adap_tx_322mhz_tlast),
  .s_axis_adap_tx_322mhz_tuser_err (s_axis_adap_tx_322mhz_tuser_err),
  .s_axis_adap_tx_322mhz_tready    (s_axis_adap_tx_322mhz_tready),

  .m_axis_adap_rx_322mhz_tvalid    (m_axis_adap_rx_322mhz_tvalid),
  .m_axis_adap_rx_322mhz_tdata     (m_axis_adap_rx_322mhz_tdata),
  .m_axis_adap_rx_322mhz_tkeep     (m_axis_adap_rx_322mhz_tkeep),
  .m_axis_adap_rx_322mhz_tlast     (m_axis_adap_rx_322mhz_tlast),
  .m_axis_adap_rx_322mhz_tuser_err (m_axis_adap_rx_322mhz_tuser_err),

  .m_axis_cmac_tx_tvalid           (m_axis_cmac_tx_tvalid),
  .m_axis_cmac_tx_tdata            (m_axis_cmac_tx_tdata),
  .m_axis_cmac_tx_tkeep            (m_axis_cmac_tx_tkeep),
  .m_axis_cmac_tx_tlast            (m_axis_cmac_tx_tlast),
  .m_axis_cmac_tx_tuser_err        (m_axis_cmac_tx_tuser_err),
  .m_axis_cmac_tx_tready           (m_axis_cmac_tx_tready),

  .s_axis_cmac_rx_tvalid           (s_axis_cmac_rx_tvalid),
  .s_axis_cmac_rx_tdata            (s_axis_cmac_rx_tdata),
  .s_axis_cmac_rx_tkeep            (s_axis_cmac_rx_tkeep),
  .s_axis_cmac_rx_tlast            (s_axis_cmac_rx_tlast),
  .s_axis_cmac_rx_tuser_err        (s_axis_cmac_rx_tuser_err),

  .mod_rstn                        (mod_rstn[0]),
  .mod_rst_done                    (mod_rst_done[0]),

  .axil_aclk                       (axil_aclk),
  .cmac_clk                        (cmac_clk)
);
