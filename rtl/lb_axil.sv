// lb_axil.sv — AXI-Lite register slave for the LB (architecture.md §9)
//
// Two clock domains:
//   aclk  shell axil_aclk (125 MHz): AXI-Lite, CTRL, TABLE_ADDR, shadows,
//         table write ports (wire these to lb_pipeline's cfg_clk side)
//   clk   datapath cmac_clk (322 MHz): enable, cnt_clr, counter snapshot
//
// Port list matches the shell's box AXI-Lite (32-bit, no wstrb/prot).
// Offsets are box-relative (the shell's address map subtracts the base).
//
// CDC (all in this module, no XPM so Icarus can run it):
//   enable    level, 2-flop sync into clk
//   cnt_clr   toggle in aclk -> edge-detect in clk -> 1-cycle pulse
//   counters  reading any counter LO word toggles snap_req. The clk side
//             captures all five counters into snap and echoes the toggle as
//             snap_ack. The read completes when the ack comes back. snap is
//             stable from then until the next LO read, so the HI read (and
//             the LO data itself) can be taken straight from it.
//             If clk never answers (cmac_clk stopped or in reset), the read
//             returns SLVERR after SNAP_TIMEOUT aclk cycles instead of hanging
//             the host. A late ack is harmless: the next read compares
//             req == ack, not edges.
// The snap -> rdata path crosses domains with no synchronizer (the handshake
// guarantees it's stable); the build needs a max-delay/false-path on it.
//
// Write channel: AW and W are accepted together in one cycle, then B.
// Read channel: one outstanding read.

module lb_axil
    import lb_pkg::*;
