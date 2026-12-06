// lookup.sv — Stages 3-4: Maglev table + backend config table
//
// Maps the table index from hash to a backend, then fetches that backend's
// {valid, mac, ip}. Results go into m_meta; everything else passes through.
//
//   table_idx --> Maglev table  --> backend_idx --> backend table --> {valid, mac, ip}
//                 2 cycles                          1 cycle
//                 (BRAM read + output reg)          (BRAM read)
//
// Total latency is 3 cycles. 
//
// Every beat gets a lookup, including non-LB packets and non-first beats.
// Rewrite only uses the result when is_lb_packet and be_valid are set.
//
// Maglev entry 65536 is kept in its own register (maglev_last), so the BRAM
// stays 65536 deep (a power of 2). Bit 16 of the index selects it.
//
// Clocking: both tables are written on cfg_clk and read on clk (dual-clock
// BRAM). maglev_last is a plain register read across that crossing with no
// synchronizer. It only changes while the host repopulates the table, and with
// a single-buffered table lookups are already unreliable during that time.

module lookup
    import lb_pkg::*;
(
    input  logic         clk,
    input  logic         rst,

    // --- AXI-Stream slave (from hash) ---
    input  logic [511:0] s_axis_tdata,
    input  logic [63:0]  s_axis_tkeep,
    input  logic         s_axis_tvalid,
    input  logic         s_axis_tlast,
    input  logic         s_axis_tuser_err,
    output logic         s_axis_tready,
    input  lb_meta_t     s_meta,

    // --- AXI-Stream master (to rewrite) ---
    output logic [511:0] m_axis_tdata,
    output logic [63:0]  m_axis_tkeep,
    output logic         m_axis_tvalid,
    output logic         m_axis_tlast,
    output logic         m_axis_tuser_err,
    input  logic         m_axis_tready,
    output lb_meta_t     m_meta,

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

    localparam int LATENCY = 3;

    logic advance;
    assign advance       = m_axis_tready | ~m_axis_tvalid;
    assign s_axis_tready = advance;

    // ---------------------------------------------------------------
    // Beat + metadata delay line (3 stages)
    // ---------------------------------------------------------------
    typedef struct packed {
        logic [511:0] tdata;
        logic [63:0]  tkeep;
        logic         tlast;
        logic         tuser_err;
        lb_meta_t     meta;
    } beat_t;

    beat_t s_beat;
    assign s_beat = {s_axis_tdata, s_axis_tkeep, s_axis_tlast, s_axis_tuser_err, s_meta};

    // Packed array: Icarus 12 crashes on member selects of an unpacked
    // array of structs
    beat_t [LATENCY-1:0] beat;
    logic  [LATENCY-1:0] vld;

    always_ff @(posedge clk) begin
        if (rst)
            vld <= '0;
        else if (advance)
            vld <= {vld[LATENCY-2:0], s_axis_tvalid};
    end

    // tdata/tkeep/meta intentionally not reset, same as parser and hash
    always_ff @(posedge clk) begin
        if (advance) begin
            beat[0] <= s_beat;
            for (int i = 0; i < LATENCY - 1; i++)
                beat[i+1] <= beat[i];
        end
    end

    // ---------------------------------------------------------------
    // Maglev table (cycles 1-2)
    // ---------------------------------------------------------------
    // cascade_height 4: the default mapping (2 x 8-high cascades of 8Kx4,
    // 7 CASDOUT hops, ~2.8 ns clk->out, output reg not merged) missed
    // 322 MHz by 0.24 ns in OOC. With the limit Vivado uses 4 x 4-high
    // cascades of 16Kx2 (one per 2 output bits, no mux), and maglev_q merges
    // into the last BRAM's output register (DOB_REG=1).
    (* ram_style = "block", cascade_height = 4 *)
    logic [BE_IDX_W-1:0] maglev_mem [65536];
    logic [BE_IDX_W-1:0] maglev_last;          // entry 65536

    initial begin
        for (int i = 0; i < 65536; i++) maglev_mem[i] = '0;
        maglev_last = '0;
    end

    // Addresses above 65536 are ignored
    always_ff @(posedge cfg_clk) begin
        if (tbl_wr_en) begin
            if (tbl_wr_addr == 17'd65536)
                maglev_last <= tbl_wr_data;
            else if (!tbl_wr_addr[16])
                maglev_mem[tbl_wr_addr[15:0]] <= tbl_wr_data;
        end
    end

    logic [BE_IDX_W-1:0] maglev_rd, maglev_q;
    logic                sel_last1, sel_last2;

    always_ff @(posedge clk) begin
        if (advance) begin
            maglev_rd <= maglev_mem[s_meta.table_idx[15:0]];
            maglev_q  <= maglev_rd;
        end
    end

    // Bit 16 of the index selects maglev_last; delayed to match maglev_q
    always_ff @(posedge clk) begin
        if (advance) begin
            sel_last1 <= s_meta.table_idx[16];
            sel_last2 <= sel_last1;
        end
    end

    logic [BE_IDX_W-1:0] backend_idx;
    assign backend_idx = sel_last2 ? maglev_last : maglev_q;

    // ---------------------------------------------------------------
    // Backend table (cycle 3)
    // ---------------------------------------------------------------
    localparam int BE_W = 1 + 48 + 32;

    logic [BE_W-1:0] be_mem [2**BE_IDX_W];

    initial begin
        for (int i = 0; i < 2**BE_IDX_W; i++) be_mem[i] = '0;
    end

    always_ff @(posedge cfg_clk) begin
        if (be_wr_en)
            be_mem[be_wr_addr] <= {be_wr_valid, be_wr_mac, be_wr_ip};
    end

    logic [BE_W-1:0]     be_rd;
    logic [BE_IDX_W-1:0] backend_idx_q;

    always_ff @(posedge clk) begin
        if (advance) begin
            be_rd         <= be_mem[backend_idx];
            backend_idx_q <= backend_idx;
        end
    end

    // ---------------------------------------------------------------
    // Outputs
    // ---------------------------------------------------------------
    assign m_axis_tvalid    = vld[LATENCY-1];
    assign m_axis_tdata     = beat[LATENCY-1].tdata;
    assign m_axis_tkeep     = beat[LATENCY-1].tkeep;
    assign m_axis_tlast     = beat[LATENCY-1].tlast;
    assign m_axis_tuser_err = beat[LATENCY-1].tuser_err;

    always_comb begin
        m_meta             = beat[LATENCY-1].meta;
        m_meta.backend_idx = backend_idx_q;
        m_meta.be_valid    = be_rd[80];
        m_meta.new_dst_mac = be_rd[79:32];
        m_meta.new_dst_ip  = be_rd[31:0];
    end

endmodule
