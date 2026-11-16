# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Build a DE0-Nano CW stress image from CWs/stress/mesh_stress.cw (or another
# compile-cw-compatible kernel) and optionally override the board grid.
#
# Usage:
#   .\scripts\build_cw_stress.ps1
#   .\scripts\build_cw_stress.ps1 -GridX 4 -GridY 4
#   .\scripts\build_cw_stress.ps1 -QuartusRoot C:\intelFPGA_lite\23.1std
#   .\scripts\build_cw_stress.ps1 -GridX 2 -GridY 4 -ClockDivLog2 3 -Label div8
#   .\scripts\build_cw_stress.ps1 -Topology matrix -StationProgram
#
# -ClockDivLog2 N runs the WAU/JTAG domain at CLOCK_50 / 2**N (default 4 =
# 3.125 MHz); the SDC reads the same value, so TimeQuest checks the real clock.
# -Topology overrides device.highway.topology (default: the config's, i.e.
# `lines`); -StationProgram enables compiler.station_program (the fast path).
# -Label suffixes every build artifact so variants do not overwrite each other.
[CmdletBinding()]
param(
    [int] $GridX = 4,
    [int] $GridY = 3,
    [int] $FlowId = 90,
    [int] $ProgramId = 90,
    [int] $LaneParallelism = 2,
    [int] $MaxInFlight = 2,
    [int] $ProgramReplicas = 2,
    [int] $ProgramMaxParallelFlows = 1,
    [int] $ProgramPriority = 4,
    [string] $ProgramLoadBalance = "least_busy",
    [string] $PlacementPolicy = "balance",
    [string] $LoweringProfile = "throughput_optimized",
    [string] $QuartusRoot = "C:\altera_standard\25.1std",
    [string] $ProgramFile = "",
    [string] $BaseConfig = "",
    [ValidateRange(1, 8)]
    [int] $ClockDivLog2 = 4,
    [ValidateSet("", "lines", "chain", "matrix")]
    [string] $Topology = "",
    [switch] $StationProgram,
    # Keep the base config's own flows/programs (e.g. the div/mod probe in
    # host\config\wau_de0_nano_cw_div_probe_base.json) next to the CW flow.
    [switch] $KeepBaseFlows,
    [string] $Label = "",
    [switch] $SkipGen,
    [switch] $SkipQuartus
)

$ErrorActionPreference = "Stop"

$DemoRoot = (Resolve-Path "$PSScriptRoot\..").Path
$RepoRoot = (Resolve-Path "$DemoRoot\..\..\..").Path
$QuartusDir = Join-Path $DemoRoot "quartus"
$WauRtlDir = Join-Path $QuartusDir "wau_rtl"
$BuildDir = Join-Path $DemoRoot "build"

if ([string]::IsNullOrWhiteSpace($ProgramFile)) {
    $ProgramFile = (Join-Path $RepoRoot "CWs\stress\mesh_stress.cw")
}
if ([string]::IsNullOrWhiteSpace($BaseConfig)) {
    $BaseConfig = (Join-Path $DemoRoot "host\config\wau_de0_nano_cw_stress_base.json")
}

$ProgramFile = (Resolve-Path $ProgramFile).Path
$BaseConfig = (Resolve-Path $BaseConfig).Path

$Stem = "cw_stress_${GridX}x${GridY}"
if (-not [string]::IsNullOrWhiteSpace($Label)) { $Stem = "${Stem}_${Label}" }
$GridBaseCfg = Join-Path $BuildDir "${Stem}_base.json"
$MergedCfg = Join-Path $BuildDir "${Stem}_merged.json"
$GenOutDir = Join-Path $BuildDir "${Stem}_generated"
$FlowTcl = Join-Path $BuildDir "${Stem}_flow.tcl"
$ReportDir = Join-Path $BuildDir "${Stem}_quartus"
$LatestCfg = Join-Path $BuildDir "wau_de0_nano_cw_stress_last.json"

Write-Host "Repo root  : $RepoRoot"
Write-Host "Demo root  : $DemoRoot"
Write-Host "Quartus    : $QuartusRoot"
Write-Host "Program    : $ProgramFile"
Write-Host "Base config: $BaseConfig"
Write-Host "Grid       : ${GridX}x${GridY}"
Write-Host "WAU clock  : CLOCK_50 / $([math]::Pow(2, $ClockDivLog2)) (ClockDivLog2=$ClockDivLog2)"
Write-Host "Topology   : $(if ($Topology) { $Topology } else { '(config default)' })"
Write-Host "Fast path  : $([bool]$StationProgram)"

