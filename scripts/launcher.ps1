# Resident launcher for the research-wiki UI (Item #76).
# The server is a resident daemon: this script only ensures it is running and
# opens the browser. Closing the browser NEVER kills the server; a second launch
# reuses the live server for a 0 ms open. Use -Stop / -Restart to manage it.
#
# Deployed copy lives at E:\research-wiki\tools\launcher.ps1 and auto-detects
# machine-paths.ps1 next to it. Standalone use (this worktree) resolves Python,
# wiki.py and config.json relative to the repository root; -WikiRoot or the
# RWIKI_WIKI_ROOT env var redirects the served vault.
#
#   scripts/launcher.ps1                 ensure daemon + open browser, exit
#   scripts/launcher.ps1 -NoBrowser      ensure daemon only (headless keep-alive)
#   scripts/launcher.ps1 -Daemon         same as default (explicit resident mode)
#   scripts/launcher.ps1 -Stop           stop the resident server
#   scripts/launcher.ps1 -Restart        stop then start fresh
#   scripts/launcher.ps1 -Port 8766      override port
#   scripts/launcher.ps1 -WikiRoot X:\w  serve a different vault checkout

[CmdletBinding()]
param(
    [switch]$Daemon,
    [switch]$Stop,
    [switch]$Restart,
    [switch]$NoBrowser,
    [string]$WikiRoot = "",
    [int]$Port = 0
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$log = Join-Path $root '.launcher.log'

function Write-Log($message) {
    "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  $message" | Add-Content -LiteralPath $log -Encoding UTF8
}

function Resolve-LauncherContext {
    <#
    Returns [pscustomobject]@{ Python; Wiki; ConfigPath; Port; WikiRoot }
    Prefer machine-paths.ps1 (deployed vault copy); else walk repo ancestors.
    #>
    $machinePaths = Join-Path $PSScriptRoot 'machine-paths.ps1'
    if (Test-Path -LiteralPath $machinePaths) {
        . $machinePaths
        $machine = Get-RWikiMachine
        Set-RWikiEnvironment $machine
        return [pscustomobject]@{
            Python     = $machine.Python
            Wiki       = $machine.Wiki
            ConfigPath = $machine.ConfigPath
            Port       = $(if ($machine.Config.port) { [int]$machine.Config.port } else { 8765 })
            WikiRoot   = $env:RWIKI_WIKI_ROOT
        }
    }
    $wiki = Join-Path $root 'skills\research-wiki\wiki.py'
    if (-not (Test-Path -LiteralPath $wiki)) {
        throw "wiki.py not found at $wiki and no machine-paths.ps1 next to launcher."
    }
    $configPath = $env:RWIKI_CONFIG
    if (-not $configPath) {
        $candidate = Join-Path $root 'skills\research-wiki\config.json'
        if (Test-Path -LiteralPath $candidate) { $configPath = $candidate }
    }
    if (-not $configPath) {
        throw 'No config.json: set RWIKI_CONFIG or run the deployed copy with machine-paths.ps1.'
    }
    $python = $env:RWIKI_PYTHON
    if (-not $python) {
        $probe = $root
        while ($probe -and -not $python) {
            $cand = Join-Path $probe 'wiki-python\Scripts\python.exe'
            if (Test-Path -LiteralPath $cand) { $python = $cand; break }
            $probe = Split-Path -Parent $probe
        }
    }
    if (-not $python) { $python = 'python' }
    $port = 8765
    try {
        $cfg = Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($cfg.port) { $port = [int]$cfg.port }
    } catch { }
    return [pscustomobject]@{
        Python     = $python
        Wiki       = $wiki
        ConfigPath = $configPath
        Port       = $port
        WikiRoot   = $env:RWIKI_WIKI_ROOT
    }
}

function Test-Port([int]$p) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $task = $client.ConnectAsync('127.0.0.1', $p)
        if (-not $task.Wait(300)) { return $false }
        return $client.Connected
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

function Test-LiveOps([int]$p) {
    try {
        $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$p/api/live/ops" `
            -UseBasicParsing -TimeoutSec 3 -ErrorAction Stop
        return ($resp.StatusCode -eq 200)
    } catch {
        return $false
    }
}

function Wait-LiveOps([int]$p, [int]$timeoutSec = 60) {
    $deadline = (Get-Date).AddSeconds($timeoutSec)
    while ((Get-Date) -lt $deadline) {
        if (Test-LiveOps $p) { return $true }
        Start-Sleep -Milliseconds 300
    }
    return $false
}

function Stop-WikiServer([int]$p) {
    $listening = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue
    $pids = @()
    if ($listening) { $pids += ($listening | Select-Object -ExpandProperty OwningProcess -Unique) }
    foreach ($procId in ($pids | Select-Object -Unique)) {
        Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
        Write-Log "stopped resident server pid=$procId"
    }
}

function Start-WikiServer($ctx, [int]$p, [string]$wikiRoot) {
    $serverArgs = @('-X', 'utf8', ('"' + $ctx.Wiki + '"'), '--config', ('"' + $ctx.ConfigPath + '"'))
    if ($wikiRoot) {
        $serverArgs += @('--wiki-root', ('"' + $wikiRoot.TrimEnd('\') + '"'))
    }
    $serverArgs += @('serve', '--no-browser')
    $proc = Start-Process -FilePath $ctx.Python -ArgumentList $serverArgs -PassThru -WindowStyle Hidden
    Write-Log "server started: pid=$($proc.Id) port=$p config=$($ctx.ConfigPath)"
    return $proc
}

function Find-Browser {
    $candidates = @(
        'C:\Program Files\Google\Chrome\Application\chrome.exe',
        'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
        'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
        'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
    )
    foreach ($path in $candidates) {
        if (Test-Path -LiteralPath $path) { return $path }
    }
    return $null
}

try {
    $ctx = Resolve-LauncherContext
    $port = if ($Port -gt 0) { $Port } else { $ctx.Port }
    if ($port -lt 1 -or $port -gt 65535) { throw 'Invalid port; expected 1..65535.' }
    $wikiRoot = if ($WikiRoot) { $WikiRoot } else { $ctx.WikiRoot }
} catch {
    Write-Log "bootstrap failed: $($_.Exception.Message)"
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}

$url = "http://127.0.0.1:$port/"
Write-Log "--- launcher mode=$(if ($Stop) { 'stop' } elseif ($Restart) { 'restart' } else { 'daemon' }) port=$port"

if ($Stop -or $Restart) {
    Stop-WikiServer $port
    if ($Stop) { Write-Log 'stop complete'; exit 0 }
}

if (Test-Port $port) {
    Write-Log "port $port already listening: reuse resident server"
} else {
    $proc = Start-WikiServer $ctx $port $wikiRoot
    if (-not (Wait-LiveOps $port 60)) {
        if ($proc.HasExited) {
            Write-Log 'server exited during startup'
        } elseif (Test-Port $port) {
            Write-Log 'server listening but /api/live/ops not ready within 60s; keeping it'
        } else {
            Write-Log 'server did not come up'
            Stop-WikiServer $port
            exit 1
        }
    } else {
        Write-Log 'server ready (/api/live/ops 200)'
    }
}

if ($NoBrowser) { Write-Log 'NoBrowser: done'; exit 0 }

$browserExe = Find-Browser
if ($browserExe) {
    # Resident mode: the server outlives this window. Reuse the user's default
    # browser profile so closing the window never stops the daemon.
    Start-Process -FilePath $browserExe -ArgumentList "$url" | Out-Null
    Write-Log "browser opened: $browserExe"
} else {
    Start-Process $url | Out-Null
    Write-Log 'browser opened via shell default'
}
exit 0
