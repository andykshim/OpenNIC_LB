# ECE 509 Project: FPGA L4 Load Balancer on OpenNIC

## Overview

SmartNIC-like hardware acceleration of networking with FPGA.
Implementing a **Maglev-style L4 load balancer** as an OpenNIC shell plugin
targeting the AMD Alveo U250/U55C (xcu250 FPGA).

## Target Hardware

- **FPGA**: AMD/Xilinx xcu250 (Alveo U250 or U55C)
- **Platform**: AMD OpenNIC shell (open-nic-shell, open-nic-driver, open-nic-dpdk)
- **Plugin location**: 322 MHz box (bump-in-the-wire, between packet adapter and CMAC)
- **Datapath**: 512-bit AXI-Stream @ 322 MHz = 100 Gbps line rate

## OpenNIC Shell

The shell is a fixed skeleton: QDMA (PCIe DMA) <-> 250 MHz user box <-> packet adapter <-> 322 MHz user box <-> CMAC (100G MAC).
Your logic goes in one or both boxes as a "plugin." Each box gets 512-bit AXI-S TX/RX pairs plus an AXI-Lite register slice.

- Register base: BAR2 + 0x100000 for 322 MHz box
- Sample plugin: plugin/p2p (passthrough)
- Driver: open-nic-driver (Linux netdev over QDMA) — not modified for this project
- Build: `vivado -mode batch -source build.tcl -tclargs -board au250 -plugin l4_lb -impl 1`

## What We're Building

**L4 load balancer with Maglev consistent hashing and DNAT forwarding.**

Pipeline: Parse 5-tuple -> CRC32 hash -> Maglev table lookup (BRAM) -> Backend info read -> Header rewrite (dst MAC, dst IP) + incremental checksum update.

~6 cycle pipeline, ~18.6 ns latency. Fully pipelined, 1 packet/cycle throughput.
Uses ~1-2% of available FPGA resources. See `architecture.md` for full details.

## Deliverables

1. RTL plugin with verification (cocotb testbench)
2. Synthesis and implementation on xcu250
3. Performance analysis:
   - Latency: pipeline cycle count from simulation
   - Throughput: sustained words/cycle analysis
   - End-to-end estimate: add CMAC/QDMA latency from datasheets (clearly labeled as quoted vs measured)
   - Resource utilization from Vivado reports
   - Comparison against software baseline (published Maglev numbers)
4. If hardware available: on-card testing
5. Final report

## Timeline (7 weeks)

### Week 1 — Research + Architecture (DONE / IN PROGRESS)
- [x] Study OpenNIC plugin interface
- [x] Study Maglev consistent hashing algorithm
- [x] Resource estimation and feasibility check
- [x] Architecture document with block diagram and pipeline design
- [ ] Read Maglev paper (focus on Section 3.4)
- [ ] Read fpga-lb GitHub repo (xThaid/fpga-lb) for RTL patterns
- [ ] Read FGLB paper (100G FPGA SmartNIC LB)
- [ ] Finalize open decisions (CRC polynomial, VLAN handling, modulo strategy)

### Week 2 — RTL Implementation (core pipeline)
- [ ] l4_lb_parser.v — 5-tuple extraction from 512-bit beat
- [ ] l4_lb_hash.v — CRC32 parallel XOR tree
- [ ] l4_lb_lookup.v — Maglev BRAM table + backend config table
- [ ] l4_lb_rewrite.v — header rewrite + incremental checksum
- [ ] l4_lb_pipeline.v — stage glue, beat alignment FIFO
- [ ] l4_lb_axilite.v — AXI-Lite register slave for table population
- [ ] box_322mhz.v — top-level plugin wrapper

### Week 3 — RTL Completion + Verification
- [ ] Integrate all modules into box_322mhz
- [ ] Cocotb testbench: basic single-packet test
- [ ] Cocotb: burst / line-rate test
- [ ] Cocotb: backpressure test
- [ ] Cocotb: VLAN tagged packets (if supported)
- [ ] Cocotb: checksum correctness validation
- [ ] Cocotb: multi-backend distribution test
- [ ] Fix bugs from verification

### Week 4 — Synthesis + Implementation
- [ ] Vivado synthesis targeting xcu250
- [ ] Timing closure at 322 MHz
- [ ] Resource utilization report
- [ ] Fix any timing violations (add pipeline stages if needed)
- [ ] Generate bitstream

### Weeks 5-6 — Performance Analysis
- [ ] Extract pipeline latency from simulation (cycle-accurate)
- [ ] Throughput analysis: verify 1 word/cycle sustained
- [ ] End-to-end latency model (CMAC latency from datasheet + pipeline + QDMA)
- [ ] Compare against software Maglev numbers from paper
- [ ] Analyze resource efficiency (LUTs/Gbps, latency vs software)
- [ ] If HW available: program card and run live traffic tests
- [ ] Generate figures and tables for report

### Week 7 — Report
- [ ] Write final report
- [ ] Introduction / motivation (SmartNIC landscape, why FPGA)
- [ ] Related work (Maglev, Azure SmartNIC, FGLB, etc.)
- [ ] Architecture and design
- [ ] Verification results
- [ ] Performance analysis
- [ ] Conclusions and future work
- [ ] Review and polish

## Related Work / Reading List

**Must read:**
- Maglev: A Fast and Reliable Software Network Load Balancer (NSDI '16) — the algorithm
- FGLB: Fine-Grained Hardware Intra-Server Load Balancer on 100G FPGA SmartNIC (2022)
- xThaid/fpga-lb (GitHub) — toy FPGA L4 LB, good RTL reference

**Recommended:**
- CHEETAH: High-Speed Load-Balancer with Per-Connection Consistency (NSDI '20)
- Silkroad: Stateful L4 LB Using Switching ASICs (SIGCOMM '17)
- Beamer: Stateless Near-Optimal Load Balancer (NSDI '18)
- Azure Accelerated Networking: SmartNICs in the Public Cloud (NSDI '18)

**Background (already reviewed):**
- Comprehensive Survey on SmartNICs (2024)
- SoftNIC: A Software NIC to Augment Hardware
- Tonic: Programmable Transport Protocols in High-Speed NICs
- Falcon: Reliable Low Latency Hardware Transport
- RDMA over Commodity Ethernet at Scale

## Open Questions
- [ ] Hardware availability for on-card testing
- [ ] Return-path reverse NAT — out of scope or stretch goal?
- [ ] Connection tracking — confirmed out of scope for now

## Report for the project

Contents:

    Motivation - what problem are you trying to solve and why?
    Related work - survey of related work, and how is your project different
    Key challenges you need to overcome
    Solution sketch
    Implementation and evaluation plan
    Progress made so far
    Tentative timeline for remaining work.
    For teams with multiple people: who is working on what.
    AI use acknowledgement (if applicable, see AI use policy below)

