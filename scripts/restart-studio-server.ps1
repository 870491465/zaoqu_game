param(
    [ValidateRange(1, 65534)]
    [int]$Port = $(if ($env:STUDIO_PORT) { [int]$env:STUDIO_PORT } else { 8765 }),
    [switch]$CheckOnly,
    [switch]$IfOutdated,
    [switch]$ResolvePort
)

$ErrorActionPreference = 'Stop'

function Get-StudioListeners {
    $listeners = @{}
    foreach ($line in (netstat.exe -ano -p tcp)) {
        if ($line -match '^\s*TCP\s+(?:127\.0\.0\.1|0\.0\.0\.0|\[::\]|\[::1\]):(\d+)\s+\S+\s+LISTENING\s+(\d+)\s*$') {
            $listeners[[int]$Matches[1]] = [int]$Matches[2]
        }
    }
    if ($LASTEXITCODE -ne 0) { throw 'Could not inspect the local ports.' }
    return $listeners
}

function Read-StudioJson([string]$Uri) {
    $responseFile = [IO.Path]::GetTempFileName()
    try {
        curl.exe --noproxy '*' --fail --silent --show-error --max-time 25 --output $responseFile $Uri
        if ($LASTEXITCODE -ne 0) { throw "Could not read $Uri." }
        return (Get-Content -LiteralPath $responseFile -Encoding UTF8 -Raw | ConvertFrom-Json)
    } finally {
        Remove-Item -LiteralPath $responseFile
    }
}

function Test-StudioListener([int]$Candidate, [hashtable]$Listeners) {
    $serverId = $Listeners[$Candidate]
    if (-not $serverId -or $serverId -ne $Listeners[($Candidate + 1)]) { return $false }
    $process = Get-Process -Id $serverId -ErrorAction SilentlyContinue
    if ($process.ProcessName -notin @('python', 'pythonw')) { return $false }
    $localPage = Join-Path (Split-Path -Parent $PSScriptRoot) 'web\index.html'
    $servedPage = [IO.Path]::GetTempFileName()
    try {
        curl.exe --noproxy '*' --fail --silent --max-time 3 --output $servedPage "http://127.0.0.1:$Candidate/"
        return ($LASTEXITCODE -eq 0 -and (Get-FileHash -LiteralPath $servedPage).Hash -eq (Get-FileHash -LiteralPath $localPage).Hash)
    } finally {
        Remove-Item -LiteralPath $servedPage -ErrorAction SilentlyContinue
    }
}

try {
    $listeners = Get-StudioListeners
    if ($ResolvePort) {
        $candidates = if ($PSBoundParameters.ContainsKey('Port') -or $env:STUDIO_PORT) { @($Port) }
                      else { 0..10 | ForEach-Object { 8765 + 2 * $_ } }
        $freePort = $null
        foreach ($candidate in $candidates) {
            if (Test-StudioListener $candidate $listeners) { Write-Output "$candidate running"; exit 0 }
            if (-not $freePort -and -not $listeners[$candidate] -and -not $listeners[($candidate + 1)]) {
                $freePort = $candidate
            }
        }
        if ($freePort) { Write-Output "$freePort available"; exit 0 }
        throw 'No available pair of ports for Zaoqu Studio. Check STUDIO_PORT or the local services.'
    }
    if (-not $listeners[$Port] -and -not $listeners[($Port + 1)]) { exit 0 }
    if (-not (Test-StudioListener $Port $listeners)) {
        throw "Ports $Port and $($Port + 1) do not belong to the same Studio instance."
    }
    $serverId = $listeners[$Port]
    $server = Get-Process -Id $serverId
    $url = "http://127.0.0.1:$Port"
    if ($IfOutdated) {
        $serverCode = Join-Path (Split-Path -Parent $PSScriptRoot) 'app.py'
        if ($server.StartTime.ToUniversalTime() -ge (Get-Item -LiteralPath $serverCode).LastWriteTimeUtc) {
            exit 0
        }
        Write-Host "Zaoqu Studio backend (PID $serverId) is older than app.py."
    }

    $jobs = Read-StudioJson "$url/api/jobs"
    $idleStages = @('product_draft', 'product_review', 'ui_reference_review', 'ui_review',
                    'production_review', 'review', 'done', 'blocked')
    $busyJobs = @($jobs | Where-Object { $_.status -notin $idleStages })
    if ($busyJobs.Count -gt 0) {
        throw "Wait for queued or running game tasks before restarting. Active projects: $($busyJobs.Count)."
    }
    $runtime = Read-StudioJson "$url/api/runtime"
    if ($runtime.mainAgent.state -notin @('idle', 'failed', 'completed')) {
        throw 'Wait for the current Agent task before restarting.'
    }
    $marketing = Read-StudioJson "$url/api/marketing"
    if (@($marketing.tasks | Where-Object { $_.status -in @('PLANNING', 'WRITING', 'REVISING') -or
            @($_.runs | Where-Object { $_.status -eq 'RUNNING' }).Count -gt 0 }).Count -gt 0) {
        throw 'Wait for the current marketing task before restarting.'
    }

    $current = Get-StudioListeners
    if ($current[$Port] -ne $serverId -or $current[($Port + 1)] -ne $serverId -or $server.HasExited) {
        throw 'The server changed while checking it. Run Restart-Studio.cmd again.'
    }
    if ($CheckOnly) {
        Write-Host "Verified idle Zaoqu Studio backend (PID $serverId)."
        exit 0
    }
    Stop-Process -InputObject $server
    if (-not $server.WaitForExit(10000)) {
        throw "Zaoqu Studio backend (PID $serverId) did not exit."
    }
    Write-Host "Stopped Zaoqu Studio backend (PID $serverId)."
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
