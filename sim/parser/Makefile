# cocotb testbench for rtl/parser.sv (Icarus Verilog 12)
#
#   make                                  # run all tests
#   make COCOTB_TEST_FILTER=<regex>       # run matching tests only
#   make WAVES=1                          # dump waveforms (sim_build/parser.fst)
#   make clean

SIM           ?= icarus
TOPLEVEL_LANG ?= verilog

RTL_DIR := $(abspath ../../rtl)

VERILOG_SOURCES     += $(RTL_DIR)/parser.sv
COCOTB_TOPLEVEL     := parser
COCOTB_TEST_MODULES := test_parser

COMPILE_ARGS += -g2012

# Shared Python helpers (pktgen, ...)
export PYTHONPATH := $(abspath ../common):$(PYTHONPATH)

include $(shell cocotb-config --makefiles)/Makefile.sim
