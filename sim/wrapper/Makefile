# cocotb smoke bench for plugin/l4_lb/l4_lb_322mhz.sv (Icarus Verilog 12)
#
# Uses the shell's axi_stream_register_slice and a stand-in generic_reset
# (the real one needs XPM). The AXI crossbar / address map is Xilinx IP and
# is only checked by the Vivado build.
#
#   make | make WAVES=1 | make clean

SIM           ?= icarus
TOPLEVEL_LANG ?= verilog

RTL_DIR    ?= $(abspath ../../rtl)
PLUGIN_DIR ?= $(abspath ../../plugin/l4_lb)
SHELL_SRC  ?= $(abspath ../../open-nic/open-nic-shell/src)

VERILOG_SOURCES     += $(RTL_DIR)/lb_pkg.sv
VERILOG_SOURCES     += $(RTL_DIR)/parser.sv
VERILOG_SOURCES     += $(RTL_DIR)/hash.sv
VERILOG_SOURCES     += $(RTL_DIR)/lookup.sv
VERILOG_SOURCES     += $(RTL_DIR)/rewrite.sv
VERILOG_SOURCES     += $(RTL_DIR)/lb_pipeline.sv
VERILOG_SOURCES     += $(RTL_DIR)/lb_axil.sv
VERILOG_SOURCES     += $(SHELL_SRC)/utility/axi_stream_register_slice.sv
VERILOG_SOURCES     += $(abspath generic_reset_sim.sv)
VERILOG_SOURCES     += $(PLUGIN_DIR)/l4_lb_322mhz.sv
COCOTB_TOPLEVEL     := l4_lb_322mhz
COCOTB_TEST_MODULES := test_wrapper

COMPILE_ARGS += -g2012 -I$(SHELL_SRC)

export PYTHONPATH := $(abspath ../common):$(PYTHONPATH)

include $(shell cocotb-config --makefiles)/Makefile.sim
