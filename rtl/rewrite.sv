// rewrite.sv — Stage 5: header rewrite + incremental checksum update (2 cycles)
//
// On the first beat of an LB packet whose backend is active, replaces:
//   - dst MAC   (bytes 0-5)          <- new_dst_mac
//   - dst IP    (bytes 30-33 / 34-37) <- new_dst_ip
//   - IP header checksum             (incremental, RFC 1624 eqn 3)
//   - TCP/UDP checksum               (same delta: the pseudo-header has dst IP)
//       TCP at bytes 50 / 54, UDP at bytes 40 / 44 (no VLAN / VLAN)
//       UDP: old checksum 0 stays 0 (disabled); computed 0 is sent as 0xFFFF
// Offsets assume IHL = 5 (the parser rejects IP options).
// All other beats and all other packets pass through unchanged.
//
// rewrite = parsed_valid & is_lb_packet & be_valid

module rewrite
    import lb_pkg::*;
(
    input  logic         clk,
    input  logic         rst,

    // --- AXI-Stream slave (from lookup) ---
    input  logic [511:0] s_axis_tdata,
    input  logic [63:0]  s_axis_tkeep,
    input  logic         s_axis_tvalid,
    input  logic         s_axis_tlast,
    input  logic         s_axis_tuser_err,
    output logic         s_axis_tready,
    input  lb_meta_t     s_meta,

    // --- AXI-Stream master (to pipeline output) ---
    output logic [511:0] m_axis_tdata,
    output logic [63:0]  m_axis_tkeep,
    output logic         m_axis_tvalid,
    output logic         m_axis_tlast,
    output logic         m_axis_tuser_err,
    input  logic         m_axis_tready,
    output lb_meta_t     m_meta,
    output logic         m_rewritten   // first beat was rewritten (incl. be_valid)
);

    // Two register stages, stalled together (global advance):
    //   S1  partial checksum sums + register the beat
    //   S2  final add, field insertion, output register
    // One add per stage at most two deep: the single-stage version
    // (4 chained end-around adds + insert mux) missed 322 MHz by 1.5 ns.
    logic advance;
    assign advance       = m_axis_tready | ~m_axis_tvalid;
    assign s_axis_tready = advance;

    // ---------------------------------------------------------------
    // Helpers
    // ---------------------------------------------------------------
    function automatic logic [15:0] oc_add(input logic [15:0] a, input logic [15:0] b);
        logic [16:0] s;
        s = a + b;
        return s[15:0] + s[16];
    endfunction

    function automatic logic [511:0] put_half(input logic [511:0] d, input int n,
                                              input logic [15:0] v);
        logic [511:0] r;
        r = d;
        r[8*n     +: 8] = v[15:8];
        r[8*(n+1) +: 8] = v[7:0];
        return r;
    endfunction

    function automatic logic [511:0] put_word(input logic [511:0] d, input int n,
                                              input logic [31:0] v);
        return put_half(put_half(d, n, v[31:16]), n + 2, v[15:0]);
    endfunction

    function automatic logic [511:0] put_mac(input logic [511:0] d,
                                             input logic [47:0] v);
        return put_half(put_word(d, 0, v[47:16]), 4, v[15:0]);
    endfunction

    // ---------------------------------------------------------------
    // S1: RFC 1624 eqn 3, HC' = ~(~HC + ~m + m'), split by associativity:
    //   o_ip = ~HC_ip + ~old_hi + ~old_lo     o_l4 = same with HC_l4
    //   n    =  new_hi + new_lo
    // ---------------------------------------------------------------
    logic [15:0] old_sum;
    assign old_sum = oc_add(~s_meta.old_dst_ip[31:16], ~s_meta.old_dst_ip[15:0]);

    logic         s1_valid, s1_last, s1_err, s1_rw, s1_tcp;
    logic [511:0] s1_data;
    logic [63:0]  s1_keep;
    lb_meta_t     s1_meta;
    logic [15:0]  s1_o_ip, s1_o_l4, s1_n;

    always_ff @(posedge clk) begin
        if (rst) begin
            s1_valid <= 1'b0;
        end else if (advance) begin
            s1_valid <= s_axis_tvalid;
        end
    end

    always_ff @(posedge clk) begin
        if (advance) begin
            s1_data <= s_axis_tdata;
            s1_keep <= s_axis_tkeep;
            s1_last <= s_axis_tlast;
            s1_err  <= s_axis_tuser_err;
            s1_meta <= s_meta;
            s1_rw   <= s_meta.parsed_valid & s_meta.is_lb_packet & s_meta.be_valid;
            s1_tcp  <= (s_meta.protocol == 8'd6);  // else UDP: is_lb_packet guarantees one of the two
            s1_o_ip <= oc_add(~s_meta.old_ip_checksum, old_sum);
            s1_o_l4 <= oc_add(~s_meta.old_l4_checksum, old_sum);
            s1_n    <= oc_add(s_meta.new_dst_ip[31:16], s_meta.new_dst_ip[15:0]);
        end
    end

    // ---------------------------------------------------------------
    // S2: final add + insertion
    // ---------------------------------------------------------------
    logic [15:0] new_ip_ck;
    logic [15:0] l4_ck_raw;
    logic [15:0] new_l4_ck;

    assign new_ip_ck = ~oc_add(s1_o_ip, s1_n);
    assign l4_ck_raw = ~oc_add(s1_o_l4, s1_n);

    always_comb begin
        new_l4_ck = l4_ck_raw;
        if (!s1_tcp) begin
            if (s1_meta.old_l4_checksum == 16'h0000)
                new_l4_ck = 16'h0000;
            else if (l4_ck_raw == 16'h0000)
                new_l4_ck = 16'hFFFF;
        end
    end

    logic [511:0] tdata_new;

    always_comb begin
        tdata_new = s1_data;
        if (s1_rw) begin
            tdata_new = put_mac(tdata_new, s1_meta.new_dst_mac);
            if (s1_meta.is_vlan) begin
                tdata_new = put_half(tdata_new, 28, new_ip_ck);
                tdata_new = put_word(tdata_new, 34, s1_meta.new_dst_ip);
                if (s1_tcp) tdata_new = put_half(tdata_new, 54, new_l4_ck);
                else        tdata_new = put_half(tdata_new, 44, new_l4_ck);
            end else begin
                tdata_new = put_half(tdata_new, 24, new_ip_ck);
                tdata_new = put_word(tdata_new, 30, s1_meta.new_dst_ip);
                if (s1_tcp) tdata_new = put_half(tdata_new, 50, new_l4_ck);
                else        tdata_new = put_half(tdata_new, 40, new_l4_ck);
            end
        end
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            m_axis_tvalid    <= 1'b0;
            m_axis_tlast     <= 1'b0;
            m_axis_tuser_err <= 1'b0;
            m_rewritten      <= 1'b0;
        end else if (advance) begin
            m_axis_tvalid    <= s1_valid;
            m_axis_tlast     <= s1_last;
            m_axis_tuser_err <= s1_err;
            m_rewritten      <= s1_rw;
        end
    end

    always_ff @(posedge clk) begin
        if (advance) begin
            m_axis_tdata <= tdata_new;
            m_axis_tkeep <= s1_keep;
            m_meta       <= s1_meta;
        end
    end

endmodule
