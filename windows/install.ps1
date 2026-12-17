# =====================================================================================
#  Case Analyser - one-step install / repair / auto-update setup for Windows 10/11
#
#  Run this ONE line in PowerShell (Start menu -> type "PowerShell" -> Enter):
#
#    irm https://raw.githubusercontent.com/cybersecurindia/case-analyser-public/main/windows/install.ps1 | iex
#
#  - No administrator rights needed (Windows may ask permission while installing tools).
#  - Safe to run again at any time: it repairs/updates the installation and keeps your cases.
#  - Installs: Git, Python, Tesseract OCR, 7-Zip (only if missing), the Case Analyser code,
#    its Python libraries, OCR language data (English + Hindi), Start-menu/desktop shortcuts
#    and a background task that keeps Case Analyser up to date automatically.
#  - Optional overrides: $env:CA_DIR (install folder), $env:CA_REPO (git URL).
# =====================================================================================

$ErrorActionPreference = 'Stop'
$ProgressPreference    = 'SilentlyContinue'

$CA_Dir  = if ($env:CA_DIR)  { $env:CA_DIR }  else { 'C:\CaseAnalyser' }
$CA_Repo = if ($env:CA_REPO) { $env:CA_REPO } else { 'https://github.com/cybersecurindia/case-analyser-public.git' }
$CA_Data = Join-Path $env:LOCALAPPDATA 'CaseAnalyser'
New-Item -ItemType Directory -Force -Path $CA_Data | Out-Null
$LogFile = Join-Path $CA_Data 'install.log'
try { Start-Transcript -Path $LogFile -Append | Out-Null } catch {}

function Step($n, $m) { Write-Host ''; Write-Host "[$n/7] $m" -ForegroundColor Cyan }
function Ok($m)   { Write-Host "      OK  $m" -ForegroundColor Green }
function Info($m) { Write-Host "      $m" -ForegroundColor Gray }
function Warn($m) { Write-Host "      !   $m" -ForegroundColor Yellow }
function Fail($m) {
    Write-Host ''
    Write-Host "  SETUP STOPPED: $m" -ForegroundColor Red
    Write-Host "  Full log: $LogFile" -ForegroundColor Red
    try { Stop-Transcript | Out-Null } catch {}
    throw $m
}
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
                [Environment]::GetEnvironmentVariable('Path', 'User')
}
function Install-Pkg($id, $name) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Fail "winget is missing. Install 'App Installer' from the Microsoft Store, then run this again."
    }
    Info "installing $name - approve the Windows prompt if one appears..."
    & winget install -e --id $id --silent --accept-source-agreements --accept-package-agreements | Out-Host
    Refresh-Path
}
function First-Existing([string[]]$paths) {
    foreach ($p in $paths) { if ($p -and (Test-Path $p)) { return $p } }
    return $null
}
function Find-Git {
    $g = Get-Command git -ErrorAction SilentlyContinue
    if ($g) { return $g.Source }
    return First-Existing @("$env:ProgramFiles\Git\cmd\git.exe", "$env:LOCALAPPDATA\Programs\Git\cmd\git.exe")
}
function Find-Python {
    foreach ($v in '312', '313', '311') {
        $p = First-Existing @("$env:ProgramFiles\Python$v\python.exe", "$env:LOCALAPPDATA\Programs\Python\Python$v\python.exe")
        if ($p) { return $p }
    }
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in '3.12', '3.13', '3.11') {
            try {
                $e = & py "-$v" -c "import sys; print(sys.executable)" 2>$null
                if ($LASTEXITCODE -eq 0 -and $e) { return ($e | Select-Object -First 1).Trim() }
            } catch {}
        }
    }
    $c = Get-Command python -ErrorAction SilentlyContinue
    if ($c -and $c.Source -notlike '*WindowsApps*') {
        try {
            $e = & $c.Source -c "import sys; print(sys.executable if sys.version_info >= (3, 11) else '')" 2>$null
            if ($e) { return ($e | Select-Object -First 1).Trim() }
        } catch {}
    }
    return $null
}
function Find-Tesseract {
    return First-Existing @("$env:ProgramFiles\Tesseract-OCR\tesseract.exe",
                            "${env:ProgramFiles(x86)}\Tesseract-OCR\tesseract.exe",
                            "$env:LOCALAPPDATA\Programs\Tesseract-OCR\tesseract.exe")
}
function Find-7Zip {
    $p = First-Existing @("$env:ProgramFiles\7-Zip\7z.exe", "${env:ProgramFiles(x86)}\7-Zip\7z.exe")
    if ($p) { return $p }
    $c = Get-Command 7z -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    return $null
}

Write-Host ''
Write-Host '  Case Analyser - installer' -ForegroundColor White
Write-Host "  Folder: $CA_Dir" -ForegroundColor Gray
Set-Location $env:USERPROFILE

# ------------------------------------------------------------------ 1. tools
Step 1 'Checking required tools (Git, Python, Tesseract OCR, 7-Zip)'
Refresh-Path
$git = Find-Git
if (-not $git) { Install-Pkg 'Git.Git' 'Git'; $git = Find-Git }
if (-not $git) { Fail 'Git could not be installed. Install it from https://git-scm.com and run this again.' }
Ok "Git: $git"

