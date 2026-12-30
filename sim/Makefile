# zgpu Verilator build.
#   make            -> obj_dir/Vzgpu_axi         (no trace, fastest)
#   make TRACE=1    -> obj_dir_trace/Vzgpu_axi   (FST trace support, --trace <file>)
#   make lint       -> verilator --lint-only -Wall on the full RTL
VERILATOR ?= verilator
HERE      := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
RTL_DIR   := $(abspath $(HERE)/../rtl)
RTL       := $(RTL_DIR)/zgpu_axi.v \
             $(RTL_DIR)/zgpu_axil.sv \
             $(RTL_DIR)/zgpu_core.sv \
             $(RTL_DIR)/zgpu_ram.sv \
             $(RTL_DIR)/zgpu_fbram.sv \
             $(RTL_DIR)/zgpu_div.sv \
             $(RTL_DIR)/zgpu_vertex.sv \
             $(RTL_DIR)/zgpu_setup.sv \
             $(RTL_DIR)/zgpu_raster.sv
TB        := $(HERE)tb_zgpu.cpp

VFLAGS := --cc --exe --build -j 8 -O3 --x-assign unique --x-initial unique \
          --top-module zgpu_axi -CFLAGS "-O2 -std=c++17"

ifeq ($(TRACE),1)
OBJ    := $(HERE)obj_dir_trace
VFLAGS += --trace-fst --trace-structs
else
OBJ    := $(HERE)obj_dir
endif

BIN := $(OBJ)/Vzgpu_axi

.PHONY: all lint clean
all: $(BIN)

$(BIN): $(RTL) $(TB) $(HERE)Makefile
	$(VERILATOR) $(VFLAGS) -Mdir $(OBJ) $(RTL) $(TB)

lint:
	$(VERILATOR) --lint-only -Wall --top-module zgpu_axi $(RTL)

clean:
	rm -rf $(HERE)obj_dir $(HERE)obj_dir_trace
