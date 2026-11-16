#**************************************************************
# WAU DE0-Nano basic-example timing constraints.
#
# CLOCK_50 = 50 MHz on-board oscillator (PIN_R8). vJTAG / TCK is
# constrained automatically by Quartus as a generated clock; we
# explicitly false-path the readdata-crossing register pair so
# the async TCK->CLOCK_50 crossing in wau_vjtag_bridge.v is honored.
#**************************************************************

create_clock -name CLOCK_50 -period 20.000 [get_ports {CLOCK_50}]

# The WAU/JTAG logic runs from bit (LOG2-1) of a board-clock divider, i.e.
# CLOCK_50 / 2**LOG2 (default LOG2=4: /16, 3.125 MHz). build_cw_stress.ps1
# -ClockDivLog2 exports WAU_BOARD_CLOCK_DIVIDE_LOG2 for the whole Quartus flow
# and sets the matching VERILOG_MACRO, so this constraint always describes the
# divider the RTL actually uses. Hardware benchmarks reject any watchdog expiry
# as a fault, so a too-fast profile fails loudly rather than silently.
set wau_div_log2 4
if {[info exists ::env(WAU_BOARD_CLOCK_DIVIDE_LOG2)]} {
    set wau_div_log2 $::env(WAU_BOARD_CLOCK_DIVIDE_LOG2)
}
set wau_div_bit [expr {$wau_div_log2 - 1}]
create_generated_clock -name WAU_CLK -source [get_ports {CLOCK_50}] \
    -divide_by [expr {1 << $wau_div_log2}] \
    [get_registers "*wau_clock_divider\[$wau_div_bit\]"]

# vJTAG / sld_virtual_jtag adds its own JTAG clock + altera_reserved_tck.
# Pull it in as a constrained 10 MHz clock if the auto-derivation misses it.
derive_pll_clocks
derive_clock_uncertainty

# Async crossings between TCK and CLOCK_50 in the bridge are explicitly
# resynchronized; mark them as false paths so the fitter doesn't fight them.
set_false_path -from [get_clocks {altera_reserved_tck}] -to [get_clocks {CLOCK_50}]
set_false_path -from [get_clocks {CLOCK_50}] -to [get_clocks {altera_reserved_tck}]

# Push buttons / switches: treat as untimed slow inputs.
set_false_path -from [get_ports {KEY[*] SW[*]}] -to *
set_false_path -from * -to [get_ports {LED[*]}]
