# L4 Load Balancer on OpenNIC — Architecture Document

## 1. Project Summary

FPGA-accelerated L4 load balancer using Maglev-style consistent hashing,
implemented as a plugin for the AMD OpenNIC shell targeting the xcu250 (Alveo U250/U55C).
The plugin sits in the **322 MHz box** (bump-in-the-wire, closest to CMAC) and processes
packets at 100 Gbps line rate on a 512-bit AXI-Stream datapath.

## 2. Forwarding Mode: DNAT (Destination NAT)

The load balancer rewrites:
- **Destination MAC** → backend server's MAC
- **Destination IP** → backend server's real IP (from VIP)
- **IP header checksum** → incremental update (RFC 1624)
- **TCP/UDP checksum** → incremental update (pseudo-header includes dst IP)

Return traffic must transit the LB for reverse NAT (src IP: backend → VIP).
This is more complex than DSR-via-MAC but demonstrates real header manipulation
and checksum computation — the interesting part for a hardware project.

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
    | XOR tree, single cycle. |
    +-------------------------+
               |
               v
    +-------------------------+       +---------------------+
    | Stage 3: LOOKUP         |  2c   | Maglev Table BRAM   |
    | hash[16:0] → BRAM addr  |<----->| 65,537 x 8b         |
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
    | Stage 5: REWRITE        |  1 cycle
    | Replace dst MAC (6B)    |
    | Replace dst IP (4B)     |
    | Incremental IP checksum |
    | Incremental TCP/UDP cks |
    +-------------------------+
               |
               v
           Modified beat 0 + remaining beats
```

**Total pipeline latency: ~6 cycles = ~18.6 ns at 322 MHz**

Subsequent beats of multi-beat packets are delayed through a shift register
(or small FIFO) to align with the rewritten first beat.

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

**Hash function**: CRC32 with a fixed polynomial over the concatenated 104-bit 5-tuple.
Fully unrolled parallel XOR tree. Single-cycle at 322 MHz (~6-8 LUT levels).

**Table index**: `hash_value % 65537`. Since 65537 is prime (not a power of 2),
this requires a modulo operation. Options:
- Use 17-bit hash output and accept a slight bias (2^17 = 131072, mod 65537 ≈ 2:1 fold)
- Barrett reduction for exact modulo (adds 1-2 cycles, uses DSP multiplier)
- Approximate with a Mersenne-friendly reduction

For a first implementation, using the low 17 bits with a conditional subtract
(if hash >= 65537, subtract 65537) is simplest and single-cycle.

## 6. Maglev Lookup Table

- **Size**: 65537 entries x 8 bits = ~64 KB (supports up to 256 backends)
- **Storage**: ~18 BRAMs (36Kb each, configured as 32Kx1 or similar)
- **Population**: Done by host software via AXI-Lite writes. The permutation-based
  algorithm runs on the CPU and writes the completed table into BRAM.
- **Read**: Single-cycle BRAM read on the data path. Read-only during normal operation.
- **Update**: Double-buffer (two tables, swap active pointer) to avoid glitches
  during table repopulation. Costs 2x BRAMs (~36 total). Optional for first version.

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

Base address: BAR2 + 0x100000 (322 MHz box region)

| Offset       | Register              | R/W | Description                        |
|--------------|-----------------------|-----|------------------------------------|
| 0x0000       | CTRL                  | RW  | Enable, reset, active table select |
| 0x0004       | STATUS                | RO  | Link up, packets processed         |
| 0x0008       | PKT_COUNT_LO          | RO  | Total packets (low 32b)            |
| 0x000C       | PKT_COUNT_HI          | RO  | Total packets (high 32b)           |
| 0x0010       | DROP_COUNT            | RO  | Dropped packets (invalid/no match) |
| 0x0014       | TABLE_ADDR            | RW  | Address for table write            |
| 0x0018       | TABLE_DATA            | RW  | Data for table write               |
| 0x001C       | TABLE_CMD             | RW  | Write strobe + table select        |
| 0x1000-0x13FF| BACKEND_TABLE         | RW  | 256 entries x {mac, ip, valid}     |

Host software writes the Maglev table by setting TABLE_ADDR, TABLE_DATA, TABLE_CMD
for each of the 65537 entries. Backend config is memory-mapped directly.

## 10. Resource Estimate

| Resource     | Estimate      | xcu250 Available | % Used |
|--------------|---------------|-------------------|--------|
| LUTs         | 10,000-25,000 | ~1,547,000 (post-shell) | ~1-2% |
| FFs          | 15,000-25,000 | ~3,204,000 (post-shell) | <1%   |
| BRAM (36Kb)  | 36-42         | ~2,288 (post-shell)     | ~2%   |
| URAM         | 0             | ~1,232 (post-shell)     | 0%    |
| DSP          | 0-2           | ~12,258 (post-shell)    | ~0%   |

OpenNIC shell overhead: ~10-15% of xcu250 resources.
**The design fits trivially. No resource concerns.**

## 11. Timing Feasibility

- Clock period at 322 MHz: **3.1 ns**
- Deepest combinational path: CRC32 hash (~6-8 LUT levels, ~1.5-2.5 ns)
- BRAM natively supports 600+ MHz on UltraScale+
- Incremental checksum: 2-3 adder stages on 16-bit values
- **Verdict: No timing concerns.** All stages fit comfortably in single-cycle.

## 12. Plugin File Structure

```
plugin/l4_lb/
  box_322mhz.vh              # Parameters (table size, max backends, etc.)
  box_322mhz.v               # Top-level: instantiates pipeline, AXI-Lite slave
  l4_lb_parser.v             # Stage 1: 5-tuple extraction
  l4_lb_hash.v               # Stage 2: CRC32 hash
  l4_lb_lookup.v             # Stage 3-4: Maglev table + backend table reads
  l4_lb_rewrite.v            # Stage 5: Header rewrite + checksum
  l4_lb_pipeline.v           # Glue: connects stages, handles beat alignment
  l4_lb_axilite.v            # AXI-Lite register slave
  build_box_322mhz.tcl       # Vivado build script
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

