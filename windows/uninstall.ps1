# =====================================================================================
#  Arcanix MIRA - uninstall (Settings > Apps > Arcanix MIRA, or Start menu > Arcanix MIRA > Uninstall)
#
#  Removes: shortcuts, the auto-update task, the uninstall entry, the application folder
#           (program files, private Python, libraries, portable 7-Zip / Tesseract) and the setup
#           download cache.
#  Keeps:   your cases. Cases in Documents\Cases (or wherever you created them) are never touched.
#           A "cases" folder inside the install folder is kept too, unless -RemoveCases is given.
#  Not removed: Microsoft Edge WebView2 runtime and any tool that was installed with winget
#           (shared with other programs; remove them in Settings > Apps if you wish).
#
#    -Quiet         no questions
#    -RemoveCases   also delete <install folder>\cases and \demo_data
# =====================================================================================
param([switch]$Quiet, [switch]$RemoveCases, [string]$InstallDir = '', [switch]$Stage2)

$ErrorActionPreference = 'Continue'
$Data = Join-Path $env:LOCALAPPDATA 'CaseAnalyser'
New-Item -ItemType Directory -Force -Path $Data | Out-Null
$Log = Join-Path $Data 'uninstall.log'
function Say($m) { Write-Host $m; try { Add-Content -Path $Log -Value ((Get-Date -Format 's') + '  ' + $m) -Encoding UTF8 } catch {} }
function Finish($code) {
    if (-not $Quiet) { Write-Host ''; Read-Host 'Press Enter to close' | Out-Null }
    exit $code
}

if (-not $InstallDir) { $InstallDir = Split-Path -Parent $PSScriptRoot }
$Dir = $InstallDir.TrimEnd('\')

# safety: only ever delete a folder that really is an Arcanix MIRA installation
$looksRight = (Test-Path -LiteralPath (Join-Path $Dir 'windows\launch.pyw')) -and (Test-Path -LiteralPath (Join-Path $Dir 'analyser'))
if (-not $looksRight -or $Dir.Length -le 3 -or $Dir -eq $env:USERPROFILE -or $Dir -eq $env:SystemRoot) {
    Say "ERROR: $Dir is not an Arcanix MIRA installation - nothing was removed."
    Finish 1
}

# A script cannot delete the folder it is running from: continue from a copy in %TEMP%.
if (-not $Stage2) {
    if (-not $Quiet) {
        Write-Host ''
        Write-Host "  This removes Arcanix MIRA from $Dir"
        if ($RemoveCases) { Write-Host '  INCLUDING the cases and demo data stored inside that folder.' -ForegroundColor Yellow }
        else { Write-Host '  Your cases are kept.' }
        Write-Host ''
        $a = Read-Host '  Type YES to continue'
        if ($a -ne 'YES') { Write-Host '  Cancelled - nothing was removed.'; Finish 0 }
    }
    $copy = Join-Path $env:TEMP ('CaseAnalyser-uninstall-' + [Guid]::NewGuid().ToString('N') + '.ps1')
    Copy-Item -LiteralPath $PSCommandPath -Destination $copy -Force
    $argList = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$copy`"", '-Stage2', '-InstallDir', "`"$Dir`"")
    if ($Quiet) { $argList += '-Quiet' }
    if ($RemoveCases) { $argList += '-RemoveCases' }
    Set-Location $env:TEMP
    $p = Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') -ArgumentList $argList -PassThru -Wait
    Remove-Item -LiteralPath $copy -Force -ErrorAction SilentlyContinue
    exit $p.ExitCode
}

Set-Location $env:TEMP
Say "uninstalling Arcanix MIRA from $Dir"

# 1. stop the running application and updater (only processes started from this folder)
try {
    $procs = Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
        ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($Dir + '\', [StringComparison]::OrdinalIgnoreCase)) -or
        ($_.CommandLine -and $_.CommandLine.IndexOf($Dir + '\windows\', [StringComparison]::OrdinalIgnoreCase) -ge 0 -and $_.ProcessId -ne $PID -and
         $_.CommandLine -notlike '*uninstall.ps1*')
    }
    foreach ($x in $procs) { try { Stop-Process -Id $x.ProcessId -Force -ErrorAction Stop; Say "  stopped $($x.Name)" } catch {} }
    if ($procs) { Start-Sleep -Seconds 2 }
} catch {}

# 2. auto-update task
$task = 'Case Analyser Auto-Update'
try { Unregister-ScheduledTask -TaskName $task -Confirm:$false -ErrorAction Stop; Say '  removed the update task' } catch {}
& schtasks.exe /Delete /F /TN $task 2>&1 | Out-Null

# 3. shortcuts
# current names (Arcanix MIRA) and the former ones (Case Processor / Case Examiner, folder "Case Analyser")
$desk = [Environment]::GetFolderPath('Desktop')
$links = @(
    (Join-Path $desk 'Arcanix MIRA Process.lnk'),
    (Join-Path $desk 'Arcanix MIRA Examine.lnk'),
    (Join-Path $desk 'Case Processor.lnk'),
    (Join-Path $desk 'Case Examiner.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Startup')) 'Case Analyser Auto-Update.lnk')
)
foreach ($l in $links) { if (Test-Path -LiteralPath $l) { Remove-Item -LiteralPath $l -Force -ErrorAction SilentlyContinue } }
foreach ($name in @('Arcanix MIRA', 'Case Analyser')) {
    $sm = Join-Path $env:APPDATA ('Microsoft\Windows\Start Menu\Programs\' + $name)
    if (Test-Path -LiteralPath $sm) { Remove-Item -LiteralPath $sm -Recurse -Force -ErrorAction SilentlyContinue }
}
Say '  removed shortcuts'

# 4. application folder
$keep = @()
if (-not $RemoveCases) { $keep = @('cases') }
$failed = @()
foreach ($e in @(Get-ChildItem -LiteralPath $Dir -Force)) {
    if ($keep -contains $e.Name) {
        if (@(Get-ChildItem -LiteralPath $e.FullName -Force).Count -gt 0) { continue }
    }
    try { Remove-Item -LiteralPath $e.FullName -Recurse -Force -ErrorAction Stop } catch { $failed += $e.Name }
}
if (@(Get-ChildItem -LiteralPath $Dir -Force).Count -eq 0) {
    Remove-Item -LiteralPath $Dir -Force -ErrorAction SilentlyContinue
    Say '  removed the application folder'
} elseif ($failed.Count) {
    Say ("  ! could not remove: " + ($failed -join ', ') + " (in use?) - delete $Dir by hand after a restart")
} else {
    Say "  application files removed; your cases are kept in $Dir\cases"
}

# 5. registry entry, download cache
Remove-Item -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\CaseAnalyser' -Recurse -Force -ErrorAction SilentlyContinue
$cache = Join-Path $Data 'downloads'
if (Test-Path -LiteralPath $cache) { Remove-Item -LiteralPath $cache -Recurse -Force -ErrorAction SilentlyContinue }
foreach ($f in 'install-status.json', 'update-status.json', 'pending-deps') {
    $p = Join-Path $Data $f
    if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue }
}

Say 'Arcanix MIRA was removed. Cases in your Documents folder were not touched.'
Say "Log: $Log"
if ($failed.Count) { Finish 1 }
Finish 0
