<#
.SYNOPSIS
  Build the SolidPilot execution server: compile check, then (optionally) into bin/Debug.

.DESCRIPTION
  -Check (default): compile into a scratch folder; the running server keeps running.
  -Install: compile check first, then stop the running server and build into bin/Debug (the
   adapter starts the new exe on its next call). Stops at the first compile error.
  -KeepPrevious <dir>: before -Install, copy the current bin/Debug into <dir> (the "old" exe of
   an A/B; start it with ab_server.ps1 -Exe <dir>\SolidworksExecution.exe).
  Prints the compiler errors and the output exe; exit code 1 on a failed build.

.EXAMPLE
  .\build.ps1                       # compile check only
  .\build.ps1 -Install -KeepPrevious $env:TEMP\sp_old
#>
param(
    [switch]$Install,
    [string]$KeepPrevious = "",
    [string]$CheckDir = (Join-Path $env:TEMP "solidpilot_build_check")
)
$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..\..\..")).Path
$sln = Join-Path $repo "execution\solidworks\SolidworksExecution.sln"
$bin = Join-Path $repo "execution\solidworks\SolidworksExecution\bin\Debug"

$msb = $env:MSBUILD
if (-not $msb) {
    $vswhere = Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio\Installer\vswhere.exe"
    if (Test-Path $vswhere) {
        $msb = & $vswhere -latest -products * -requires Microsoft.Component.MSBuild -find "MSBuild\**\Bin\MSBuild.exe" | Select-Object -First 1
    }
}
if (-not $msb -or -not (Test-Path $msb)) { throw "MSBuild not found: set MSBUILD to MSBuild.exe" }

function Invoke-Build([string[]]$extra) {
    $out = & $msb $sln /t:Build /p:Configuration=Debug /v:minimal /nologo @extra 2>&1
    # Write-Host, not output: anything a function outputs becomes part of its return value.
    $out | Where-Object { $_ -match " error |->" } | ForEach-Object { Write-Host "$_".Trim() }
    return [bool](($LASTEXITCODE -eq 0) -and -not ($out -match " error "))
}

$ok = Invoke-Build @("/p:OutDir=$CheckDir\")
if (-not $ok) { Write-Host "compile check FAILED (bin/Debug untouched)"; exit 1 }
if (-not $Install) { Write-Host "compile check passed ($CheckDir)"; exit 0 }

if ($KeepPrevious) {
    if (Test-Path $KeepPrevious) { Remove-Item $KeepPrevious -Recurse -Force }
    Copy-Item $bin $KeepPrevious -Recurse
    Write-Host "previous build kept in $KeepPrevious"
}
Get-Process SolidworksExecution -ErrorAction SilentlyContinue | Stop-Process
Start-Sleep -Seconds 1
$ok = Invoke-Build @()
if (-not $ok) { Write-Host "build into bin/Debug FAILED"; exit 1 }
Write-Host "installed into $bin (the adapter starts it on its next call)"
