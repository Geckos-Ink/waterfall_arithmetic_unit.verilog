# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Download the WGPU .sof onto the DE0-Nano over USB-Blaster (volatile).
[CmdletBinding()]
param(
    [int]    $Cable = 1,
    [string] $Sof = "",
    [string] $QuartusRoot = "C:\altera_lite\25.1std"
)
$ErrorActionPreference = "Stop"
$DemoRoot = (Resolve-Path "$PSScriptRoot\..").Path
if ([string]::IsNullOrWhiteSpace($Sof)) { $Sof = Join-Path $DemoRoot "quartus\wgpu_de0_nano.sof" }
if (-not (Test-Path $Sof)) { throw "$Sof not found. Run scripts\build.ps1 first." }
$pgm = Join-Path $QuartusRoot "quartus\bin64\quartus_pgm.exe"
if (-not (Test-Path $pgm)) { throw "quartus_pgm.exe not found at $pgm" }
$prev = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
& $pgm -c $Cable -m jtag -o "p;$Sof"
$code = $LASTEXITCODE
$ErrorActionPreference = $prev
if ($code -ne 0) { throw "quartus_pgm failed (exit $code)" }
Write-Host "Programming OK." -ForegroundColor Green
