# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Generate WGPU RTL from a GPU config and compile the DE0-Nano image.
#
# Usage:
#   .\scripts\build.ps1
#   .\scripts\build.ps1 -Config ..\..\..\src\python\configs\wgpu_de0_nano.json -ClockDivLog2 1
#   .\scripts\build.ps1 -Label lanes32 -QuartusRoot C:\altera_lite\25.1std
#
# -ClockDivLog2 N runs the GPU at CLOCK_50 / 2**N (default 1 = 25 MHz); the SDC
# reads the same value so TimeQuest checks the real clock. -Label copies the
# reports/.sof into build\<Label>\ so variants do not overwrite each other.
[CmdletBinding()]
param(
    [string] $Config = "",
    [ValidateRange(1, 8)]
    [int] $ClockDivLog2 = 1,
    [string] $Label = "",
    [string] $QuartusRoot = "C:\altera_lite\25.1std",
    [switch] $SkipGen,
    [switch] $SkipQuartus
)

$ErrorActionPreference = "Stop"
$DemoRoot = (Resolve-Path "$PSScriptRoot\..").Path
$RepoRoot = (Resolve-Path "$DemoRoot\..\..\..").Path
$QuartusDir = Join-Path $DemoRoot "quartus"
$RtlDir = Join-Path $QuartusDir "wgpu_rtl"
if ([string]::IsNullOrWhiteSpace($Config)) {
    $Config = Join-Path $RepoRoot "src\python\configs\wgpu_de0_nano.json"
}
$Config = (Resolve-Path $Config).Path
Write-Host "Config     : $Config"
Write-Host "GPU clock  : CLOCK_50 / $([math]::Pow(2, $ClockDivLog2))"

if (-not $SkipGen) {
    $env:PYTHONPATH = (Join-Path $RepoRoot "src\python")
    & python -m waugen gpu-generate --config $Config --out $RtlDir
    if ($LASTEXITCODE -ne 0) { throw "waugen gpu-generate failed (exit $LASTEXITCODE)" }
}
if ($SkipQuartus) { exit 0 }

$quartus_sh = Join-Path $QuartusRoot "quartus\bin64\quartus_sh.exe"
if (-not (Test-Path $quartus_sh)) { throw "quartus_sh.exe not found at $quartus_sh. Pass -QuartusRoot." }
foreach ($d in @("db", "incremental_db", "output_files")) {
    $p = Join-Path $QuartusDir $d
    if (Test-Path $p) { Remove-Item -Recurse -Force -LiteralPath $p }
}
$Qsf = Join-Path $QuartusDir "wgpu_de0_nano.qsf"
(Get-Content -Path $Qsf) |
    Where-Object { $_ -notmatch 'VERILOG_MACRO "WGPU_BOARD_CLOCK_DIVIDE_LOG2=' } |
    Set-Content -Encoding ASCII -Path $Qsf
$FlowTcl = Join-Path $QuartusDir "wgpu_flow.tcl"
@"
load_package flow
project_open -force -revision wgpu_de0_nano wgpu_de0_nano
set_global_assignment -name VERILOG_MACRO "WGPU_BOARD_CLOCK_DIVIDE_LOG2=$ClockDivLog2"
execute_flow -compile
project_close
"@ | Set-Content -Encoding ASCII $FlowTcl

Push-Location $QuartusDir
try {
    # Quartus prints a benign "TBBmalloc" line on stderr; do not let
    # ErrorActionPreference=Stop turn it into a failure -- use the exit code.
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $env:WGPU_BOARD_CLOCK_DIVIDE_LOG2 = "$ClockDivLog2"
    & $quartus_sh -t $FlowTcl
    $code = $LASTEXITCODE
    $ErrorActionPreference = $prev
    if ($code -ne 0) { throw "quartus_sh compile failed (exit $code)" }
} finally {
    Pop-Location
}

if (-not [string]::IsNullOrWhiteSpace($Label)) {
    $Out = Join-Path $DemoRoot "build\$Label"
    New-Item -ItemType Directory -Force -Path $Out | Out-Null
    foreach ($n in @("wgpu_de0_nano.sof", "wgpu_de0_nano.fit.summary", "wgpu_de0_nano.sta.summary",
                     "wgpu_de0_nano.fit.rpt", "wgpu_de0_nano.sta.rpt", "wgpu_de0_nano.map.rpt")) {
        $src = Join-Path $QuartusDir $n
        if (Test-Path $src) { Copy-Item -Force $src (Join-Path $Out $n) }
    }
    Copy-Item -Force (Join-Path $RtlDir "wgpu_program.json") (Join-Path $Out "wgpu_program.json")
}
Write-Host "Build OK." -ForegroundColor Green
