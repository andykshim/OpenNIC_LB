## Motivation - what problem are you trying to solve and why?

## Related work - survey of related work, and how is your project different

The networking architecture is rapidly evolving in response to multiple well documented trends. For decades, computing performance scaled year-over-year due to increasing transistor density, a well known trend known as Moore’s Law. The end of Moore’s law has led to a widening gap between single core processing speeds and networking throughput [comprehensive survey]. At the same time, our modern applications require faster networking speeds, higher throughput and latency performance, and countless features such as firewalls, virtual tunneling, load balancing, etc. Many have noted the increase in CPU processing required for these networking functions [RoCE], [azure]. 
Lastly, it is important to note the rise of distributed or cloud computing. For the various companies that provide Infrastructure-as-a-Service, this CPU overhead is directly associated with a cost. The same CPU usage could be sold to run application-level programs [azure].

As a result, various solutions have been explored to reduce the CPU utilization for network functions, with SmartNIC’s being one popular solution. “SmartNIC” is not well defined, it is more of an umbrella term that encompasses many different hardware types and applications [comprehensive survey]. At the most basic level, the networking hardware can implement certain networking functions, reducing the load on the endhost CPU, an approach more accurately described as an “offload NIC” [comprehensive survey]. More ambitious designs leverage an embedded SOC to do custom or domain specific packet processing [comprehensive survey].

One option for SmartNIC hardware is using custom ASIC. This has the potential for highest performance, but comes at the cost of poor programmability and flexibility. Engineering ASIC chips are also expensive in terms of cost and time. Some have designed multicore SOCs for packet processing, which provides high flexibility, but has poor performance scaling, and may not be suitable for 100+ GbE.

FPGAs utilize programmable logic fabric, and can be a great solution, representing high and consistent performance while providing enough flexibility. FPGAs have always been a common choice for creating programmable hardware [netfpga], and many have leveraged FPGAs in SmartNICs [azure], [triton].

One network function that is critical at scale is load balancing, which aims to distribute incoming user requests across backend servers to balance utilization. Google’s Maglev [maglev] is a widely deployed L4 load balancer that operates entirely in software on commodity Linux servers. Maglev receives packets destined for a Virtual IP (VIP), hashes the 5-tuple (source/destination IP, source/destination port, protocol) to select a backend server, and forwards the packet using GRE encapsulation. For increased failure tolerance, Maglev introduces a consistent hashing algorithm.

Maglev’s software implementation achieves high throughput but comes at significant cost. Dedicated CPU cores must be reserved for packet processing, consuming compute resources. In terms of latency, the software implementation has a best-case forwarding latency of approximately 350 ns, but batching delays can push this to 50 us, and full-buffer scenarios to 300 us. Furthermore, the authors’ own results show that throughput eventually hits a ceiling imposed by NIC hardware, regardless of how many CPU threads are added, the hardware is ultimately the bottleneck.

These limitations point toward hardware acceleration. The core Maglev data path is a simple, fixed pipeline with no branching or data-dependent control flow. This makes it an ideal candidate for FPGA implementation, where a fully pipelined design can process one packet per clock cycle at deterministic, single-digit-cycle latency with zero CPU involvement.

Existing work on hardware-accelerated load balancing includes Silkroad [silkroad], which implements L4 load balancing on programmable switching ASICs, demonstrating the viability of hardware-based load balancing. FGLB [fglb] implements an FPGA-based load balancer on a 100G SmartNIC but targets intra-server traffic distribution across CPU cores rather than network-level backend selection. An open-source FPGA load balancer [fpga-lb] demonstrates the concept on a development board but uses naive hash-ring programming rather than a consistent hashing algorithm and does not target a production NIC platform.

To our knowledge, no open-source hardware implementation of Maglev’s consistent hashing algorithm exists for 100G FPGA NIC platforms. This project addresses that gap by implementing a Maglev-style L4 load balancer as a fully pipelined RTL plugin for the AMD OpenNIC shell, targeting the Alveo U250/U55C at 100 Gbps line rate. The Maglev lookup table resides in on-chip BRAM and is populated by host software via AXI-Lite, preserving the software-controlled policy flexibility of the original Maglev design while eliminating CPU involvement from the data path entirely.




## Key challenges you need to overcome

