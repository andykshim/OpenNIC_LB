# L4 Load Balancer on OpenNIC — Architecture Document

## 1. Project Summary

FPGA-accelerated L4 load balancer using Maglev-style consistent hashing,
implemented as a plugin for the AMD OpenNIC shell targeting the Alveo U55C (xcu55c-fsvh2892-2L-e, shell board `au55c`).
The plugin sits in the **322 MHz box** (closest to CMAC) and processes
packets at 100 Gbps line rate on a 512-bit AXI-Stream datapath.

**Project scope (MVP, decided 2026-12-04).** No live hardware. The deliverable is:
1. RTL verified in simulation (cocotb + Icarus), stage by stage and end to end
2. The plugin integrated in the OpenNIC shell and taken through a Vivado build
   with timing met at 322 MHz (§11, §12)
3. Performance numbers: cycle counts from the simulations, converted to ns,
   Mpps and Gbps at the clock achieved in the build (§13)

The plugin is placed one-way on the TX path (host -> LB -> wire, §12). What it
would take to turn this into a fully working load balancer is in §16.

## 2. Forwarding Mode: DNAT (Destination NAT)

The load balancer rewrites:
- **Destination MAC** → backend server's MAC
- **Destination IP** → backend server's real IP (from VIP)
- **IP header checksum** → incremental update (RFC 1624)
- **TCP/UDP checksum** → incremental update (pseudo-header includes dst IP)

Return traffic must transit the LB for reverse NAT (src IP: backend → VIP).
This is more complex than DSR-via-MAC but demonstrates real header manipulation
and checksum computation — the interesting part for a hardware project.
The return path is out of scope: in simulation it never shows up, since no real
TCP connection is run. Options for closing it are in §16.

**No connection tracking.** Every packet is independently hashed via the Maglev table.
The table's minimal-disruption property means most flows survive backend changes.
This keeps the design simple and fully pipelined with no stalls.

## 3. Datapath Pipeline

All processing happens on the **first 512-bit beat** of each packet.
Subsequent beats pass through unmodified (store-and-forward not required).

```
           Beat 0 (first 64 bytes of packet)
               |
               v
    +-------------------------+
    | Stage 1: PARSE          |  1 cycle
    | Extract 5-tuple from    |
    | fixed offsets in 512b   |
    | word. Detect VLAN tag.  |
    +-------------------------+
               |
               v
    +-------------------------+
    | Stage 2: HASH           |  1 cycle
    | CRC32 over 5-tuple      |
    | (104 bits). Parallel    |
    | XOR tree, then reduce   |
    | mod 65537 to 17-bit idx |
    +-------------------------+
               |
               v
    +-------------------------+       +---------------------+
    | Stage 3: LOOKUP         |  2c   | Maglev Table BRAM   |
    | table_idx → BRAM addr   |<----->| 65,537 x 8b         |
    | Read backend_index      |       | ~18 BRAMs (36Kb ea) |
    +-------------------------+       +---------------------+
               |
               v
    +-------------------------+       +---------------------+
    | Stage 4: BACKEND INFO   |  1c   | Backend Config BRAM |
    | backend_index → BRAM    |<----->| 256 x 81b           |
    | Read {dst_mac, dst_ip}  |       | ~3 BRAMs (36Kb ea)  |
    +-------------------------+       +---------------------+
               |
               v
    +-------------------------+
    | Stage 5: REWRITE        |  2 cycles
    | Replace dst MAC (6B)    |
    | Replace dst IP (4B)     |
    | Incremental IP checksum |
    | Incremental TCP/UDP cks |
    +-------------------------+
               |
               v
           Modified beat 0 + remaining beats
```

**Total pipeline latency: 7 cycles = 21.7 ns at 322 MHz** (rewrite split into 2 stages for timing, see §11)

Every stage registers the beat and its metadata together (`lb_meta_t`), so all
beats move through the same 6 stages and stay aligned. No separate alignment
FIFO is needed. Full throughput: one beat per cycle (measured in `sim/pipeline`).

## 4. Packet Format (first 512-bit beat)