if (-not $SkipGen) {
    $env:PYTHONPATH = (Join-Path $RepoRoot "src\python")
    New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null

    Write-Host "`n[1/5] validate CW template" -ForegroundColor Cyan
    & python -m waugen cw-lint --program-file $ProgramFile --compile-template
    if ($LASTEXITCODE -ne 0) { throw "cw-lint failed (exit $LASTEXITCODE)" }

    Write-Host "`n[2/5] materialize board base config (${GridX}x${GridY})" -ForegroundColor Cyan
    $baseObj = Get-Content -Raw -Path $BaseConfig | ConvertFrom-Json
    $baseObj.device.grid.x = $GridX
    $baseObj.device.grid.y = $GridY
    $baseObj.project = "wau_de0_nano_cw_stress"
    $baseObj.output_module_name = "wau_top"
    if (-not $KeepBaseFlows) {
        $baseObj.flows = @()
        $baseObj.programs = @()
    }
    if ($Topology) {
        if (-not $baseObj.device.PSObject.Properties['highway']) {
            $baseObj.device | Add-Member -NotePropertyName highway -NotePropertyValue ([pscustomobject]@{})
        }
        $baseObj.device.highway | Add-Member -Force -NotePropertyName topology -NotePropertyValue $Topology
    }
    if ($StationProgram) {
        $baseObj.compiler | Add-Member -Force -NotePropertyName station_program `
            -NotePropertyValue ([pscustomobject]@{ enabled = $true })
    }
    $baseObj | ConvertTo-Json -Depth 100 | Set-Content -Encoding ASCII $GridBaseCfg

    Write-Host "`n[3/5] compile-cw merge" -ForegroundColor Cyan
    & python -m waugen compile-cw `
        --program-file $ProgramFile `
        --flow-id $FlowId `
        --name "cw_stress_flow_${GridX}x${GridY}" `
        --entry "0,0" `
        --max-in-flight $MaxInFlight `
        --lane-parallelism $LaneParallelism `
        --placement-policy $PlacementPolicy `
        --lowering-profile $LoweringProfile `
        --base-config $GridBaseCfg `
        --out-config $MergedCfg `
        --replace-existing `
        --program-id $ProgramId `
        --program-name "cw_stress_program_${GridX}x${GridY}" `
        --program-priority $ProgramPriority `
        --program-replicas $ProgramReplicas `
        --program-max-parallel-flows $ProgramMaxParallelFlows `
        --program-load-balance $ProgramLoadBalance
    if ($LASTEXITCODE -ne 0) { throw "compile-cw failed (exit $LASTEXITCODE)" }

    Write-Host "`n[4/5] validate merged config" -ForegroundColor Cyan
    & python -m waugen validate --config $MergedCfg
    if ($LASTEXITCODE -ne 0) { throw "waugen validate failed (exit $LASTEXITCODE)" }

    Write-Host "`n[5/5] generate RTL" -ForegroundColor Cyan
    New-Item -ItemType Directory -Force -Path $GenOutDir | Out-Null
    & python -m waugen generate --config $MergedCfg --out $GenOutDir --summary
    if ($LASTEXITCODE -ne 0) { throw "waugen generate failed (exit $LASTEXITCODE)" }

    Copy-Item -Force $MergedCfg $LatestCfg

    Write-Host "  syncing generated RTL into $WauRtlDir"
    New-Item -ItemType Directory -Force -Path $WauRtlDir | Out-Null
    $needed = @(
        "wau_defs.vh",
        "wau_operation_alu.v",
        "wau_neighbor_forward.v",
        "wau_highway_router.v",
        "wau_highway_mesh.v",
        "wau_highway_contract.v",
        "wau_core_station.v",
        "wau_core.v",
        "wau_coordinator.v",
        "wau_host_mmio.v",
        "wau_top.v",
        # Generated timing exceptions (multi-cycle ALU ops), read by the QSF.
        "wau_timing.sdc"
    )
    foreach ($f in $needed) {
        $src = Join-Path $GenOutDir $f
        if (-not (Test-Path $src)) { throw "Generator did not produce $f at $src" }
        Copy-Item -Force $src (Join-Path $WauRtlDir $f)
    }
} else {
    Write-Host "[1/5] -SkipGen: leaving merged config / wau_rtl as-is" -ForegroundColor DarkGray
}

if ($SkipQuartus) {
    Write-Host "`nQuartus compile skipped." -ForegroundColor DarkGray
    exit 0
}

$quartus_sh = Join-Path $QuartusRoot "quartus\bin64\quartus_sh.exe"
if (-not (Test-Path $quartus_sh)) {
    throw "quartus_sh.exe not found at $quartus_sh. Pass -QuartusRoot."
}

Write-Host "`n[quartus] cleaning previous Quartus work dirs" -ForegroundColor Cyan
$cleanupTargets = @(
    (Join-Path $QuartusDir "db"),
    (Join-Path $QuartusDir "incremental_db"),
    (Join-Path $QuartusDir "output_files")
)
foreach ($target in $cleanupTargets) {
    if (Test-Path $target) {
        Remove-Item -Recurse -Force -LiteralPath $target
    }
}

# The flow below records exactly one WAU_BOARD_CLOCK_DIVIDE_LOG2 macro in the
# QSF. Drop any value a previous build left behind first: VERILOG_MACRO is a
# multi-value assignment, so stale values would otherwise accumulate and the
# last one would silently override the divider this build asked for.
$QsfPath = Join-Path $QuartusDir "wau_de0_nano_basic.qsf"
(Get-Content -Path $QsfPath) |
    Where-Object { $_ -notmatch 'VERILOG_MACRO "WAU_BOARD_CLOCK_DIVIDE_LOG2=' } |
    Set-Content -Encoding ASCII -Path $QsfPath

@"
load_package flow
project_open -force -revision wau_de0_nano_basic wau_de0_nano_basic
set_global_assignment -name VERILOG_MACRO "WAU_BOARD_CLOCK_DIVIDE_LOG2=$ClockDivLog2"
execute_flow -compile
project_close
"@ | Set-Content -Encoding ASCII $FlowTcl

Push-Location $QuartusDir
try {
    Write-Host "`n[quartus] quartus_sh -t $FlowTcl" -ForegroundColor Cyan
    # Quartus 25.1's quartus_sh prints a harmless "TBBmalloc: skip allocation..."
    # line to stderr at startup. Under ErrorActionPreference=Stop, PowerShell 5.1
    # turns that native stderr into a terminating error and aborts before the
    # compile runs, so relax the preference around the native call and rely on the
    # real process exit code instead.
    $prevEAP = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    # Read by wau_de0_nano_basic.sdc so WAU_CLK matches the RTL divider.
    $env:WAU_BOARD_CLOCK_DIVIDE_LOG2 = "$ClockDivLog2"
    & $quartus_sh -t $FlowTcl
    $quartusExit = $LASTEXITCODE
    $ErrorActionPreference = $prevEAP
    if ($quartusExit -ne 0) { throw "quartus_sh execute_flow -compile failed (exit $quartusExit)" }
}
finally {
    Pop-Location
}

New-Item -ItemType Directory -Force -Path $ReportDir | Out-Null
$artifacts = @(
    "wau_de0_nano_basic.sof",
    "wau_de0_nano_basic.flow.rpt",
    "wau_de0_nano_basic.fit.summary",
    "wau_de0_nano_basic.sta.summary",
    "wau_de0_nano_basic.sta.rpt",
    "wau_de0_nano_basic.map.summary",
    "wau_de0_nano_basic.pin",
    "wau_de0_nano_basic.qsf",
    "wau_de0_nano_basic.done"
)
foreach ($name in $artifacts) {
    $src = Join-Path $QuartusDir $name
    if (Test-Path $src) {
        Copy-Item -Force $src (Join-Path $ReportDir $name)
    }
}

$sof = Join-Path $QuartusDir "wau_de0_nano_basic.sof"
if (Test-Path $sof) {
    Write-Host "`nBuild OK: $sof" -ForegroundColor Green
    Write-Host "Archived reports: $ReportDir" -ForegroundColor Green
} else {
    Write-Host "Build completed but $sof was not produced." -ForegroundColor Yellow
}