$python = Find-Python
if (-not $python) { Install-Pkg 'Python.Python.3.12' 'Python 3.12'; $python = Find-Python }
if (-not $python) { Fail 'Python 3.11+ could not be found or installed. Install Python 3.12 from python.org and run this again.' }
Ok "Python: $python"

$tess = Find-Tesseract
if (-not $tess) { Install-Pkg 'UB-Mannheim.TesseractOCR' 'Tesseract OCR'; $tess = Find-Tesseract }
if ($tess) { Ok "Tesseract OCR: $tess" } else { Warn 'Tesseract OCR not installed - scanned PDFs will not be OCR''d until it is.' }

$sz = Find-7Zip
if (-not $sz) { Install-Pkg '7zip.7zip' '7-Zip'; $sz = Find-7Zip }
if ($sz) { Ok "7-Zip: $sz" } else { Warn '7-Zip not installed - RAR/CAB/ISO archives will show as unsupported until it is.' }

# ------------------------------------------------------------------ 2. code
Step 2 'Getting the latest Case Analyser code'
$backup = $null
if (Test-Path (Join-Path $CA_Dir '.git')) {
    & $git -C $CA_Dir remote set-url origin $CA_Repo
    & $git -C $CA_Dir fetch -q origin main
    if ($LASTEXITCODE) { Fail 'Could not download updates from GitHub - check the internet connection.' }
    & $git -C $CA_Dir reset -q --hard origin/main
    Ok 'updated existing installation'
} else {
    if (Test-Path $CA_Dir) {
        $backup = "$CA_Dir.old-" + (Get-Date -Format 'yyyyMMdd-HHmmss')
        try { Rename-Item -Path $CA_Dir -NewName (Split-Path $backup -Leaf) }
        catch { Fail "Could not move the old $CA_Dir aside. Close Case Analyser and any window or terminal open inside that folder, then run this again." }
        Info "previous folder kept as $backup"
    }
    & $git clone -q $CA_Repo $CA_Dir
    if ($LASTEXITCODE) { Fail 'Could not download Case Analyser from GitHub - check the internet connection.' }
    if ($backup) {
        foreach ($k in 'cases', 'demo_data', '.venv', 'tools') {
            $src = Join-Path $backup $k
            if ((Test-Path $src) -and -not (Test-Path (Join-Path $CA_Dir $k))) {
                Move-Item -Path $src -Destination (Join-Path $CA_Dir $k)
                Info "kept your $k"
            }
        }
    }
    Ok 'downloaded'
}
$rev = (& $git -C $CA_Dir log -1 --format='%h %s') | Select-Object -First 1
Info "version: $rev"

# ------------------------------------------------------------------ 3. python env
Step 3 'Python environment and libraries (first time: 3-6 minutes)'
$venv   = Join-Path $CA_Dir '.venv'
$venvPy = Join-Path $venv 'Scripts\python.exe'
$pipOk = $false
if (Test-Path $venvPy) { & $venvPy -m pip --version *> $null; $pipOk = ($LASTEXITCODE -eq 0) }
if (-not $pipOk) {
    if (Test-Path $venv) { Remove-Item -Recurse -Force $venv }
    Info 'creating environment...'
    & $python -m venv --without-pip $venv
    if ($LASTEXITCODE -or -not (Test-Path $venvPy)) { Fail 'Could not create the Python environment.' }
    $gp = Join-Path $env:TEMP 'get-pip.py'
    try {
        Invoke-WebRequest -UseBasicParsing -Uri 'https://bootstrap.pypa.io/get-pip.py' -OutFile $gp
        & $venvPy $gp -q --no-warn-script-location
    } catch {
        & $venvPy -m ensurepip --upgrade --default-pip
    }
    & $venvPy -m pip --version *> $null
    if ($LASTEXITCODE) { Fail 'pip could not be installed into the environment.' }
}
& $venvPy -m pip install -q --disable-pip-version-check --upgrade pip
Info 'installing libraries...'
& $venvPy -m pip install --disable-pip-version-check -q -r (Join-Path $CA_Dir 'requirements.txt')
if ($LASTEXITCODE) { Fail 'Installing the Python libraries failed - see the messages above.' }
$dev = Join-Path $CA_Dir 'requirements-dev.txt'
if (Test-Path $dev) { & $venvPy -m pip install --disable-pip-version-check -q -r $dev | Out-Null }
Ok 'libraries installed'

# ------------------------------------------------------------------ 4. OCR data
Step 4 'OCR language data (English + Hindi)'
$td = Join-Path $CA_Dir 'tools\tessdata'
New-Item -ItemType Directory -Force -Path $td | Out-Null
foreach ($l in 'eng', 'hin', 'osd') {
    $f = Join-Path $td "$l.traineddata"
    if ((Test-Path $f) -and ((Get-Item $f).Length -lt 100000)) { Remove-Item $f -Force }
    if (-not (Test-Path $f)) {
        try {
            Invoke-WebRequest -UseBasicParsing -Uri "https://raw.githubusercontent.com/tesseract-ocr/tessdata/main/$l.traineddata" -OutFile $f
            if ((Get-Item $f).Length -lt 100000) { Remove-Item $f -Force; throw 'incomplete' }
        } catch { Warn "could not download $l language data ($_)" }
    }
}
Ok 'language data ready'

