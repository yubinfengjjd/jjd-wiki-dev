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
#   scripts/launcher.ps1 -Stop           stop the resident server (identity-checked)
#   scripts/launcher.ps1 -Restart        stop then start fresh
#   scripts/launcher.ps1 -Port 8766      override port (passed to wiki.py serve --port)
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
    try {
        "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  $message" | Add-Content -LiteralPath $log -Encoding UTF8
    } catch { }
}

function Fail-Launcher([string]$message) {
    Write-Log "ERROR: $message"
    [Console]::Error.WriteLine($message)
    exit 1
}

function Get-StateFile([int]$p) {
    return (Join-Path ([System.IO.Path]::GetTempPath()) "rwiki-launcher-$p.json")
}

function Read-StateFile([int]$p) {
    $path = Get-StateFile $p
    if (-not (Test-Path -LiteralPath $path)) { return $null }
    try {
        return (Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json)
    } catch {
        return $null
    }
}

function Write-StateFile([int]$p, [int]$procId, $ctx, [string]$wikiRoot) {
    $path = Get-StateFile $p
    $payload = [ordered]@{
        pid        = $procId
        port       = $p
        wiki_py    = $ctx.Wiki
        wiki_root  = $wikiRoot
        started_at = (Get-Date).ToString('o')
    } | ConvertTo-Json -Compress
    try {
        Set-Content -LiteralPath $path -Value $payload -Encoding UTF8
    } catch { }
}

function Remove-StateFile([int]$p) {
    $path = Get-StateFile $p
    if (Test-Path -LiteralPath $path) {
        Remove-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
    }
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
    # Bypass system proxy explicitly so local 127.0.0.1 probes never route through HTTP_PROXY.
    try {
        $req = [System.Net.HttpWebRequest]::Create("http://127.0.0.1:$p/api/live/ops")
        $req.Method = 'GET'
        $req.Timeout = 3000
        $req.ReadWriteTimeout = 3000
        $req.Proxy = $null
        $resp = $req.GetResponse()
        try {
            if ([int]$resp.StatusCode -ne 200) { return $false }
            $reader = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
            try {
                $body = $reader.ReadToEnd()
            } finally {
                $reader.Dispose()
            }
            $data = $body | ConvertFrom-Json
            return ($null -ne $data.counts -and $null -ne $data.wiki_root)
        } finally {
            $resp.Close()
        }
    } catch {
        return $false
    }
}

function Wait-LiveOps([int]$p, [int]$timeoutSec = 60, $proc = $null) {
    $deadline = (Get-Date).AddSeconds($timeoutSec)
    while ((Get-Date) -lt $deadline) {
        if ($proc -and $proc.HasExited) { return $false }
        if (Test-LiveOps $p) { return $true }
        Start-Sleep -Milliseconds 300
    }
    return $false
}

function Get-ProcessCommandLine([int]$procId) {
    try {
        $cim = Get-CimInstance Win32_Process -Filter "ProcessId = $procId" -ErrorAction Stop
        if ($cim) {
            return [pscustomobject]@{
                Name        = [string]$cim.Name
                CommandLine = [string]$cim.CommandLine
            }
        }
    } catch {
        try {
            $wmi = Get-WmiObject Win32_Process -Filter "ProcessId = $procId" -ErrorAction Stop
            if ($wmi) {
                return [pscustomobject]@{
                    Name        = [string]$wmi.Name
                    CommandLine = [string]$wmi.CommandLine
                }
            }
        } catch { }
    }
    return $null
}

function Test-IsWikiProcess([int]$procId, [int]$p) {
    $info = Get-ProcessCommandLine $procId
    $cmd = if ($info) { $info.CommandLine } else { "" }
    $name = if ($info) { $info.Name } else { "" }

    # Primary check: command line explicitly runs wiki.py serve.
    if ($cmd -and ($cmd -imatch 'wiki\.py') -and ($cmd -imatch '(^|\s)serve(\s|$)')) {
        return $true
    }
    # Secondary check: live /api/live/ops identity matches AND process is a Python worker (handles restricted cmdline read).
    if ($name -imatch '^python' -and (Test-LiveOps $p)) {
        return $true
    }
    return $false
}