- **Timing closure at 322 MHz**: All combinational paths must meet the 3.1 ns clock period on UltraScale+. The CRC32 hash (~6-8 LUT levels) is the tightest stage and may require splitting across two pipeline stages. Failure to close timing would require re-pipelining or reducing clock frequency, directly impacting throughput claims.

- **Performance evaluation without hardware**: Hardware availability is uncertain. The evaluation must rely on simulation-based cycle counts for latency, sustained-throughput analysis from the pipeline architecture, and CMAC/QDMA latency quoted from datasheets. The distinction between measured and quoted values must be clearly labeled.

- **RTL correctness and verification**: The design must be functionally verified before synthesis. This requires building a cocotb testbench with AXI-Stream bus functional models, generating realistic packet stimulus (via Scapy), and validating correctness across multiple scenarios: single packets, line-rate bursts, backpressure, edge cases (VLAN tags, non-IPv4 traffic), and checksum correctness. Bugs at the RTL level — off-by-one bit positions in the parser, checksum errors, pipeline stalls — are subtle and can only be caught with thorough simulation.

- **Forwarding mode selection**: The design must choose between DNAT (in-place header rewriting with checksum updates) and GRE encapsulation (prepending outer headers, matching the original Maglev design). DNAT requires incremental IP and TCP/UDP checksum updates and leaves the return path unresolved. GRE avoids inner-packet modification and leverages DSR for return traffic, but requires shifting packet data on the 512-bit datapath to insert the 24-byte outer header. This is an open design decision to be resolved during RTL development.

- **Wide-datapath header parsing**: The 512-bit (64-byte) AXI-Stream bus presents the entire Ethernet + IPv4 + TCP/UDP header in a single beat, which is convenient but requires extracting fields from specific bit positions across a wide word. VLAN-tagged packets shift all IP/TCP offsets by 4 bytes, requiring a mux on the parser output. Packets with IP options (IHL != 5) must be detected and handled (likely dropped or passed through unmodified).

- **Pipeline beat alignment**: The first beat of each packet is delayed through the processing pipeline (~7 cycles) while subsequent beats must be buffered and realigned to maintain AXI-Stream protocol correctness (no gaps within a packet).

- **Hash function and table indexing**: The 5-tuple must be hashed to produce an index into the 65,537-entry Maglev table. The CRC32 hash produces a 32-bit output, which must be reduced to the range [0, 65536]. Since 65,537 is prime and not a power of 2, a simple bit-truncation does not suffice. Three approaches are considered: (1) **Conditional subtract** — take the low 17 bits of the hash (range 0–131,071), and if the value is >= 65,537, subtract 65,537. This requires one comparator and one subtractor, fits in a single cycle, and introduces negligible distribution bias (~0.001%). (2) **Power-of-2 table size** — change the table to 65,536 or 131,072 entries, allowing a simple bit-truncation with zero logic cost. However, this sacrifices the prime-size property that guarantees full permutations in the Maglev population algorithm, requiring modifications to the control-plane software. (3) **Barrett reduction** — a general-purpose modulo technique using a precomputed reciprocal and hardware multiplier (DSP block) to compute an exact modulo. This is precise but adds 2-3 pipeline cycles and consumes a DSP slice, which is likely overkill for this application.

- **Incremental checksum computation** (if DNAT): Modifying the destination IP requires updating both the IP header checksum and the TCP/UDP checksum, since the pseudo-header includes the destination IP. Incremental updates (RFC 1624) reduce this to ones'-complement addition/subtraction, but correctness must be carefully verified.

## Solution sketch

This design is implemented as a plugin for the AMD OpenNIC shell, an open-source FPGA-based NIC platform targeting Alveo accelerator cards. The OpenNIC shell provides a fixed infrastructure skeleton: a QDMA engine handles PCIe DMA between host memory and the FPGA, a CMAC IP implements the 100G Ethernet MAC, and two user-programmable "boxes" are provided as insertion points for custom logic. The two boxes operate at different clock frequencies — 250 MHz (closer to the host PCIe interface) and 322 MHz (directly adjacent to the CMAC). They are connected in series, bridged by a packet adapter that handles the clock domain crossing. Packets flow through the shell as 512-bit AXI-Stream transactions, with sideband signals indicating packet boundaries, byte enables, and routing metadata. The shell also provides an AXI-Lite control interface mapped through PCIe BAR2, allowing host software to read and write plugin registers without any driver modifications.

