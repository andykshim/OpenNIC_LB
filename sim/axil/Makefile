# cocotb testbench for rtl/lb_axil.sv (Icarus Verilog 12)
#
#   make                                  # run all tests
#   make COCOTB_TEST_FILTER=<regex>       # run matching tests only
#   make WAVES=1                          # dump waveforms
#   make clean

SIM           ?= icarus
TOPLEVEL_LANG ?= verilog

RTL_DIR ?= $(abspath ../../rtl)

VERILOG_SOURCES     += $(RTL_DIR)/lb_pkg.sv
VERILOG_SOURCES     += $(RTL_DIR)/lb_axil.sv
COCOTB_TOPLEVEL     := lb_axil
COCOTB_TEST_MODULES := test_axil

COMPILE_ARGS += -g2012

include $(shell cocotb-config --makefiles)/Makefile.sim