#(
    parameter int          CNT_W        = 64,
    parameter logic [31:0] VERSION      = 32'h4C42_0001,   // "LB" v1
    parameter int          SNAP_TIMEOUT = 255
)(
    // --- AXI-Lite (aclk domain) ---
    input  logic        aclk,
    input  logic        arst,            // active high, synchronous to aclk

    input  logic        s_axil_awvalid,
    input  logic [31:0] s_axil_awaddr,
    output logic        s_axil_awready,
    input  logic        s_axil_wvalid,
    input  logic [31:0] s_axil_wdata,
    output logic        s_axil_wready,
    output logic        s_axil_bvalid,
    output logic [1:0]  s_axil_bresp,
    input  logic        s_axil_bready,
    input  logic        s_axil_arvalid,
    input  logic [31:0] s_axil_araddr,
    output logic        s_axil_arready,
    output logic        s_axil_rvalid,
    output logic [31:0] s_axil_rdata,
    output logic [1:0]  s_axil_rresp,
    input  logic        s_axil_rready,

    // --- Table write ports (aclk domain) ---
    output logic                   tbl_wr_en,
    output logic [TABLE_IDX_W-1:0] tbl_wr_addr,
    output logic [BE_IDX_W-1:0]    tbl_wr_data,

    output logic                   be_wr_en,
    output logic [BE_IDX_W-1:0]    be_wr_addr,
    output logic                   be_wr_valid,
    output logic [47:0]            be_wr_mac,
    output logic [31:0]            be_wr_ip,

    // --- Datapath side (clk domain) ---
    input  logic             clk,
    input  logic             rst,        // active high, synchronous to clk
    output logic             enable,
    output logic             cnt_clr,    // 1-cycle pulse
    input  logic [CNT_W-1:0] cnt_pkt,
    input  logic [CNT_W-1:0] cnt_lb,
    input  logic [CNT_W-1:0] cnt_bypass,
    input  logic [CNT_W-1:0] cnt_no_backend,
    input  logic [CNT_W-1:0] cnt_err
);

    localparam logic [1:0] RESP_OKAY   = 2'b00;
    localparam logic [1:0] RESP_SLVERR = 2'b10;

    localparam int NUM_CNT = 5;

    // ===============================================================
    // aclk domain
    // ===============================================================
    logic                   enable_a;
    logic                   clr_tgl_a;
    logic                   snap_req_a;
    logic [TABLE_IDX_W-1:0] tbl_addr;
    logic [31:0]            sh_ip;
    logic [47:0]            sh_mac;

    // snap / snap_ack live in the clk domain (declared here for the read mux)
    logic [NUM_CNT-1:0][63:0] snap;
    logic                     snap_ack_c;
    (* ASYNC_REG = "TRUE" *) logic [1:0] ack_sync_a;
    logic                     snap_done;
    assign snap_done = (ack_sync_a[1] == snap_req_a);

    // ---------------------------------------------------------------
    // Write channel
    // ---------------------------------------------------------------
    logic        wr_go;
    logic [31:0] wa;
    assign wr_go          = s_axil_awvalid & s_axil_wvalid & ~s_axil_bvalid;
    assign s_axil_awready = wr_go;
    assign s_axil_wready  = wr_go;
    assign s_axil_bresp   = RESP_OKAY;
    assign wa             = s_axil_awaddr;

    logic w_be;      // 0x1000-0x1FFF, word aligned
    assign w_be = (wa[31:13] == '0) && wa[12] && (wa[1:0] == 2'b00);

    always_ff @(posedge aclk) begin
        tbl_wr_en <= 1'b0;
        be_wr_en  <= 1'b0;
        if (arst) begin
            s_axil_bvalid <= 1'b0;
            enable_a      <= 1'b0;
            clr_tgl_a     <= 1'b0;
            tbl_addr      <= '0;
            sh_ip         <= '0;
            sh_mac        <= '0;
        end else begin
            if (s_axil_bvalid && s_axil_bready)
                s_axil_bvalid <= 1'b0;

            if (wr_go) begin
                s_axil_bvalid <= 1'b1;

                // CTRL
                if (wa == 32'h0000) begin
                    enable_a <= s_axil_wdata[0];
                    if (s_axil_wdata[1])
                        clr_tgl_a <= ~clr_tgl_a;
                end

                // TABLE_ADDR
                if (wa == 32'h0040)
                    tbl_addr <= s_axil_wdata[TABLE_IDX_W-1:0];

                // TABLE_DATA: commit + auto-increment. Out-of-range writes are
                // ignored and leave TABLE_ADDR where it is.
                if (wa == 32'h0044 && tbl_addr < TABLE_IDX_W'(TABLE_SIZE)) begin
                    tbl_wr_en   <= 1'b1;
                    tbl_wr_addr <= tbl_addr;
                    tbl_wr_data <= s_axil_wdata[BE_IDX_W-1:0];
                    tbl_addr    <= tbl_addr + 1'b1;
                end

                // BACKEND_TABLE: words 0-2 -> shadow, word 3 commits
                if (w_be) begin
                    case (wa[3:2])
                        2'd0: sh_ip         <= s_axil_wdata;
                        2'd1: sh_mac[31:0]  <= s_axil_wdata;
                        2'd2: sh_mac[47:32] <= s_axil_wdata[15:0];
                        2'd3: begin
                            be_wr_en    <= 1'b1;
                            be_wr_addr  <= wa[11:4];
                            be_wr_valid <= s_axil_wdata[0];
                            be_wr_mac   <= sh_mac;
                            be_wr_ip    <= sh_ip;
                        end
                    endcase
                end
            end
        end
    end

    // ---------------------------------------------------------------
    // Read channel
    // ---------------------------------------------------------------
    localparam logic [1:0] R_IDLE = 2'd0;
    localparam logic [1:0] R_SNAP = 2'd1;
    localparam logic [1:0] R_RESP = 2'd2;

    logic [1:0]  rstate;
    logic [31:0] raddr_q;
    logic [7:0]  tmo;
    logic [31:0] ra;          // address being decoded this cycle
    logic [31:0] rd_val;
    logic        ra_cnt;      // ra is a counter word
    logic        ra_cnt_lo;
    logic [2:0]  ra_cnt_i;

    assign s_axil_arready = (rstate == R_IDLE);
    assign ra             = (rstate == R_IDLE) ? s_axil_araddr : raddr_q;

    // Counters at 0x10 + 8*i (LO), +4 (HI), i = 0..4: ra[5:3] = 2..6
    assign ra_cnt    = (ra[31:6] == '0) && (ra[5:3] >= 3'd2) && (ra[5:3] <= 3'd6)
                       && (ra[1:0] == 2'b00);
    assign ra_cnt_lo = ra_cnt && !ra[2];
    assign ra_cnt_i  = ra[5:3] - 3'd2;

    logic [63:0] snap_sel;
    assign snap_sel = snap[ra_cnt_i];

    always_comb begin
        rd_val = '0;
        if (ra == 32'h0000)
            rd_val = {31'b0, enable_a};
        else if (ra == 32'h0004)
            rd_val = VERSION;
        else if (ra == 32'h0040)
            rd_val = 32'(tbl_addr);
        else if (ra_cnt)
            rd_val = ra[2] ? snap_sel[63:32] : snap_sel[31:0];
    end

    always_ff @(posedge aclk) begin
        if (arst) begin
            rstate        <= R_IDLE;
            s_axil_rvalid <= 1'b0;
            s_axil_rdata  <= '0;
            s_axil_rresp  <= RESP_OKAY;
            snap_req_a    <= 1'b0;
            raddr_q       <= '0;
            tmo           <= '0;
        end else begin
            case (rstate)
                R_IDLE: if (s_axil_arvalid) begin
                    raddr_q <= s_axil_araddr;
                    if (ra_cnt_lo) begin
                        snap_req_a <= ~snap_req_a;
                        tmo        <= '0;
                        rstate     <= R_SNAP;
                    end else begin
                        s_axil_rdata  <= rd_val;
                        s_axil_rresp  <= RESP_OKAY;
                        s_axil_rvalid <= 1'b1;
                        rstate        <= R_RESP;
                    end
                end

                R_SNAP: begin
                    tmo <= tmo + 1'b1;
                    if (snap_done) begin
                        s_axil_rdata  <= rd_val;
                        s_axil_rresp  <= RESP_OKAY;
                        s_axil_rvalid <= 1'b1;
                        rstate        <= R_RESP;
                    end else if (tmo == 8'(SNAP_TIMEOUT)) begin
                        s_axil_rdata  <= '0;
                        s_axil_rresp  <= RESP_SLVERR;
                        s_axil_rvalid <= 1'b1;
                        rstate        <= R_RESP;
                    end
                end

                default: if (s_axil_rready) begin   // R_RESP
                    s_axil_rvalid <= 1'b0;
                    rstate        <= R_IDLE;
                end
            endcase
        end
    end

    // snap_ack back into aclk
    always_ff @(posedge aclk) begin
        if (arst) ack_sync_a <= '0;
        else      ack_sync_a <= {ack_sync_a[0], snap_ack_c};
    end

    // ===============================================================
    // clk domain
    // ===============================================================
    (* ASYNC_REG = "TRUE" *) logic [1:0] en_sync;
    (* ASYNC_REG = "TRUE" *) logic [1:0] clr_sync;
    (* ASYNC_REG = "TRUE" *) logic [1:0] req_sync;
    logic clr_prev;

    always_ff @(posedge clk) begin
        if (rst) begin
            en_sync    <= '0;
            clr_sync   <= '0;
            clr_prev   <= 1'b0;
            req_sync   <= '0;
            snap_ack_c <= 1'b0;
            cnt_clr    <= 1'b0;
        end else begin
            en_sync  <= {en_sync[0],  enable_a};
            clr_sync <= {clr_sync[0], clr_tgl_a};
            clr_prev <= clr_sync[1];
            cnt_clr  <= clr_sync[1] ^ clr_prev;
            req_sync <= {req_sync[0], snap_req_a};

            if (req_sync[1] != snap_ack_c) begin
                snap[0]    <= 64'(cnt_pkt);
                snap[1]    <= 64'(cnt_lb);
                snap[2]    <= 64'(cnt_bypass);
                snap[3]    <= 64'(cnt_no_backend);
                snap[4]    <= 64'(cnt_err);
                snap_ack_c <= req_sync[1];
            end
        end
    end

    assign enable = en_sync[1];

endmodule