Byte positions in tdata (network byte order, byte 0 = tdata[7:0]):

```
Byte offset   Field                   Bits in tdata
-----------   -----                   -------------
 0 -  5       Dst MAC (6B)            [47:0]
 6 - 11       Src MAC (6B)            [95:48]
12 - 13       EtherType (2B)          [111:96]       = 0x0800 (IPv4)
--- IPv4 header (assuming no VLAN tag) ---
14            Version + IHL           [119:112]      = 0x45 (no options)
15            DSCP/ECN                [127:120]
16 - 17       Total Length            [143:128]
18 - 19       Identification          [159:144]
20 - 21       Flags + Frag Offset     [175:160]
22            TTL                     [183:176]
23            Protocol                [191:184]      6=TCP, 17=UDP
24 - 25       Header Checksum         [207:192]
26 - 29       Src IP (4B)             [239:208]
30 - 33       Dst IP (4B)             [271:240]
--- TCP/UDP header ---
34 - 35       Src Port (2B)           [287:272]
36 - 37       Dst Port (2B)           [303:288]
```

With 802.1Q VLAN tag (4 bytes inserted at offset 12):
- EtherType shifts to offset 16
- All IP/TCP offsets shift by +4
- Still fits in first 64-byte beat (54+4 = 58 bytes)

The parser checks EtherType and IHL to determine offsets.

**IHL (Internet Header Length)**: A 4-bit field in the IPv4 header (low nibble of byte 14)
that specifies the header length in 4-byte words. `IHL=5` means 20 bytes (the standard
minimum, no options). `IHL>5` means variable-length IP options are present, which shifts
the start of the TCP/UDP header to an unpredictable offset. IP options are rare in
real traffic. Rather than implementing a variable-offset mux to handle them, the parser
checks `IHL==5` and treats any packet with `IHL!=5` as "not ours" — passing it through
the pipeline unmodified. This is the same approach used by production load balancers.

## 5. 5-Tuple and Hash

**5-tuple** (104 bits total):
- Source IP:      32 bits (bytes 26-29)
- Destination IP: 32 bits (bytes 30-33)
- Source Port:    16 bits (bytes 34-35)
- Destination Port: 16 bits (bytes 36-37)
- Protocol:       8 bits (byte 23)

**Hash function**: standard CRC-32 (IEEE 802.3, reflected, same as Python's
`zlib.crc32`) over the 13 bytes of the 5-tuple, in the order src IP, dst IP,
src port, dst port, protocol, each field in network byte order. Fully unrolled
parallel XOR tree: each output bit XORs up to 55 input bits (~3 LUT6 levels).

**Table index**: `crc % 65537`, computed exactly. 65537 is the Fermat prime
2^16 + 1, so 2^16 ≡ -1 (mod 65537). With `crc = hi * 2^16 + lo`:

```
crc ≡ lo - hi (mod 65537)
```

`lo - hi` is in [-65535, 65535], so one conditional add of 65537 gives the
remainder. This needs one subtractor and one adder, no multiplier.

The index is 17 bits wide with range 0-65536. Index 65536 is reachable
(e.g. lo = 0, hi = 1), so the table must really be 65,537 entries deep.

Every packet gets an index, including non-LB packets. Rewrite ignores the index
when `is_lb_packet` is low.

## 6. Maglev Lookup Table

- **Size**: 65537 entries x 8 bits = ~64 KB (supports up to 256 backends)
- **Storage**: ~18 BRAMs (36Kb each, configured as 32Kx1 or similar)
- **Population**: Done by host software via AXI-Lite writes. The permutation-based
  algorithm runs on the CPU and writes the completed table into BRAM.
- **Read**: Single-cycle BRAM read on the data path. Read-only during normal operation.
- **Update**: Single-buffered. The host rewrites entries in place while traffic
  flows, so packets hashed to an entry being rewritten may go to the old or the
  new backend during repopulation. Double buffering is out of scope (§14).

## 7. Backend Configuration Table

A small table holding per-backend information:

| Field       | Width  | Description              |
|-------------|--------|--------------------------|
| dst_mac     | 48 bits| Backend's MAC address    |
| dst_ip      | 32 bits| Backend's real IP        |
| valid       | 1 bit  | Backend is active        |