Our load balancer is implemented in the 322 MHz box, placing it directly adjacent to the CMAC with no clock domain crossing on the wire-facing path. This minimizes latency and avoids the complexity of the packet adapter. The plugin receives raw Ethernet frames on the AXI-Stream interface — the CMAC strips and appends the FCS, so the plugin never handles frame check sequences. The entire design is self-contained within a single plugin directory; the OpenNIC build system sources a TCL script that adds our RTL files to the Vivado project, and the shell instantiates our top-level module by name. No modifications to the shell, driver, or CMAC configuration are required.

A key design goal is faithfulness to Maglev's consistent hashing algorithm. Unlike existing FPGA load balancers that use naive hash-ring programming or simplified schemes, this design preserves the prime-sized lookup table (65,537 entries) and the permutation-based population algorithm that give Maglev its minimal-disruption and uniform-distribution guarantees. The split between hardware and software is natural: the Maglev table population algorithm — which computes per-backend permutations and fills the table via round-robin — runs on the host CPU and writes the completed table to BRAM via AXI-Lite. The FPGA data path only performs the lookup, which reduces to a single BRAM read indexed by the hash of the 5-tuple. This separation means the hardware pipeline stays simple and fully deterministic, while the control plane retains the full flexibility of the original Maglev algorithm, including the ability to add or remove backends and regenerate the table at any time.

Within this framework, the load balancer is a 7-stage fully pipelined datapath that processes the first 512-bit beat of each packet: parsing the 5-tuple, hashing it with CRC32, looking up the Maglev table in BRAM, reading backend configuration from a second BRAM, and rewriting the packet headers. The design targets ~1-2% FPGA resource utilization and deterministic latency of ~21.7 ns at 100 Gbps line rate.

## Implementation and evaluation plan

**Implementation:**
1. Write RTL modules: parser, hash, lookup, rewrite, AXI-Lite slave, top-level pipeline
2. Create plugin directory structure for OpenNIC (box_322mhz.v, build_box_322mhz.tcl, etc.)
3. Cocotb verification: single packet, burst, backpressure, checksum correctness, multi-backend distribution
4. Vivado synthesis and implementation targeting xcu250, timing closure at 322 MHz

**Evaluation:**
- Pipeline latency: cycle count from simulation (~6 cycles, ~18.6 ns)
- Throughput: verify 1 packet/cycle sustained (= 100 Gbps for 512-bit bus at 322 MHz)
- End-to-end latency model: pipeline latency (measured) + CMAC latency (quoted) + QDMA latency (quoted)
- Resource utilization: LUTs, FFs, BRAMs from Vivado reports
- Comparison to software Maglev: published numbers from the paper (throughput per core, latency distribution)
- If hardware available: on-card testing with live traffic

## Progress made so far

- Completed survey of related work (SmartNIC landscape, Maglev, FGLB, Silkroad, fpga-lb, Azure SmartNIC)
- Confirmed feasibility: the design uses ~1-2% of xcu250 LUTs and ~36 BRAMs; all pipeline stages close timing at 322 MHz
- Documented the OpenNIC plugin interface (AXI-Stream signals, p2p plugin structure, build flow)
- Drafted full architecture document with pipeline stages, packet format, register map, resource estimates
- Identified and documented open design decisions (forwarding mode, hash polynomial, VLAN handling, etc.)

## Tentative timeline for remaining work.

| Week | Tasks |
|------|-------|
| 1 (current) | Finalize architecture decisions (forwarding mode, hash polynomial). Read remaining papers (FGLB, Silkroad). Set up WSL + cocotb + Icarus Verilog. |
| 2 | Write core RTL modules: parser, hash, lookup, rewrite, AXI-Lite slave |
| 3 | Integrate into box_322mhz plugin. Cocotb testbench: basic and burst tests, checksum verification |
| 4 | Vivado synthesis + implementation. Timing closure. Resource utilization report. |
| 5-6 | Performance analysis: latency from sim, throughput analysis, end-to-end model, SW comparison. Figures and tables. |
| 7 | Final report writing, review, and submission |

## AI use acknowledgement (if applicable, see AI use policy below)