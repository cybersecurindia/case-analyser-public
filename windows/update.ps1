# =====================================================================================
#  Case Analyser - background updater (run by the "Case Analyser Auto-Update" task every
#  15 minutes and at sign-in, hidden). Also available as Start menu > Case Analyser >
#  "Update Case Analyser now" (runs with -Show).
#
#  1. fetch GitHub main; if nothing new -> exit quietly
#  2. reset the install to the new version (your cases, demo data, .venv and tools are kept)
#  3. install new/changed Python libraries (retried next run if files are locked)
#  4. run the quick test suite at low priority
#  5. Windows notification: what changed + test result; status in %LOCALAPPDATA%\CaseAnalyser
# =====================================================================================
param([switch]$Show, [switch]$Force)

$ErrorActionPreference = 'Continue'
$Dir  = Split-Path -Parent $PSScriptRoot
$Data = Join-Path $env:LOCALAPPDATA 'CaseAnalyser'
New-Item -ItemType Directory -Force -Path $Data | Out-Null
$Log        = Join-Path $Data 'update.log'
$StatusFile = Join-Path $Data 'update-status.json'
$PendingDeps = Join-Path $Data 'pending-deps'

function Log($m) {
    $line = (Get-Date -Format 's') + '  ' + $m
    Add-Content -Path $Log -Value $line -Encoding UTF8
    if ($Show) { Write-Host $m }
}
function Toast($title, $text) {
    try {
        [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
        [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
        $t = [Security.SecurityElement]::Escape($title)
        $b = [Security.SecurityElement]::Escape($text)
        $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
        $xml.LoadXml("<toast><visual><binding template='ToastGeneric'><text>$t</text><text>$b</text></binding></visual></toast>")
        $appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
        [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show(
            [Windows.UI.Notifications.ToastNotification]::new($xml))
    } catch { Log "notification failed: $($_.Exception.Message)" }
}
function Done($code) {
    if ($Show) { Write-Host ''; Read-Host 'Press Enter to close' | Out-Null }
    exit $code
}

# one updater at a time
$mutex = New-Object System.Threading.Mutex($false, 'Local\CaseAnalyserUpdate')
if (-not $mutex.WaitOne(0)) { Log 'another update is running - skipped'; Done 0 }

try {
    [System.Diagnostics.Process]::GetCurrentProcess().PriorityClass = 'BelowNormal'
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
    $git = (Get-Command git -ErrorAction SilentlyContinue).Source
    if (-not $git) { $git = "$env:ProgramFiles\Git\cmd\git.exe" }
    if (-not (Test-Path $git)) { Log 'git not found - run the installer again'; Done 1 }
    $py = Join-Path $Dir '.venv\Scripts\python.exe'
    Set-Location $Dir

    & $git fetch -q origin main 2>&1 | Out-Null
    if ($LASTEXITCODE) { Log 'offline or GitHub unreachable - will retry'; Done 0 }
    $old = (& $git rev-parse HEAD).Trim()
    $new = (& $git rev-parse origin/main).Trim()
    if ($old -eq $new -and -not (Test-Path $PendingDeps) -and -not $Force) {
        if ($Show) { Log 'Already up to date.' }
        Done 0
    }

    $summary = ''
    if ($old -ne $new) {
        $changed  = & $git diff --name-only $old $new
        $subjects = & $git log --format='- %s' "$old..$new"
        & $git reset -q --hard origin/main
        if ($LASTEXITCODE) { Log 'could not apply the update (files in use?) - will retry'; Done 1 }
        $short = (& $git log -1 --format='%h').Trim()
        Log "updated $($old.Substring(0,7)) -> $short"
        $subjects | ForEach-Object { Log "  $_" }
        if ($changed -match '^requirements') { New-Item -ItemType File -Force -Path $PendingDeps | Out-Null }
        $first = ($subjects | Select-Object -First 1)
        if ($first) { $summary = $first.TrimStart('- ') }
        $n = @($subjects).Count
        if ($n -gt 1) { $summary += " (+$($n - 1) more)" }
    }

    if (Test-Path $PendingDeps) {
        Log 'installing new libraries...'
        & $py -m pip install -q --disable-pip-version-check -r (Join-Path $Dir 'requirements.txt') 2>&1 | ForEach-Object { Log "  pip: $_" }
        if ($LASTEXITCODE -eq 0) {
            Remove-Item $PendingDeps -Force
            $dev = Join-Path $Dir 'requirements-dev.txt'
            if (Test-Path $dev) { & $py -m pip install -q --disable-pip-version-check -r $dev 2>&1 | Out-Null }
            Log 'libraries up to date'
        } else {
            Log 'library install failed (Case Analyser open?) - will retry next run'
            Toast 'Case Analyser update waiting' 'Close Case Processor and Case Examiner so the update can finish installing.'
            Done 1
        }
    }

    Log 'running quick tests...'
    $out = & $py -m pytest -q -x -m 'not slow' -p no:cacheprovider 2>&1
    $last = ($out | Where-Object { $_ -match 'passed|failed|error' } | Select-Object -Last 1)
    $testsOk = ($LASTEXITCODE -eq 0)
    Log "tests: $last"
    if (-not $testsOk) { $out | Select-Object -Last 40 | ForEach-Object { Log "  $_" } }

    $status = [ordered]@{
        updated_at = (Get-Date).ToString('s')
        version    = (& $git log -1 --format='%h %s').Trim()
        tests_ok   = $testsOk
        tests      = "$last"
    }
    $status | ConvertTo-Json | Set-Content -Path $StatusFile -Encoding UTF8

    $running = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
               Where-Object { $_.CommandLine -match 'launch\.pyw|analyser' }
    $restart = if ($running) { ' Restart Case Processor/Examiner to use it.' } else { '' }
    if ($testsOk) {
        Toast 'Case Analyser updated' ("$summary" + $restart).Trim()
    } else {
        Toast 'Case Analyser updated - tests FAILED' "$last. Details: $Log"
    }
    Done 0
}
finally {
    $mutex.ReleaseMutex() | Out-Null
}