# ------------------------------------------------------------------ 5. shortcuts
Step 5 'Start-menu and desktop shortcuts'
$pyw     = Join-Path $venv 'Scripts\pythonw.exe'
$launch  = Join-Path $CA_Dir 'windows\launch.pyw'
$icons   = Join-Path $CA_Dir 'packaging\icons'
function Find-Icon($pattern) {
    if (Test-Path $icons) {
        $i = Get-ChildItem -Path $icons -Filter $pattern -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($i) { return $i.FullName }
    }
    return $null
}
$shell   = New-Object -ComObject WScript.Shell
$startMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Case Analyser'
New-Item -ItemType Directory -Force -Path $startMenu | Out-Null
$desktop = [Environment]::GetFolderPath('Desktop')
function New-Link($path, $target, $arguments, $icon, $desc) {
    $s = $shell.CreateShortcut($path)
    $s.TargetPath = $target
    $s.Arguments = $arguments
    $s.WorkingDirectory = $CA_Dir
    $s.Description = $desc
    if ($icon) { $s.IconLocation = $icon }
    $s.Save()
}
$procIcon = Find-Icon '*proc*.ico'
$examIcon = Find-Icon '*exam*.ico'
foreach ($dir in @($startMenu, $desktop)) {
    New-Link (Join-Path $dir 'Case Processor.lnk') $pyw "`"$launch`" processor" $procIcon 'Create cases and process evidence'
    New-Link (Join-Path $dir 'Case Examiner.lnk')  $pyw "`"$launch`" examiner"  $examIcon 'Examine and analyse cases'
}
New-Link (Join-Path $startMenu 'Update Case Analyser now.lnk') 'powershell.exe' `
    "-NoProfile -ExecutionPolicy Bypass -File `"$CA_Dir\windows\update.ps1`" -Show" $null 'Download and install the latest version now'
New-Link (Join-Path $startMenu 'Case Analyser folder.lnk') $CA_Dir '' $null 'Open the Case Analyser folder'
Ok 'shortcuts created (Start menu > Case Analyser, and on the desktop)'

# ------------------------------------------------------------------ 6. auto-update
Step 6 'Automatic updates (every 15 minutes and at sign-in)'
$vbs = Join-Path $CA_Dir 'windows\update-hidden.vbs'
$taskName = 'Case Analyser Auto-Update'
$registered = $false
try {
    $action   = New-ScheduledTaskAction -Execute 'wscript.exe' -Argument "`"$vbs`""
    $atLogon  = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
    $every    = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 15)
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
                    -ExecutionTimeLimit (New-TimeSpan -Hours 1) -MultipleInstances IgnoreNew
    $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger @($atLogon, $every) -Settings $settings `
        -Principal $principal -Description 'Keeps Case Analyser up to date from GitHub.' -Force | Out-Null
    $registered = $true
    Ok 'scheduled task registered'
} catch {
    Info "full scheduled task not allowed ($($_.Exception.Message)) - using fallback"
}
if (-not $registered) {
    & schtasks.exe /Create /F /TN $taskName /SC MINUTE /MO 15 /TR "wscript.exe `"$vbs`"" | Out-Null
    $startup = [Environment]::GetFolderPath('Startup')
    New-Link (Join-Path $startup 'Case Analyser Auto-Update.lnk') 'wscript.exe' "`"$vbs`"" $null 'Update Case Analyser at sign-in'
    Ok 'update every 15 minutes + at sign-in (fallback mode)'
}

# ------------------------------------------------------------------ 7. check
Step 7 'Final check'
Set-Location $CA_Dir
& $venvPy -c "import analyser.api.app, analyser.ingest, analyser.extract; print('      engine OK')"
if ($LASTEXITCODE) { Fail 'The engine failed to load - see the messages above.' }
& $venvPy -c "from analyser.api.routes.system import _archives as a; r=a(); r.pop('tools', None); m=[k for k,v in r.items() if not v]; print('      archives: all supported' if not m else '      archives missing: ' + ', '.join(m))"
$status = @{ installed_at = (Get-Date).ToString('s'); version = $rev; dir = $CA_Dir } | ConvertTo-Json
Set-Content -Path (Join-Path $CA_Data 'install-status.json') -Value $status -Encoding UTF8

Write-Host ''
Write-Host '  Case Analyser is installed.' -ForegroundColor Green
Write-Host '  Open "Case Processor" or "Case Examiner" from the desktop or Start menu.' -ForegroundColor Green
Write-Host '  Updates now install automatically - you will get a Windows notification each time.' -ForegroundColor Green
Write-Host ''
Set-Location $env:USERPROFILE
try { Stop-Transcript | Out-Null } catch {}
