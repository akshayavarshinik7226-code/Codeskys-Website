# Local Codeskys server control for START-CODESKYS.bat / STOP-CODESKYS.bat.
#   status  exit 0 = Codeskys answers on the port, 1 = the port is free, 2 = another program holds the port
#   wait    wait up to 60 s for /api/health; exit 0 when it answers, 1 with diagnostics when it does not
#   stop    stop the Codeskys server (its window, launcher and interpreter) and nothing else
param([Parameter(Mandatory)][ValidateSet("status", "wait", "stop")][string]$Action, [int]$Port = 5000)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$PidFile = Join-Path $Root "instance-local\codeskys.pid"
$Health = "http://127.0.0.1:$Port/api/health"

function Test-Health {
    try { $null = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 $Health; return $true } catch { return $false }
}
function Get-Listener {
    Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
}
# Every process of the Codeskys server: the window's cmd, the venv launcher and the interpreter all carry
# tools\local_server.py in their command line.
function Get-ServerProcesses {
    @(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*tools\local_server.py*" })
}

switch ($Action) {
    "status" {
        if (Test-Health) { exit 0 }
        $l = Get-Listener
        if ($l) {
            $p = Get-CimInstance Win32_Process -Filter "ProcessId=$($l.OwningProcess)"
            Write-Host "Port $Port is already used by another program: $($p.Name) (PID $($l.OwningProcess))."
            Write-Host "Close that program, or stop it with: taskkill /PID $($l.OwningProcess)"
            exit 2
        }
        exit 1
    }
    "wait" {
        for ($i = 0; $i -lt 60; $i++) {
            if (Test-Health) { exit 0 }
            if ($i -gt 5 -and -not (Get-ServerProcesses | Where-Object Name -eq "python.exe")) {
                Write-Host "The Codeskys server stopped during startup. Its error is shown in the 'Codeskys server' window."
                exit 1
            }
            Start-Sleep -Seconds 1
        }
        Write-Host "Codeskys did not answer on $Health within 60 seconds. See the 'Codeskys server' window."
        exit 1
    }
    "stop" {
        $procs = Get-ServerProcesses
        if (-not $procs) {
            Remove-Item $PidFile -ErrorAction SilentlyContinue
            Write-Host "Codeskys is not running."
            exit 0
        }
        # Stop each top-most server process with its children (taskkill /T), so no window or launcher is left behind.
        $ids = $procs.ProcessId
        foreach ($p in $procs | Where-Object { $ids -notcontains $_.ParentProcessId }) {
            & taskkill.exe /PID $p.ProcessId /T /F | Out-Null
        }
        Start-Sleep -Seconds 1
        Remove-Item $PidFile -ErrorAction SilentlyContinue
        if (Get-ServerProcesses) { Write-Host "Some Codeskys processes could not be stopped."; exit 1 }
        Write-Host "Codeskys stopped."
        exit 0
    }
}