- **Size**: 256 entries x 81 bits ≈ 3 BRAMs
- **Population**: Via AXI-Lite from host
- **Read**: Single-cycle BRAM read, indexed by backend_index from Maglev table

## 8. Incremental Checksum Update

When dst_ip changes, both IP and TCP/UDP checksums must be updated.

**IP header checksum** (RFC 1624):
```
new_checksum = ~(~old_checksum + ~old_dst_ip[31:16] + new_dst_ip[31:16]
                              + ~old_dst_ip[15:0]  + new_dst_ip[15:0])
```
All arithmetic is ones'-complement (16-bit with end-around carry).
2-3 adder stages, easily single-cycle at 322 MHz.

**TCP/UDP checksum**: Same incremental update — the pseudo-header includes dst_ip,
so the delta is identical. Apply the same correction to the TCP/UDP checksum field.

## 9. AXI-Lite Register Map

Base address: BAR2 + 0x200000 (Box1 @ 322 MHz, 1 MB window; 0x100000 is the
250 MHz box). Offsets below are relative to the box: the shell's address map
subtracts the base. AXI-Lite clock is the shell's `axil_aclk` (125 MHz),
32-bit address and data, no write strobes (the shell ties wstrb to 4'hF).

| Offset        | Register          | R/W | Description                                   |
|---------------|-------------------|-----|-----------------------------------------------|
| 0x0000        | CTRL              | RW  | [0] enable, [1] cnt_clr (self-clearing), [31:2] reserved |
| 0x0004        | VERSION           | RO  | Design ID / version constant                  |
| 0x0010/0x0014 | CNT_PKT LO/HI     | RO  | Packets without tuser_err (= LB + BYPASS + NO_BACKEND) |
| 0x0018/0x001C | CNT_LB LO/HI      | RO  | Packets rewritten                             |
| 0x0020/0x0024 | CNT_BYPASS LO/HI  | RO  | Not an LB packet, or enable = 0               |
| 0x0028/0x002C | CNT_NO_BACKEND LO/HI | RO | LB packet, backend entry not valid          |
| 0x0030/0x0034 | CNT_ERR LO/HI     | RO  | Packets with tuser_err (counted only here)    |
| 0x0040        | TABLE_ADDR        | RW  | Maglev index, 17 bits (0-65536); auto-increments |
| 0x0044        | TABLE_DATA        | WO  | [7:0] backend index; each write commits one entry |
| 0x1000-0x1FFF | BACKEND_TABLE     | WO  | 256 entries x 16 B stride, see below          |

Unmapped offsets read 0; writes to them are ignored.

**Counters.** Counted in the 322 MHz domain at tlast (see `lb_pipeline.sv`). Nothing
is dropped yet, so there is no drop counter. A 64-bit value can't cross clock
domains through a 2-flop synchronizer, so reads use a snapshot:
- reading any counter's LO word snapshots all five counters at once (req/ack
  toggle handshake into the clk domain) and returns that counter's low half
- reading HI returns the high half from the latest snapshot, so LO then HI
  gives one consistent 64-bit value, and the five HI words after one LO read
  all come from the same instant
- software always reads LO then HI
- if the clk domain doesn't answer (cmac_clk stopped or held in reset), the LO
  read returns SLVERR after 255 axil_aclk cycles instead of hanging the host
- the snapshot register crosses into axil_aclk with no synchronizer (the
  handshake keeps it stable); the build needs a false path / max delay on it

VERSION reads 0x4C420001 ("LB", v1). Implemented in `rtl/lb_axil.sv`.

**Maglev table.** Write TABLE_ADDR once, then write TABLE_DATA repeatedly: each
write commits `table[TABLE_ADDR] = data` and increments TABLE_ADDR. A full
repopulation is 1 + 65537 writes. Addresses above 65536 are ignored.

**Backend table.** Entry n is at `0x1000 + 16*n`:

