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

set_false_path -from [get_ports {KEY[*] SW[*]}] -to *
set_false_path -from * -to [get_ports {LED[*]}]
