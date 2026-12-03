# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# WGPU DE0-Nano timing constraints.
#
# GPU clock = CLOCK_50 / 2**LOG2 from bit (LOG2-1) of a divider register.
# build.ps1 exports WGPU_BOARD_CLOCK_DIVIDE_LOG2 and sets the matching
# VERILOG_MACRO, so this always describes the divider the RTL uses.

create_clock -name CLOCK_50 -period 20.000 [get_ports {CLOCK_50}]

set gpu_div_log2 1
if {[info exists ::env(WGPU_BOARD_CLOCK_DIVIDE_LOG2)]} {
    set gpu_div_log2 $::env(WGPU_BOARD_CLOCK_DIVIDE_LOG2)
}
set gpu_div_bit [expr {$gpu_div_log2 - 1}]
create_generated_clock -name GPU_CLK -source [get_ports {CLOCK_50}] \
    -divide_by [expr {1 << $gpu_div_log2}] \
    [get_registers "*clock_divider\[$gpu_div_bit\]"]

derive_pll_clocks
derive_clock_uncertainty

# JTAG TCK is asynchronous to the GPU clock. The command RAM write port and the
# colour RAM read port run entirely on TCK; the host only streams while the GPU
# is idle, and MMIO crossings are toggle-synchronised in the bridge.
set_clock_groups -asynchronous \
    -group [get_clocks {altera_reserved_tck}] \
    -group [get_clocks {CLOCK_50 GPU_CLK}]

# SDRAM (sdr_sdram_ctrl.v): DRAM_CLK = ~GPU_CLK, so commands and write data,
# launched from fast output registers on the GPU rising edge, are sampled by
# the SDRAM half a GPU period (20 ns at 25 MHz) later; read data (tAC <= 6 ns
# after the SDRAM edge) is captured by a fast input register on the next GPU
# rising edge: ~20 ns window minus DRAM_CLK pad delay, tAC and input pad delay
# leaves roughly 5 ns of setup margin (hold margin is large). The pins are not
# part of the static timing check at this clock rate -- the live board run is
# the check, and sdr_sdram_ctrl's RD_OFFSET moves the capture edge if needed.
# Faster GPU clocks need real output/input delays against a DRAM_CLK
# generated clock (or a PLL-shifted SDRAM clock).
set_false_path -to [get_ports {DRAM_*}]
set_false_path -from [get_ports {DRAM_DQ[*]}]

set_false_path -from [get_ports {KEY[*] SW[*]}] -to *
set_false_path -from * -to [get_ports {LED[*]}]