| Word | Offset | Bits    | Field                    |
|------|--------|---------|--------------------------|
| 0    | +0x0   | [31:0]  | dst_ip                   |
| 1    | +0x4   | [31:0]  | dst_mac[31:0]            |
| 2    | +0x8   | [15:0]  | dst_mac[47:32]           |
| 3    | +0xC   | [0]     | valid; **write commits** |

Decode: bit 12 selects the table, [11:4] = entry, [3:2] = word. Words 0-2 go to
a shadow register in the slave. The write to word 3 writes the whole 81-bit
entry to the BRAM in one cycle, so live traffic never sees a half-updated entry
(e.g. new MAC + old IP). Exception: a datapath read of the same entry in the
same instant as the write (cfg_clk vs clk collision) can return bad data for
that one packet, the same kind of glitch as rewriting the single-buffered
Maglev table (§6).

Software writes words 0, 1, 2, then 3. To disable a backend, writing word 3 alone with valid = 0 is enough: it commits whatever is
in the shadow, but MAC/IP are unused while valid = 0. Re-enabling needs all
four words.

**Write-only tables.** Both tables are read only by the datapath (on clk). Reading
them back would need a second BRAM read port on cfg_clk or a copy in the slave.
Not needed for the MVP; software keeps its own copy.

## 10. Resource Estimate

| Resource     | Estimate      | xcu55c total | % of device |
|--------------|---------------|--------------|-------------|
| LUTs         | 10,000-25,000 | 1,303,680    | ~1-2%       |
| FFs          | 15,000-25,000 | 2,607,360    | <1%         |
| BRAM (36Kb)  | ~20-24        | 2,016        | ~1%         |
| URAM         | 0             | 960          | 0%          |
| DSP          | 0-2           | 9,024        | ~0%         |

Stock shell (`au55c`, 1 port, Vivado 2024.1, post-place): 96,956 LUTs (7.4%),
135,940 FFs (5.2%), 143.5 BRAM tiles (7.1%), 10 URAM, 4 DSP.
**The design fits trivially. No resource concerns.**

## 11. Timing Feasibility

- Clock period at 322 MHz: **3.1 ns**
- Deepest combinational path: hash stage, CRC32 XOR tree (~3 LUT levels) followed
  by the mod 65537 subtract, conditional add and mux, all in one cycle
- BRAM natively supports 600+ MHz on UltraScale+
- Incremental checksum: 2-3 adder stages on 16-bit values. **First plugin build: this
  missed by 1.5 ns** (be_rd -> 4 chained end-around adds -> insert mux in one cycle).
  Fixed by splitting rewrite: S1 = partial sums (old terms, new terms), S2 = final add +
  insert. +1 cycle.
- **Verdict: not yet confirmed.** The hash stage has not been through synthesis.
  If it misses 322 MHz, register the CRC and do the reduction in a second cycle
  (+1 cycle of latency).
- Also watch the `tready` chain: ready travels combinationally from the CMAC
  TX side back through every stage (diary 2026-11-01, item 6). Fix if needed
  with an `axis_skid` at the failing boundary.
- **Plan:** confirmed by the Vivado build of the full shell + plugin (§12). The
  stock shell is built first on Vivado 2024.1, since the shell may not
  officially support that version. Report WNS and the worst paths.

**Stock shell baseline** (`au55c`, 1 port, 2024.1, default implementation strategy):

| Clock | Freq | Setup WNS | Hold WHS |
|-------|------|-----------|----------|
| `cmac_clk` (txoutclk_out[0], LB runs here) | 322.27 MHz | +0.184 ns | +0.010 ns |
| `axis_aclk` (250 MHz box, QDMA) | 250 MHz | +0.078 ns | +0.004 ns |
| `axil_aclk` (clk_out1_qdma_subsystem_clk_div) | 125 MHz | +0.249 ns | **-0.039 ns** (1 endpoint) |
| Whole design | | +0.022 ns | -0.039 ns |

- Setup is met everywhere. `cmac_clk` has only 0.184 ns of margin in the stock shell.
- The one hold violation is inside the encrypted CMAC IP (AXI-Lite stats
  register to register, 0 logic levels), not in user logic. It is already in
  the stock shell, so it is reported as a pre-existing baseline issue.
