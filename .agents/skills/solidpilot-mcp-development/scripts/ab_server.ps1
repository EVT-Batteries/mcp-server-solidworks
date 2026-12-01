<#
.SYNOPSIS
  Switch the running SolidPilot execution server to another build, for an A/B benchmark.

.DESCRIPTION
  Stops the running server, starts -Exe (default: the repository's bin/Debug exe), waits for
  /health and prints the PID, the exe path and the active document. SOLIDWORKS and its open
  documents are not touched. Run nothing else against SOLIDWORKS while switching, and switch
  only between calls (never while a start_job runs).

.EXAMPLE
  .\ab_server.ps1 -Exe $env:TEMP\sp_old\SolidworksExecution.exe   # the kept previous build
  .\ab_server.ps1                                                  # back to bin/Debug
#>
param([string]$Exe = "")
$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..\..\..")).Path
if (-not $Exe) { $Exe = Join-Path $repo "execution\solidworks\SolidworksExecution\bin\Debug\SolidworksExecution.exe" }
if (-not (Test-Path $Exe)) { throw "no exe at $Exe" }

Get-Process SolidworksExecution -ErrorAction SilentlyContinue | Stop-Process
Start-Sleep -Seconds 1
Start-Process -FilePath $Exe -WorkingDirectory (Split-Path -Parent $Exe) -WindowStyle Hidden
$h = $null
for ($i = 0; $i -lt 30 -and -not $h; $i++) {
    Start-Sleep -Seconds 1
    try { $h = Invoke-RestMethod http://localhost:5000/health -TimeoutSec 2 } catch { }
}
if (-not $h) { throw "server did not answer /health within 30 s" }
$p = Get-Process SolidworksExecution | Select-Object -First 1
"pid {0}  {1}  active document: {2}" -f $p.Id, $p.Path, $h.activeDocument
