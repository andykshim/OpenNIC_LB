# OpenNIC_LB: Maglev L4 Load Balancer on an FPGA NIC

A fully pipelined L4 load balancer, implemented as a plugin for the
[AMD OpenNIC shell](https://github.com/Xilinx/open-nic) on Xilinx Alveo U55C.
Each packet's 5-tuple is hashed (CRC-32, reduced exactly mod 65,537) into a
Maglev lookup table in BRAM. The selected backend's MAC and IP are then written
into the packet (DNAT), with incremental IP/TCP/UDP checksum updates (RFC 1624).
Host software fills the tables over AXI-Lite, and the CPU stays off the data path.

ECE 509 final project. The design was verified in RTL simulation and taken
through a full Vivado implementation. It was **not tested on hardware**.

## Results

| | |
|---|---|
| Datapath | 512-bit AXI-Stream at 322 MHz (`cmac_clk`), TX path of CMAC port 0 |
| Throughput | 1 beat/cycle, no bubbles: ≥ 1.15× 100 Gbps line rate for 64–1518 B frames |
| Added latency | 9 cycles = 27.9 ns, constant |
| Resources | 2,989 LUT (0.23%), 17.5 BRAM36 (0.87%) |
| Timing | Met on all clocks in the full shell (LB paths +0.206 ns setup slack); needs non-default impl directives, see report §Timing closure |

Report: [`deliverables/report/ECE509_final_report_akshim2.pdf`](deliverables/report/ECE509_final_report_akshim2.pdf).
Design details: [`architecture.md`](architecture.md).

## Layout

```
rtl/             pipeline RTL: parser, hash, lookup, rewrite, lb_pipeline, lb_axil (AXI-Lite + CDC)
plugin/l4_lb/    OpenNIC 322 MHz box plugin (top, crossbar config, build tcl, xdc)
sim/             cocotb benches: one per stage + pipeline, axil, wrapper (plugin top)
  common/        packet generator, reference model, AXI-Stream helpers
scripts/         Vivado Tcl (reports, OOC timing, re-implementation, BRAM map), sync to Windows build dir
results/         Vivado text reports (final build, stock baseline, OOC) + sim CSVs; see results/README.md
deliverables/
  report/        report.tex, PDF, figures (graphics/make_figs.py)
open-nic/        submodule: Xilinx/open-nic (open-nic-shell inside)
```

## Running the simulations

Needs Icarus Verilog 12, cocotb 2.x and cocotbext-axi.

```sh
git submodule update --init --recursive   # wrapper bench uses shell sources
cd sim/pipeline && make                   # likewise parser/ hash/ lookup/ rewrite/ axil/ wrapper/
make WAVES=1                              # dump waveforms
```

`sim/wrapper` writes `throughput.csv` and `beatlane.csv`. Copy them to
`results/sim/` and run `python3 deliverables/report/graphics/make_figs.py`
to regenerate the figures.

## Building the bitstream

Built with Vivado 2024.1 on Windows. `scripts/sync_to_windows.sh` mirrors the shell,
plugin and RTL to the build drive (`X:`), because `plugin/l4_lb/build_box_322mhz.tcl`
reads the RTL from `../../rtl`. Then, from the shell's `script/` directory:

```tcl
set argv [list -board au55c -tag lb -impl 1 -jobs 8 -user_plugin X:/plugin/l4_lb]
set argc [llength $argv]    ;# required: build.tcl loops over argc
source build.tcl
```

Timing closure on the shell's QDMA paths (250 MHz) used `scripts/reimpl.tcl`
(Explore directives). The LB's own paths close with default settings.

## Scope

Stateless (no connection tracking), one-way on TX (host → LB → wire), IPv4 only;
other traffic is passed through unchanged. The return path, hairpin placement and
what a production deployment would need are covered in `architecture.md` §14–16.