- `write_bitstream` refuses: `cmac_usplus` has no full license (synthesis and
  implementation are allowed without it). No impact: no hardware in scope.
- Run times (2 threads): IP generation ~2 h, synthesis 8 min, place 43 min, route 32 min.
- Methodology report: 5 clock-definition critical warnings, all from the shell's
  constraints/IP, none on `cmac_clk`. The 125 MHz `axil_aclk` (QDMA clk_div MMCM)
  and the 50 MHz CMS clock are created as new primary clocks on IP-internal pins
  (TIMING-3/4/27). Because of that, `axis_aclk` and `axil_aclk` are timed together
  without a common primary clock (TIMING-6, "could fail in hardware"). Plus one
  scoped clock-group constraint inside the PCIe IP (TIMING-54).
- So the baseline is **not fully timing-clean**. Claims for the report are
  scoped: our logic and `cmac_clk` meet timing, and the plugin adds no new
  violations. The shell's own issues are listed as known baseline issues.
- Other critical warnings are harmless for the build: `dbg_hub` constraints with
  no ILA in the design (general.xdc:32-33), and sysmon IOSTANDARD on a pin
  (affects board I/O, not timing). DRC: warnings only.

## 12. Shell Integration and File Structure

**Placement: TX path, one-way.** Per CMAC port the 322 MHz box has a TX path
(`s_axis_adap_tx_322mhz` -> `m_axis_cmac_tx`, with tready) and an RX path
(`s_axis_cmac_rx` -> `m_axis_adap_rx_322mhz`, no tready). The LB pipeline goes on
port 0's TX path; port 0 RX and any other port are plain passthrough (as in
the shell's p2p plugin).

- TX has backpressure, so `lb_pipeline` drops in unchanged: no FIFO, split or merge.
- CMAC TX needs gap-free packets. The packet adapter already delivers them, and
  the pipeline never inserts a bubble mid-packet (it holds tvalid while stalled).
- The timing result carries over to a real (hairpin) deployment: the pipeline
  runs on `cmac_clk` in the 322 MHz box either way; a hairpin adds a FIFO and an
  arbiter around it without changing its internal paths.
- Clocks: datapath = `cmac_clk[0]`, `cfg_clk` = `axil_aclk` (125 MHz).
- Resets: the shell's `generic_reset` gives active-low resets per clock domain
  (synchronized, with a `mod_rstn` / `mod_rst_done` handshake); inverted to the
  active-high `rst` the RTL uses. `generic_reset` uses XPM primitives, so the
  box-level bench uses a stand-in.
- Shell plugin mechanism: `box_322mhz.sv` includes `box_322mhz_address_map_inst.vh`
  and `user_plugin_322mhz_inst.vh` from the plugin directory, and the build runs
  `build_box_322mhz.tcl`. We keep the shell's crossbar layout (it's Xilinx IP
  configured from `box_322mhz_axi_crossbar.tcl`): M00 = `lb_axil` at
  0x0000-0x1FFF (13-bit window), M01 = the shell's dummy register sink at
  0x2000-0x2FFF. Other box offsets get DECERR.
- Port 0 TX is wrapped in two shell register slices ("full" mode, tready
  registered too): adap_tx -> slice -> `lb_pipeline` -> slice -> cmac_tx.
  Plugin latency is 1 + 7 + 1 = **9 cycles (27.9 ns)**.
- CDC constraints: the shell's `timing.xdc` covers `axis_aclk` <-> `cmac_clk`
  but not `axil_aclk` <-> `cmac_clk`. `plugin/l4_lb/l4_lb.xdc` adds a
  datapath-only max delay (3.103 ns) both ways, read by `build_box_322mhz.tcl`
  (implementation only).
- Build with the plugin: `-user_plugin X:/plugin/l4_lb`. `build_box_322mhz.tcl`
  reads our RTL from `../../rtl`, so the Windows build tree mirrors the repo
  (`scripts/sync_to_windows.sh`).

Shell source: `open-nic/open-nic-shell` (commit 940907f).

