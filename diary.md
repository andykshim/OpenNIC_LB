# Project Diary

## 2026-10-25: Verification Toolchain Setup

Set up cocotb-based simulation environment in WSL.

### Tool Versions
| Tool | Version | Notes |
|------|---------|-------|
| Icarus Verilog | 12.0 (stable) | Built from source (v12-branch), installed to `/usr/local/bin/` |
| cocotb | 2.0.0.dev657+r1b90d671 | Installed from git clone |
| Python | 3.13.12 | Via miniconda |
| OS | WSL on Windows 11 | |
| Vivado | 2024.1 | Windows install at `C:\Xilinx\Vivado\2024.1` (used for synthesis, not simulation) |

### Icarus v12 build from source (apt only has 10.3, no SV support)
- `sudo apt install build-essential bison flex gperf libreadline-dev autoconf`
- `git clone https://github.com/steveicarus/iverilog.git`
- `cd iverilog && git checkout v12-branch`
- `sh autoconf.sh && ./configure && make -j$(nproc) && sudo make install`
- installs to `/usr/local/bin/` — may need `export PATH="/usr/local/bin:$PATH"` if apt version shadows it
- `/usr/local/bin/iverilog -V` should show version 12
- cocotb: `pip3 install cocotb cocotb-test`

### Notes
- xsim not supported by cocotb; using Icarus instead
- smoke test passed: cocotb + Icarus v12 + SystemVerilog working
- cocotb deprecation: use `unit=` not `units=` in `Clock()`