function Get-ListeningPids([int]$p) {
    $listening = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue
    if (-not $listening) { return @() }
    return @($listening | Select-Object -ExpandProperty OwningProcess -Unique | Where-Object { $_ -gt 0 })
}

function Stop-WikiServer([int]$p) {
    $pids = @(Get-ListeningPids $p)
    $state = Read-StateFile $p
    if ($pids.Count -eq 0 -and $state -and $state.pid) {
        $statePid = [int]$state.pid
        $alive = Get-Process -Id $statePid -ErrorAction SilentlyContinue
        if ($alive) {
            if (Test-IsWikiProcess $statePid $p) {
                $pids = @($statePid)
            } else {
                # Stale PID file pointing at a reused unrelated PID; drop file without killing.
                Remove-StateFile $p
                return $true
            }
        } else {
            Remove-StateFile $p
            return $true
        }
    }

    if ($pids.Count -eq 0) {
        Remove-StateFile $p
        return $true
    }

    # Verify EVERY owning process BEFORE terminating any of them.
    foreach ($procId in $pids) {
        if (-not (Test-IsWikiProcess $procId $p)) {
            $info = Get-ProcessCommandLine $procId
            $desc = if ($info) { "$($info.Name) [$($info.CommandLine)]" } else { "pid=$procId" }
            throw "Refusing to stop unrelated process on port $p (pid=$procId, $desc); not a research-wiki server."
        }
    }

    foreach ($procId in $pids) {
        Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
        Write-Log "stopped verified research-wiki server pid=$procId port=$p"
    }
    $deadline = (Get-Date).AddSeconds(5)
    while ((Get-Date) -lt $deadline -and (Test-Port $p)) {
        Start-Sleep -Milliseconds 150
    }
    Remove-StateFile $p
    return $true
}

function Start-WikiServer($ctx, [int]$p, [string]$wikiRoot) {
    $serverArgs = @('-X', 'utf8', ('"' + $ctx.Wiki + '"'), '--config', ('"' + $ctx.ConfigPath + '"'))
    if ($wikiRoot) {
        $serverArgs += @('--wiki-root', ('"' + $wikiRoot.TrimEnd('\') + '"'))
    }
    $serverArgs += @('serve', '--no-browser', '--port', "$p")
    $proc = Start-Process -FilePath $ctx.Python -ArgumentList $serverArgs -PassThru -WindowStyle Hidden
    Write-StateFile $p $proc.Id $ctx $wikiRoot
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
    $port = if ($PSBoundParameters.ContainsKey('Port')) { $Port } else { $ctx.Port }
    if ($port -lt 1 -or $port -gt 65535) { throw "Invalid port $port; expected 1..65535." }
    $wikiRoot = if ($WikiRoot) { $WikiRoot } else { $ctx.WikiRoot }
} catch {
    Fail-Launcher "bootstrap failed: $($_.Exception.Message)"
}

$url = "http://127.0.0.1:$port/"
Write-Log "--- launcher mode=$(if ($Stop) { 'stop' } elseif ($Restart) { 'restart' } else { 'daemon' }) port=$port"

if ($Stop -or $Restart) {
    try {
        [void](Stop-WikiServer $port)
    } catch {
        Fail-Launcher $_.Exception.Message
    }
    if ($Stop) { Write-Log 'stop complete'; exit 0 }
}

if (Test-Port $port) {
    if (Test-LiveOps $port) {
        Write-Log "port $port already listening (verified research-wiki): reuse resident server"
    } else {
        Fail-Launcher "Port $port is already in use by an unrelated process (not research-wiki)."
    }
} else {
    $proc = Start-WikiServer $ctx $port $wikiRoot
    if (-not (Wait-LiveOps $port 60 $proc)) {
        if ($proc -and -not $proc.HasExited) {
            Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
        }
        Remove-StateFile $port
        Fail-Launcher "research-wiki server failed to become ready on port $port within 60s."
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