```
rtl/
  lb_pkg.sv                  # Shared params + lb_meta_t metadata bundle
  parser.sv                  # Stage 1: 5-tuple extraction
  hash.sv                    # Stage 2: CRC32 + mod 65537
  lookup.sv                  # Stages 3-4: Maglev table + backend table reads
  rewrite.sv                 # Stage 5: header rewrite + checksum
  lb_pipeline.sv             # Connects the stages, enable gate, counters
  lb_axil.sv                 # AXI-Lite slave (§9) + all CDC
plugin/l4_lb/                # shell plugin
  box_322mhz/                # crossbar config, address map, instance includes
  l4_lb_322mhz.sv            # top: generic_reset, register slices, slave, pipeline
  build_box_322mhz.tcl       # reads ../../rtl + l4_lb.xdc
  l4_lb.xdc                  # axil_aclk <-> cmac_clk max delay
scripts/sync_to_windows.sh   # copy shell + plugin + rtl to the Windows build drive
sim/
  common/                    # pktgen, lb_model (reference model), onic_axis
  parser/ hash/ lookup/ rewrite/ pipeline/   # one cocotb bench per stage + top
  axil/                      # lb_axil bench
  wrapper/                   # plugin smoke bench (generic_reset stand-in)
```

## 13. Verification Plan (high level)

Cocotb testbench with AXI-Stream bus functional models:
- **Basic**: single IPv4/TCP packet, verify correct backend selection and header rewrite
- **Burst**: back-to-back minimum-size packets (64B) at line rate
- **Backpressure**: deassert tready mid-packet, verify no data corruption
- **Table miss**: packet to non-IPv4 EtherType, verify passthrough or drop
- **VLAN**: tagged packet, verify parser handles +4 byte offset
- **Checksum**: verify IP and TCP checksums are correct after rewrite
- **Multi-backend**: populate table with N backends, verify distribution

**Performance numbers.** The cocotb simulations are cycle-accurate, so cycle
counts are exact. Combined with the clock achieved in the Vivado build:
- latency = 7 cycles x clock period (21.7 ns at 322 MHz, measured in `sim/pipeline`)
- throughput = one 512-bit beat per cycle (measured, no bubbles); packets/s and
  Gbps per frame size, compared with 100G line rate (a 64 B frame at 100G is
  148.8 Mpps)
- optional: a frame-size sweep with a results table / plot

Gate-level timing simulation is not done: it needs Xilinx simulation
libraries and xsim (not supported by cocotb), and adds nothing once static
timing passes.

## 14. What This Design Does NOT Include

- Connection tracking (every packet hashed independently)
- IPv6 support (IPv4 only for simplicity)
- IP options handling (assumes IHL=5, 20-byte header)
- IP fragments (MF=1 or fragment offset != 0) — passed through unmodified.
  Non-first fragments carry no L4 header, so ports would be payload bytes and
  the L4 checksum rewrite would corrupt payload. Handling them properly would
  mean hashing all fragments on the 3-tuple and skipping the L4 checksum
  update for offset != 0 (as Maglev does).
- Health checking (backends assumed healthy; managed by host software)
- Rate limiting / QoS
- Return-path reverse NAT (would require a second pipeline instance)
- Running on hardware: verified in simulation and built in Vivado only; no
  card, switch or host software
- Hairpin / two-port placement, src MAC rewrite, VIP matching (every IPv4
  TCP/UDP packet is load balanced, whatever its dst IP)
- Double-buffered tables. Repopulating the Maglev or backend table in place
  can misroute or corrupt a few packets while it happens (§6, §9). A proper fix
  needs two copies of each table, an atomic swap of the active copy
  synchronized into the 322 MHz domain, and tests for the swap. About 2x BRAM,
  which fits easily; left out for scope, not resources.

These are all potential extensions but not needed for the core deliverable.
§16 lists everything needed to go from this design to a working load balancer.

## 15. Open Decisions

