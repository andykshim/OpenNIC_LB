# cocotb testbench for rtl/rewrite.sv (Icarus Verilog 12)
#
# The DUT is tb_top.sv: parser -> hash -> lookup -> rewrite, so tests send frames and the
# real stages produce the metadata.
#
#   make                                  # run all tests
#   make COCOTB_TEST_FILTER=<regex>       # run matching tests only
#   make WAVES=1                          # dump waveforms (sim_build/tb_top.fst)
#   make clean

SIM           ?= icarus
TOPLEVEL_LANG ?= verilog

RTL_DIR ?= $(abspath ../../rtl)

# lb_pkg must come first: the RTL and tb_top.sv import it
VERILOG_SOURCES     += $(RTL_DIR)/lb_pkg.sv
VERILOG_SOURCES     += $(RTL_DIR)/parser.sv
VERILOG_SOURCES     += $(RTL_DIR)/hash.sv
VERILOG_SOURCES     += $(RTL_DIR)/lookup.sv
VERILOG_SOURCES     += $(RTL_DIR)/rewrite.sv
VERILOG_SOURCES     += $(CURDIR)/tb_top.sv
COCOTB_TOPLEVEL     := tb_top
COCOTB_TEST_MODULES := test_rewrite

COMPILE_ARGS += -g2012

# Shared Python helpers (pktgen, ...)
export PYTHONPATH := $(abspath ../common):$(PYTHONPATH)

include $(shell cocotb-config --makefiles)/Makefile.sim
