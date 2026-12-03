# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Start the shared vJTAG TCL server (quartus_stp) used by the WGPU host.
# Leave it running; host\run_wgpu.py connects over TCP.
[CmdletBinding()]
param(
    [int]    $Port = 2540,
    [string] $QuartusRoot = "C:\altera_lite\25.1std"
)
$ErrorActionPreference = "Stop"
$DemoRoot = (Resolve-Path "$PSScriptRoot\..").Path
$Tcl = (Resolve-Path "$DemoRoot\..\basic-example\host\tcl\wau_jtag_server.tcl").Path
$stp = Join-Path $QuartusRoot "quartus\bin64\quartus_stp.exe"
if (-not (Test-Path $stp)) { throw "quartus_stp.exe not found at $stp" }
$ErrorActionPreference = 'Continue'
& $stp -t $Tcl --port $Port