### Forwarding mode
- [x] **DNAT vs GRE encapsulation**: DNAT, one-way (2026-11-27). GRE and return path are future work.
  - DNAT: in-place rewrite of dst MAC + dst IP. Requires incremental IP and TCP/UDP checksum updates. Return traffic must transit the LB for reverse NAT (second pipeline or out of scope).
  - GRE encapsulation (what Maglev uses): prepend outer IP + GRE header, original packet untouched. Only outer IP checksum needed (new, not incremental). No TCP/UDP checksum work. Return path handled by DSR (backend replies directly to client). But requires shifting/realigning packet data on the 512-bit bus (FIFO + barrel shifter to insert 24 bytes).
  - GRE is more faithful to Maglev and avoids the return-path problem. DNAT is simpler in terms of data manipulation but adds checksum complexity and an incomplete return path.

### Parser scope
- [x] **VLAN tags**: handled (+4 byte offset), single 802.1Q tag.
- [x] **IPv6**: out of scope (IPv4 only).
- [x] **IP options**: IHL != 5 is passed through unmodified.

### Hash function
- [x] **CRC32 polynomial selection**: CRC32 (IEEE 802.3) over CRC32-C. Error-detection strength doesn't matter here, and Python's `zlib.crc32` can be the testbench reference.
- [x] **Modulo 65537 strategy**: exact reduction using 2^16 ≡ -1 (mod 65537), see §5. `lo - hi`, plus 65537 if negative.
  - Rejected: conditional subtract on the low 17 bits. It ignores the upper 15 hash bits and is not an exact remainder.
  - Rejected: power-of-2 table size (65,536). Loses the prime-size guarantee for the permutation algorithm.
  - Rejected: Barrett reduction. Needs a DSP multiply that the exact reduction above avoids.

### Table management
- [x] **Single vs double-buffered tables**: single-buffered (2026-12-04). Double buffering avoids glitches during repopulation but is out of scope (§14) and listed as future work.

### Non-IPv4 packets
- [x] **Drop or passthrough?** Passthrough (counted as BYPASS). Passthrough is safer — ARP, LLDP, and other control-plane protocols need to flow through. Only drop packets that are explicitly invalid.

### Return path
- [x] **Out of scope or stretch goal?** Out of scope (DNAT, one-way). If GRE forwarding is chosen, return path is handled by DSR (no LB involvement). If DNAT, reverse NAT requires a second pipeline instance or is left as out of scope.

### Scope and integration
- [x] **Live hardware**: out of scope (2026-12-04). Deliverable = simulation + Vivado build with timing met + performance numbers (§1).
- [x] **Placement in the shell**: one-way on port 0's TX path (§12). Hairpin and two-port are future work (§16).
- [x] **Performance evaluation**: cycle counts from simulation x achieved clock period. No gate-level timing simulation.

### Verification tooling
- [x] **Cocotb + Icarus Verilog vs SystemVerilog testbench**: cocotb + Icarus 12 + cocotbext-axi. cocotb is the pragmatic choice (Python-based, fast iteration, Scapy for packet generation, cocotb-bus for AXI-S BFMs).

## 16. From This Project to a Production Load Balancer

What this project delivers: a verified, timing-closed L4 load balancing datapath
(parse, Maglev hash, two table lookups, DNAT rewrite with incremental checksums)
at 100G line rate, integrated in the OpenNIC shell on a one-way path. What is
needed to turn it into a load balancer that serves real clients, roughly in the
order it would have to be done. Effort: S = days, M = 1-3 weeks, L = more.

### A. Topology: getting packets to backends and replies back

