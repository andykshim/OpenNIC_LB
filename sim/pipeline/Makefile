# cocotb testbench for rtl/lb_pipeline.sv (Icarus Verilog 12)
#
#   make                                  # run all tests
#   make COCOTB_TEST_FILTER=<regex>       # run matching tests only
#   make WAVES=1                          # dump waveforms
#   make clean

SIM           ?= icarus
TOPLEVEL_LANG ?= verilog

RTL_DIR ?= $(abspath ../../rtl)

# lb_pkg must come first: the RTL imports it
VERILOG_SOURCES     += $(RTL_DIR)/lb_pkg.sv
VERILOG_SOURCES     += $(RTL_DIR)/parser.sv
VERILOG_SOURCES     += $(RTL_DIR)/hash.sv
VERILOG_SOURCES     += $(RTL_DIR)/lookup.sv
VERILOG_SOURCES     += $(RTL_DIR)/rewrite.sv
VERILOG_SOURCES     += $(RTL_DIR)/lb_pipeline.sv
COCOTB_TOPLEVEL     := lb_pipeline
COCOTB_TEST_MODULES := test_pipeline

COMPILE_ARGS += -g2012

# Shared Python helpers (pktgen, lb_model, onic_axis)
export PYTHONPATH := $(abspath ../common):$(PYTHONPATH)

include $(shell cocotb-config --makefiles)/Makefile.sim