## 14. What This Design Does NOT Include

- Connection tracking (every packet hashed independently)
- IPv6 support (IPv4 only for simplicity)
- IP options handling (assumes IHL=5, 20-byte header)
- Health checking (backends assumed healthy; managed by host software)
- Rate limiting / QoS
- Return-path reverse NAT (would require a second pipeline instance)

These are all potential extensions but not needed for the core deliverable.

## 15. Open Decisions

### Forwarding mode
- [ ] **DNAT vs GRE encapsulation**
  - DNAT: in-place rewrite of dst MAC + dst IP. Requires incremental IP and TCP/UDP checksum updates. Return traffic must transit the LB for reverse NAT (second pipeline or out of scope).
  - GRE encapsulation (what Maglev uses): prepend outer IP + GRE header, original packet untouched. Only outer IP checksum needed (new, not incremental). No TCP/UDP checksum work. Return path handled by DSR (backend replies directly to client). But requires shifting/realigning packet data on the 512-bit bus (FIFO + barrel shifter to insert 24 bytes).
  - GRE is more faithful to Maglev and avoids the return-path problem. DNAT is simpler in terms of data manipulation but adds checksum complexity and an incomplete return path.

### Parser scope
- [ ] **VLAN tags**: handle the +4 byte offset or require untagged? (Small mux, recommend handling it)
- [ ] **IPv6**: out of scope (IPv4 only), state explicitly
- [ ] **IP options**: assume IHL=5 (no options). Packets with IHL != 5 could be dropped or passed through unmodified.

### Hash function
- [ ] **CRC32 polynomial selection**: CRC32-C (Castagnoli, 0x1EDC6F41) is common in networking (iSCSI, RSS). Good distribution properties. Alternatively CRC32 (IEEE 802.3).
- [ ] **Modulo 65537 strategy**:
  - Conditional subtract (recommended): take low 17 bits of hash (range 0-131,071). If >= 65,537, subtract 65,537. One comparator + one subtractor, single cycle. Negligible bias (~0.001%).
  - Power-of-2 table size (65,536): zero logic cost, but loses the prime-size guarantee for the permutation algorithm. Skip values must be constrained to odd numbers.
  - Barrett reduction: exact modulo via precomputed reciprocal + DSP multiply. Overkill.

### Table management
- [ ] **Single vs double-buffered Maglev table**: double-buffer avoids glitches during repopulation (swap active pointer atomically) but costs 2x BRAMs (~36 vs ~18). Single buffer is fine for a first implementation.

### Non-IPv4 packets
- [ ] **Drop or passthrough?** Passthrough is safer — ARP, LLDP, and other control-plane protocols need to flow through. Only drop packets that are explicitly invalid.

### Return path
- [ ] **Out of scope or stretch goal?** If GRE forwarding is chosen, return path is handled by DSR (no LB involvement). If DNAT, reverse NAT requires a second pipeline instance or is left as out of scope.

### Verification tooling
- [ ] **Cocotb + Icarus Verilog vs SystemVerilog testbench**: cocotb is the pragmatic choice (Python-based, fast iteration, Scapy for packet generation, cocotb-bus for AXI-S BFMs).