| # | Item | What it involves | Why | Effort |
|---|------|------------------|-----|--------|
| A1 | Hairpin placement | Move the pipeline to wire RX -> LB -> wire TX on one port. Needs (a) an RX FIFO in front of the pipeline: store-and-forward, committed write pointer, drops a whole packet on overflow or bad FCS by rolling back; (b) a splitter after rewrite: rewritten packets to wire TX, everything else to the host; (c) a 2:1 packet-granular arbiter on CMAC TX against host traffic. Adds DROP counters. | Clients reach the LB from the network and backends are on the network. CMAC RX can't be stalled (no tready), and CMAC TX needs gap-free packets, while RX arrives at 100G, slower than the 165G bus drains: hence store-and-forward. | M |
| A2 | Source MAC rewrite | Rewrite src MAC to the LB's own MAC (one more field, an LB_MAC register). | Otherwise frames leave the LB with the router's MAC as source, the switch learns the router on the LB's port and misdelivers traffic. Required with A1. | S |
| A3 | Return path | One of: **L2 DSR**: rewrite MACs only (CTRL bit skips the IP/checksum rewrite); backends hold the VIP on loopback with `arp_ignore`/`arp_announce` set, and reply directly with src = VIP. Backends must share the LB's L2 segment. **Reverse NAT**: a second pipeline on the return direction rewriting src backend IP -> VIP (same incremental checksum), backends route through the LB. **GRE (L3 DSR, Maglev)**: encapsulate instead of rewrite; needs a 24 B insert, i.e. shifting every beat. | With DNAT alone the client gets replies from the backend's IP and TCP rejects them. | DSR S, reverse NAT M, GRE M-L |
| A4 | VIP matching | Only load balance packets whose dst IP (and port) is a configured VIP: a small CAM / hash table, VIP -> service id, and one Maglev table per service. | Today every IPv4 TCP/UDP packet is rewritten, whatever its destination. | M |
| A5 | Control-plane traffic | Host answers ARP for the VIP; non-LB traffic already passes to the host. With A1, the splitter's host path carries it. | The router must learn VIP -> LB MAC. | S |
| A6 | Two-port option | Port 0 faces clients, port 1 faces backends. Async FIFO between `cmac_clk[0]` and `cmac_clk[1]` (also serves as the drop FIFO). | Cleaner split than A1, no merge with host traffic on the client side. | M |

### B. Correctness while things change

| # | Item | What it involves | Why | Effort |
|---|------|------------------|-----|--------|
| B1 | Double-buffered tables | Two copies of the Maglev and backend tables, an atomic swap of the active copy synchronized into the 322 MHz domain (also fixes the unsynchronized `maglev_last`). ~2x BRAM. | Repopulating in place can misroute or corrupt packets during the update. | M |
| B2 | Connection tracking | Flow table (5-tuple -> backend) in BRAM/URAM, inserted on first packet, aged out; Maglev used only for new flows. Needs hash collision handling and a slow path. | Maglev's minimal disruption still moves some flows when backends change; tracking keeps every established connection on its backend. | L |
| B3 | IP fragments | Hash all fragments on the 3-tuple, skip the L4 checksum update when frag offset != 0. | Fragments currently bypass the LB and reach the VIP owner unbalanced. | S-M |
| B4 | Header coverage | IP options (variable L4 offset), IPv6, QinQ. | Currently passed through. | M each |

### C. Software and operations

| # | Item | What it involves | Why | Effort |
|---|------|------------------|-----|--------|
| C1 | Host control tool | Map BAR2 (+0x200000), compute the Maglev table (permutation algorithm, optional weights), program tables, read counters (LO then HI). | Nothing programs the tables outside the testbench today. | S-M |
| C2 | Health checking | Probe backends, clear `valid` (or rebuild the table) on failure. | Dead backends keep receiving traffic. | S-M |
| C3 | Observability | Per-backend counters, table readback (second BRAM read port on cfg_clk or a shadow copy), error counters. | Debugging on hardware. | S |

### D. Hardware bring-up and validation

| # | Item | What it involves | Effort |
|---|------|------------------|--------|
| D1 | Board bring-up | Alveo card in a server, bitstream, open-nic-driver, PCIe rescan; ILA for on-chip debug. | M |
| D2 | Test network | 100G cable + switch, a client and >= 2 backends on the same L2 segment (network namespaces on a second 100G NIC can stand in for hosts). | M |
| D3 | End-to-end tests | Real TCP (curl / wrk / iperf) through the VIP, distribution across backends, backend removal and disruption, line rate with a packet generator (e.g. TRex). | M |

**Minimum path to a working demo:** A1 + A2 + A3 (DSR) + A5 + C1 + D1-D3. The
rest (A4, B, C2-C3) is what separates a demo from a production service.
