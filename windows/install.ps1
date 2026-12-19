# =====================================================================================
#  Arcanix MIRA - install / repair for Windows 10/11 (64-bit). No administrator rights needed.
#
#  Normally run by CaseAnalyserSetup.exe / CaseExaminerSetup.exe (see docs/INSTALLER.md), or with ONE line
#  in PowerShell (Start menu -> type "PowerShell" -> Enter):
#
#    irm https://raw.githubusercontent.com/cybersecurindia/case-analyser-public/main/windows/install.ps1 | iex
#
#  What it does (safe to run again at any time = repair; your cases are kept):
#    1. application files  - git when the folder is already a git checkout, otherwise a source zip from GitHub
#                            (Git is NOT required and is never installed)
#    2. private Python 3.12 in <folder>\runtime\python (no system Python, no PATH change);
#       an existing system Python is used only when that download is not possible
#    3. Python libraries in <folder>\.venv
#    4. 7-Zip and Tesseract OCR as portable copies in <folder>\tools (existing installations are reused;
#       winget is the last resort)
#    5. OCR language data (English, Hindi, orientation)
#    6. Microsoft Edge WebView2 runtime (only if missing)
#    7. shortcuts, uninstall entry, automatic updates (unless pinned), edition.txt
#
#  Parameters (-File mode) and the matching environment variables (for "irm | iex"):
#    -Edition full|reader   CA_EDITION        full = MIRA Process + MIRA Examine, reader = free MIRA Examine
#    -InstallDir <folder>   CA_DIR            default C:\CaseAnalyser
#    -Ref <ref>             CA_REF            branch, tag or commit to install; given explicitly = pinned
#    -PayloadDir <folder>   CA_PAYLOAD        pre-downloaded files (offline bundle)
#    -NoAutoUpdate          CA_NO_AUTOUPDATE  no update task; the installed version stays fixed
#    -NoShortcuts           CA_NO_SHORTCUTS   no desktop shortcuts
#    -Quiet                 CA_QUIET          never start the application
#    -Launch                CA_LAUNCH         start the application when finished
#                           CA_REPO           https://github.com/<owner>/<name>
# =====================================================================================
param(
    [string]$Edition = '',
    [string]$InstallDir = '',
    [string]$Ref = '',
    [string]$PayloadDir = '',
    [switch]$NoAutoUpdate,
    [switch]$NoShortcuts,
    [switch]$Quiet,
    [switch]$Launch
)

$ErrorActionPreference = 'Stop'
$ProgressPreference    = 'SilentlyContinue'
$CA_FileMode = [bool]$PSCommandPath      # false when run through "irm | iex"

# Pinned downloads. windows\versions.json is the master copy (tests keep both identical); a versions.json
# next to this script or named by CA_VERSIONS replaces this built-in list.
$CA_BuiltinVersions = @'
{
  "schema": 1,
  "files": {
    "python": {
      "version": "3.12.10",
      "file": "python.3.12.10.nupkg",
      "url": "https://api.nuget.org/v3-flatcontainer/python/3.12.10/python.3.12.10.nupkg",
      "sha256": "0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8",
      "min_size": 12000000
    },
    "sevenzr": {
      "version": "25.01",
      "file": "7zr.exe",
      "url": "https://github.com/ip7z/7zip/releases/download/25.01/7zr.exe",
      "sha256": "27cbe3d5804ad09e90bbcaa916da0d5c3b0be9462d0e0fb6cb54be5ed9030875",
      "min_size": 400000
    },
    "sevenzip": {
      "version": "25.01",
      "file": "7z2501-x64.exe",
      "url": "https://github.com/ip7z/7zip/releases/download/25.01/7z2501-x64.exe",
      "sha256": "78afa2a1c773caf3cf7edf62f857d2a8a5da55fb0fff5da416074c0d28b2b55f",
      "min_size": 1200000
    },
    "tesseract": {
      "version": "5.4.0.20240606",
      "file": "tesseract-ocr-w64-setup-5.4.0.20240606.exe",
      "url": "https://github.com/UB-Mannheim/tesseract/releases/download/v5.4.0.20240606/tesseract-ocr-w64-setup-5.4.0.20240606.exe",
      "sha256": "c885fff6998e0608ba4bb8ab51436e1c6775c2bafc2559a19b423e18678b60c9",
      "min_size": 40000000
    },
    "tessdata_eng": {
      "version": "4.1.0",
      "file": "eng.traineddata",
      "url": "https://raw.githubusercontent.com/tesseract-ocr/tessdata/4.1.0/eng.traineddata",
      "sha256": "daa0c97d651c19fba3b25e81317cd697e9908c8208090c94c3905381c23fc047",
      "min_size": 20000000
    },
    "tessdata_hin": {
      "version": "4.1.0",
      "file": "hin.traineddata",
      "url": "https://raw.githubusercontent.com/tesseract-ocr/tessdata/4.1.0/hin.traineddata",
      "sha256": "cc76d09fa4fed1c7a4674046e25e63760d0c9bfdce390a52113462c34a556ee6",
      "min_size": 1000000
    },
    "tessdata_osd": {
      "version": "4.1.0",
      "file": "osd.traineddata",
      "url": "https://raw.githubusercontent.com/tesseract-ocr/tessdata/4.1.0/osd.traineddata",
      "sha256": "e19f2ae860792fdf372cf48d8ce70ae5da3c4052962fe22e9de1f680c374bb0e",
      "min_size": 8000000
    },
    "webview2": {
      "version": "evergreen",
      "file": "MicrosoftEdgeWebview2Setup.exe",
      "url": "https://go.microsoft.com/fwlink/p/?LinkId=2124703",
      "sha256": "",
      "min_size": 500000
    },
    "webview2_offline": {
      "version": "evergreen",
      "file": "MicrosoftEdgeWebView2RuntimeInstallerX64.exe",
      "url": "https://go.microsoft.com/fwlink/?linkid=2124701",
      "sha256": "",
      "min_size": 50000000
    }
  }
}
'@

function CA-Flag($switchValue, $envValue) {
    if ($switchValue) { return $true }
    return ($envValue -and ($envValue -ne '0') -and ($envValue -ne 'false'))
}
if (-not $Edition)    { $Edition = $env:CA_EDITION }
if (-not $Edition)    { $Edition = 'full' }
$Edition = $Edition.ToLower()
if (-not $InstallDir) { $InstallDir = $env:CA_DIR }
if (-not $InstallDir) { $InstallDir = 'C:\CaseAnalyser' }
if (-not $Ref)        { $Ref = $env:CA_REF }
$CA_RefExplicit = [bool]$Ref
if (-not $Ref)        { $Ref = 'main' }
if (-not $PayloadDir) { $PayloadDir = $env:CA_PAYLOAD }
$CA_NoAutoUpdate = CA-Flag $NoAutoUpdate $env:CA_NO_AUTOUPDATE
$CA_NoShortcuts  = CA-Flag $NoShortcuts  $env:CA_NO_SHORTCUTS
$CA_Quiet        = CA-Flag $Quiet        $env:CA_QUIET
$CA_Launch       = (CA-Flag $Launch $env:CA_LAUNCH) -and -not $CA_Quiet

$CA_Dir  = $InstallDir.TrimEnd('\')
$CA_Repo = if ($env:CA_REPO) { $env:CA_REPO } else { 'https://github.com/cybersecurindia/case-analyser-public' }
$CA_Repo = ($CA_Repo.TrimEnd('/')) -replace '\.git$', ''
$CA_Data = Join-Path $env:LOCALAPPDATA 'CaseAnalyser'
$CA_Cache = Join-Path $CA_Data 'downloads'
New-Item -ItemType Directory -Force -Path $CA_Cache | Out-Null
$LogFile = Join-Path $CA_Data 'install.log'
try { Start-Transcript -Path $LogFile -Append | Out-Null } catch {}
try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch {}

$CA_Steps = 9
function Step($n, $pct, $m) { Write-Host ''; Write-Host ("[{0}/{1} {2,3}%] {3}" -f $n, $CA_Steps, $pct, $m) -ForegroundColor Cyan }
function Ok($m)   { Write-Host "      OK  $m" -ForegroundColor Green }
function Info($m) { Write-Host "      $m" -ForegroundColor Gray }
function Warn($m) { Write-Host "      !   $m" -ForegroundColor Yellow }
function Fail($m) { throw "CA-SETUP: $m" }
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
                [Environment]::GetEnvironmentVariable('Path', 'User')
}
function First-Existing([string[]]$paths) {
    foreach ($p in $paths) { if ($p -and (Test-Path -LiteralPath $p)) { return $p } }
    return $null
}

# Runs a program and returns its exit code. Output (stdout and stderr) is shown indented, or hidden with
# -Silent. Never throws: Windows PowerShell 5.1 would otherwise stop on the first line a tool writes to stderr.
function Invoke-Tool {
    param([string]$Exe, [string[]]$Arguments = @(), [switch]$Silent)
    $ErrorActionPreference = 'Continue'
    $code = 1
    try {
        $global:LASTEXITCODE = 0
        & $Exe @Arguments 2>&1 | ForEach-Object { if (-not $Silent) { Write-Host "        $_" } }
        $code = $LASTEXITCODE
    } catch {
        if (-not $Silent) { Write-Host "        $($_.Exception.Message)" }
        $code = 1
    }
    return $code
}
# Runs a program and returns its stdout lines as one trimmed string ('' on failure).
function Get-ToolOutput {
    param([string]$Exe, [string[]]$Arguments = @())
    $ErrorActionPreference = 'Continue'
    $text = ''
    try {
        $global:LASTEXITCODE = 0
        $lines = & $Exe @Arguments 2>&1 | Where-Object { $_ -isnot [System.Management.Automation.ErrorRecord] }
        if ($LASTEXITCODE -eq 0 -and $lines) { $text = (@($lines) -join "`n").Trim() }
    } catch { $text = '' }
    return $text
}
function Winget-Install($id, $name) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Warn "winget is not available - $name was not installed"
        return
    }
    Info "installing $name with winget - approve the Windows prompt if one appears..."
    Invoke-Tool 'winget' @('install', '-e', '--id', $id, '--silent', '--accept-source-agreements', '--accept-package-agreements') | Out-Null
    Refresh-Path
}

# ------------------------------------------------------------------ downloads
function Test-FileOk([string]$path, $spec) {
    if (-not (Test-Path -LiteralPath $path)) { return $false }
    if ((Get-Item -LiteralPath $path).Length -lt [long]$spec.min_size) { return $false }
    if ($spec.sha256) {
        $h = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash
        if ($h -ne ([string]$spec.sha256).ToUpper()) { return $false }
    }
    return $true
}
function Download-To([string]$url, [string]$dest) {
    $part = "$dest.part"
    foreach ($try in 1, 2, 3) {
        try {
            if (Test-Path -LiteralPath $part) { Remove-Item -LiteralPath $part -Force }
            Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $part
            if ((Test-Path -LiteralPath $part) -and ((Get-Item -LiteralPath $part).Length -gt 0)) {
                Move-Item -LiteralPath $part -Destination $dest -Force
                return $true
            }
        } catch {
            Info "download attempt $try failed: $($_.Exception.Message)"
            Start-Sleep -Seconds (2 * $try)
        }
    }
    $curl = Join-Path $env:SystemRoot 'System32\curl.exe'
    if (Test-Path -LiteralPath $curl) {
        Info 'trying again with curl...'
        $rc = Invoke-Tool $curl @('-L', '--fail', '--silent', '--show-error', '--retry', '2', '-o', $part, $url)
        if ($rc -eq 0 -and (Test-Path -LiteralPath $part)) {
            Move-Item -LiteralPath $part -Destination $dest -Force
            return $true
        }
    }
    if (Test-Path -LiteralPath $part) { Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue }
    return $false
}
# Returns the local path of a pinned file (offline payload -> download cache -> internet), or $null.
# Every file is checked for a sane size and, when versions.json has one, its SHA-256.
function Get-File([string]$key) {
    $spec = $CA_Versions.files.$key
    if (-not $spec) { Warn "versions.json has no entry '$key'"; return $null }
    if ($PayloadDir) {
        $p = Join-Path $PayloadDir $spec.file
        if (Test-Path -LiteralPath $p) {
            if (Test-FileOk $p $spec) { Info "using offline copy of $($spec.file)"; return $p }
            Warn "offline copy of $($spec.file) is damaged or not the pinned version - ignored"
        }
    }
    $dest = Join-Path $CA_Cache $spec.file
    if (Test-FileOk $dest $spec) { return $dest }
    if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Force }
    Info ("downloading {0} (about {1:N0} MB)..." -f $spec.file, [math]::Max(1, [math]::Round([long]$spec.min_size / 1MB)))
    if (-not (Download-To $spec.url $dest)) { Warn "could not download $($spec.file)"; return $null }
    if (-not (Test-FileOk $dest $spec)) {
        Warn "$($spec.file): the download is incomplete or its SHA-256 checksum does not match - discarded"
        Remove-Item -LiteralPath $dest -Force -ErrorAction SilentlyContinue
        return $null
    }
    return $dest
}

# >>> shared-source-swap  (this block is identical in install.ps1 and update.ps1; tests check it)
$CA_Keep = @('.venv', 'tools', 'runtime', 'cases', 'demo_data', 'edition.txt', 'pinned.txt', 'source.json', '.git')
function Expand-ZipTo([string]$zip, [string]$dest) {
    $ErrorActionPreference = 'Stop'
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Recurse -Force }
    [System.IO.Compression.ZipFile]::ExtractToDirectory($zip, $dest)
}
# Replaces the application files in $dir with the content of a GitHub source zip. User data ($CA_Keep) is
# never touched; only entries that belong to the application (present in the new version, or listed in
# $previous = the entries of the version being replaced) are swapped. All moves are renames on one volume;
# if any of them fails (a file is in use) everything is moved back and an error is thrown.
# Returns the list of top-level entries now installed.
function Install-SourceZip([string]$zip, [string]$dir, [string[]]$previous) {
    $ErrorActionPreference = 'Stop'
    $stamp = Get-Date -Format 'yyyyMMddHHmmss'
    $stage = Join-Path $dir ".stage-$stamp"
    $old   = Join-Path $dir ".old-$stamp"
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    Expand-ZipTo $zip $stage
    $root = $stage
    $kids = @(Get-ChildItem -LiteralPath $stage -Force)
    if ($kids.Count -eq 1 -and $kids[0].PSIsContainer) { $root = $kids[0].FullName }
    if (-not (Test-Path -LiteralPath (Join-Path $root 'analyser')) -or
        -not (Test-Path -LiteralPath (Join-Path $root 'requirements.txt'))) {
        Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
        throw 'the downloaded archive is not an Arcanix MIRA source archive'
    }
    $new = @(Get-ChildItem -LiteralPath $root -Force | Where-Object { $CA_Keep -notcontains $_.Name })
    $newNames = @($new | ForEach-Object { $_.Name })
    $moved  = New-Object System.Collections.ArrayList
    $placed = New-Object System.Collections.ArrayList
    New-Item -ItemType Directory -Force -Path $old | Out-Null
    try {
        foreach ($e in @(Get-ChildItem -LiteralPath $dir -Force)) {
            if ($CA_Keep -contains $e.Name) { continue }
            if ($e.Name -like '.stage-*' -or $e.Name -like '.old-*') { continue }
            if (($newNames -notcontains $e.Name) -and ($previous -notcontains $e.Name)) { continue }
            Move-Item -LiteralPath $e.FullName -Destination (Join-Path $old $e.Name)
            [void]$moved.Add($e.Name)
        }
        foreach ($e in $new) {
            Move-Item -LiteralPath $e.FullName -Destination (Join-Path $dir $e.Name)
            [void]$placed.Add($e.Name)
        }
    } catch {
        $reason = $_.Exception.Message
        foreach ($n in $placed) { Remove-Item -LiteralPath (Join-Path $dir $n) -Recurse -Force -ErrorAction SilentlyContinue }
        foreach ($n in $moved)  { Move-Item -LiteralPath (Join-Path $old $n) -Destination (Join-Path $dir $n) -ErrorAction SilentlyContinue }
        Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $old -Recurse -Force -ErrorAction SilentlyContinue
        throw "could not replace the application files (close MIRA Process / MIRA Examine and try again): $reason"
    }
    Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $old -Recurse -Force -ErrorAction SilentlyContinue
    return $newNames
}
# Commit id of a branch/tag/commit on GitHub ('' when it cannot be determined, e.g. offline).
function Get-RemoteSha([string]$repo, [string]$ref) {
    try {
        $api = ($repo -replace '^https://github\.com/', 'https://api.github.com/repos/') + "/commits/$ref"
        $r = Invoke-WebRequest -UseBasicParsing -Uri $api -Headers @{ Accept = 'application/vnd.github.sha' } -UserAgent 'case-analyser-setup'
        $c = $r.Content
        if ($c -is [byte[]]) { $c = [Text.Encoding]::ASCII.GetString($c) }
        $sha = ([string]$c).Trim()
        if ($sha -match '^[0-9a-f]{40}$') { return $sha }
    } catch {}
    return ''
}
function Read-SourceInfo([string]$dir) {
    $f = Join-Path $dir 'source.json'
    if (Test-Path -LiteralPath $f) {
        try { return (Get-Content -LiteralPath $f -Raw | ConvertFrom-Json) } catch {}
    }
    return $null
}
function Write-SourceInfo([string]$dir, [string]$mode, [string]$repo, [string]$ref, [string]$sha, [string[]]$entries) {
    $o = [ordered]@{ mode = $mode; repo = $repo; ref = $ref; sha = $sha; entries = @($entries); installed_at = (Get-Date).ToString('s') }
    $o | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $dir 'source.json') -Encoding ASCII
}
# <<< shared-source-swap

# ------------------------------------------------------------------ finders
function Find-Git {
    $g = Get-Command git -ErrorAction SilentlyContinue
    if ($g) { return $g.Source }
    return First-Existing @("$env:ProgramFiles\Git\cmd\git.exe", "$env:LOCALAPPDATA\Programs\Git\cmd\git.exe")
}
function Test-Python([string]$exe) {
    if (-not $exe -or -not (Test-Path -LiteralPath $exe)) { return $false }
    $v = Get-ToolOutput $exe @('-c', 'import sys, venv; print(1 if sys.version_info >= (3, 11) and sys.maxsize > 2**32 else 0)')
    return ($v -eq '1')
}
function Find-SystemPython {
    $c = @()
    foreach ($v in '312', '313', '311') {
        $c += "$env:ProgramFiles\Python$v\python.exe"
        $c += "$env:LOCALAPPDATA\Programs\Python\Python$v\python.exe"
    }
    foreach ($p in $c) { if (Test-Python $p) { return $p } }
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in '3.12', '3.13', '3.11') {
            $e = Get-ToolOutput 'py' @("-$v", '-c', 'import sys; print(sys.executable)')
            if ($e -and (Test-Python $e)) { return $e }
        }
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notlike '*WindowsApps*' -and (Test-Python $cmd.Source)) { return $cmd.Source }
    return $null
}
function Find-Tesseract {
    return First-Existing @((Join-Path $CA_Dir 'tools\Tesseract-OCR\tesseract.exe'),
                            "$env:ProgramFiles\Tesseract-OCR\tesseract.exe",
                            "${env:ProgramFiles(x86)}\Tesseract-OCR\tesseract.exe",
                            "$env:LOCALAPPDATA\Programs\Tesseract-OCR\tesseract.exe")
}
function Find-7Zip {
    $p = First-Existing @((Join-Path $CA_Dir 'tools\7-Zip\7z.exe'), "$env:ProgramFiles\7-Zip\7z.exe", "${env:ProgramFiles(x86)}\7-Zip\7z.exe")
    if ($p) { return $p }
    $c = Get-Command 7z -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    return $null
}
function Get-WebView2Version {
    $id = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
    foreach ($k in "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\$id",
                   "HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$id",
                   "HKCU:\Software\Microsoft\EdgeUpdate\Clients\$id") {
        try {
            $pv = (Get-ItemProperty -LiteralPath $k -Name pv -ErrorAction Stop).pv
            if ($pv -and $pv -ne '0.0.0.0') { return $pv }
        } catch {}
    }
    return $null
}

# ------------------------------------------------------------------ installers of the parts
function Install-PrivatePython {
    $pyHome = Join-Path $CA_Dir 'runtime\python'
    $exe = Join-Path $pyHome 'python.exe'
    if (Test-Python $exe) { return $exe }
    $pkg = Get-File 'python'
    if (-not $pkg) { return $null }
    try {
        Info 'unpacking Python...'
        $tmp = Join-Path $CA_Dir 'runtime\python.tmp'
        New-Item -ItemType Directory -Force -Path (Join-Path $CA_Dir 'runtime') | Out-Null
        Expand-ZipTo $pkg $tmp
        if (-not (Test-Path -LiteralPath (Join-Path $tmp 'tools\python.exe'))) { throw 'unexpected package layout' }
        if (Test-Path -LiteralPath $pyHome) { Remove-Item -LiteralPath $pyHome -Recurse -Force }
        Move-Item -LiteralPath (Join-Path $tmp 'tools') -Destination $pyHome
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    } catch {
        Warn "could not unpack the private Python ($($_.Exception.Message))"
        return $null
    }
    if (Test-Python $exe) { return $exe }
    Warn 'the private Python does not start on this computer'
    return $null
}
function Install-Portable7Zip {
    $dest = Join-Path $CA_Dir 'tools\7-Zip'
    $r = Get-File 'sevenzr'
    $pkg = Get-File 'sevenzip'
    if (-not $r -or -not $pkg) { return $null }
    $tmp = "$dest.tmp"
    if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force }
    $rc = Invoke-Tool $r @('x', $pkg, "-o$tmp", '-y') -Silent
    if ($rc -ne 0 -or -not (Test-Path -LiteralPath (Join-Path $tmp '7z.exe')) -or -not (Test-Path -LiteralPath (Join-Path $tmp '7z.dll'))) {
        Warn "could not unpack 7-Zip (code $rc)"
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
        return $null
    }
    if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Recurse -Force }
    Move-Item -LiteralPath $tmp -Destination $dest
    return (Join-Path $dest '7z.exe')
}
function Install-PortableTesseract([string]$sevenZip) {
    $dest = Join-Path $CA_Dir 'tools\Tesseract-OCR'
    $exe  = Join-Path $dest 'tesseract.exe'
    $pkg = Get-File 'tesseract'
    if (-not $pkg) { return $null }
    # 1. unpack the vendor's installer with 7-Zip: nothing is executed, no registry, no admin rights
    if ($sevenZip) {
        Info 'unpacking Tesseract OCR...'
        $tmp = "$dest.tmp"
        if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force }
        $rc = Invoke-Tool $sevenZip @('x', $pkg, "-o$tmp", '-y') -Silent
        if ($rc -eq 0 -and (Test-Path -LiteralPath (Join-Path $tmp 'tesseract.exe'))) {
            foreach ($junk in '$PLUGINSDIR', 'tesseract-uninstall.exe') {
                $j = Join-Path $tmp $junk
                if (Test-Path -LiteralPath $j) { Remove-Item -LiteralPath $j -Recurse -Force -ErrorAction SilentlyContinue }
            }
            if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Recurse -Force }
            Move-Item -LiteralPath $tmp -Destination $dest
            if ((Invoke-Tool $exe @('--version') -Silent) -eq 0) { return $exe }
            Warn 'the unpacked Tesseract does not start - trying its installer'
        } else {
            Warn "could not unpack Tesseract (code $rc) - trying its installer"
        }
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
    # 2. the vendor's installer (NSIS), silent, current user, into our tools folder, without elevation
    try {
        if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Recurse -Force }
        $prevCompat = $env:__COMPAT_LAYER
        $env:__COMPAT_LAYER = 'RunAsInvoker'
        try {
            # NSIS rules: /S = silent, /D=<folder> must be the last argument and must not be quoted
            $p = Start-Process -FilePath $pkg -ArgumentList "/S /CurrentUser /D=$dest" -PassThru -WindowStyle Hidden
            if (-not $p.WaitForExit(600000)) { try { $p.Kill() } catch {}; throw 'the installer did not finish in 10 minutes' }
        } finally { $env:__COMPAT_LAYER = $prevCompat }
        if ((Test-Path -LiteralPath $exe) -and ((Invoke-Tool $exe @('--version') -Silent) -eq 0)) { return $exe }
    } catch { Warn "Tesseract installer: $($_.Exception.Message)" }
    return $null
}
function Install-WebView2 {
    $pkg = $null
    $offline = $CA_Versions.files.webview2_offline
    if ($PayloadDir -and $offline -and (Test-Path -LiteralPath (Join-Path $PayloadDir $offline.file))) {
        $pkg = Get-File 'webview2_offline'
    }
    if (-not $pkg) { $pkg = Get-File 'webview2' }
    if (-not $pkg) { return $false }
    $sig = Get-AuthenticodeSignature -FilePath $pkg
    if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notlike '*O=Microsoft Corporation*') {
        Warn 'the WebView2 installer is not signed by Microsoft - not run'
        Remove-Item -LiteralPath $pkg -Force -ErrorAction SilentlyContinue
        return $false
    }
    Info 'installing the Microsoft Edge WebView2 runtime (1-3 minutes)...'
    $p = Start-Process -FilePath $pkg -ArgumentList '/silent /install' -PassThru
    if (-not $p.WaitForExit(900000)) { try { $p.Kill() } catch {}; return $false }
    return [bool](Get-WebView2Version)
}

# =====================================================================================
# >>> shortcut-appid  (identical in install.ps1 and update.ps1; docs/INSTALLER.md "Taskbar icon")
# Writes System.AppUserModel.ID into a .lnk so a pinned / launched shortcut and the running app window (which sets
# the same ID: analyser/desktop/winicon.py APP_IDS) share one taskbar button with the MIRA icon instead of being
# grouped under Python. Best effort: returns $false (never throws) when the property cannot be written.
function Set-LinkAppId([string]$lnk, [string]$appId) {
    try {
        if (-not $appId -or -not (Test-Path -LiteralPath $lnk)) { return $false }
        if (-not ('MiraLnk.AppId' -as [type])) {
            Add-Type -ErrorAction Stop -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
namespace MiraLnk {
    [StructLayout(LayoutKind.Sequential, Pack = 4)]
    public struct PropertyKey { public Guid fmtid; public uint pid; }
    [StructLayout(LayoutKind.Sequential)]
    public struct PropVariant { public ushort vt; public ushort r1; public ushort r2; public ushort r3; public IntPtr p; public IntPtr p2; }
    [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IPropertyStore {
        [PreserveSig] int GetCount(out uint count);
        [PreserveSig] int GetAt(uint index, out PropertyKey key);
        [PreserveSig] int GetValue(ref PropertyKey key, out PropVariant value);
        [PreserveSig] int SetValue(ref PropertyKey key, ref PropVariant value);
        [PreserveSig] int Commit();
    }
    public static class AppId {
        [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = true)]
        static extern int SHGetPropertyStoreFromParsingName(string path, IntPtr bindCtx, int flags, ref Guid iid,
            [MarshalAs(UnmanagedType.Interface)] out IPropertyStore store);
        public static int Set(string path, string id) {
            Guid iid = new Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99");
            IPropertyStore store;
            int hr = SHGetPropertyStoreFromParsingName(path, IntPtr.Zero, 2 /* GPS_READWRITE */, ref iid, out store);
            if (hr != 0) return hr;
            try {
                PropertyKey key = new PropertyKey();
                key.fmtid = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"); key.pid = 5;   // System.AppUserModel.ID
                PropVariant v = new PropVariant();
                v.vt = 31;                                                                 // VT_LPWSTR
                v.p = Marshal.StringToCoTaskMemUni(id);
                try {
                    hr = store.SetValue(ref key, ref v);
                    if (hr == 0) hr = store.Commit();
                } finally { Marshal.FreeCoTaskMem(v.p); }
                return hr;
            } finally { Marshal.ReleaseComObject(store); }
        }
    }
}
'@
        }
        return ([MiraLnk.AppId]::Set((Resolve-Path -LiteralPath $lnk).ProviderPath, $appId) -eq 0)
    } catch { return $false }
}
# <<< shortcut-appid

function Invoke-Setup {
    if ($Edition -ne 'full' -and $Edition -ne 'reader') { Fail "Unknown edition '$Edition' (use full or reader)." }
    if ($Ref -notmatch '^[A-Za-z0-9][A-Za-z0-9._/\-]{0,99}$' -or $Ref -like '*..*') { Fail "'$Ref' is not a valid branch, tag or commit." }
    if ($CA_Repo -notmatch '^https://github\.com/[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+$') { Fail "CA_REPO must look like https://github.com/owner/name (got $CA_Repo)." }
    if ($CA_Dir -notmatch '^([A-Za-z]:\\|\\\\).+') { Fail "The install folder must be a full path such as C:\CaseAnalyser (got $CA_Dir)." }

    Write-Host ''
    Write-Host '  Arcanix MIRA - installer' -ForegroundColor White
    Write-Host "  Folder: $CA_Dir" -ForegroundColor Gray
    Set-Location $env:USERPROFILE

    # -------------------------------------------------------------- 1. prepare
    Step 1 2 'Preparing'
    if (-not [Environment]::Is64BitOperatingSystem) { Fail 'Arcanix MIRA needs 64-bit Windows 10 or 11.' }
    $script:CA_Versions = $null
    $vfiles = @($env:CA_VERSIONS)
    if ($PSScriptRoot) { $vfiles += (Join-Path $PSScriptRoot 'versions.json') }
    foreach ($vf in $vfiles) {
        if ($vf -and (Test-Path -LiteralPath $vf)) {
            try { $script:CA_Versions = Get-Content -LiteralPath $vf -Raw | ConvertFrom-Json; break } catch { Warn "could not read $vf" }
        }
    }
    if (-not $script:CA_Versions) { $script:CA_Versions = $CA_BuiltinVersions | ConvertFrom-Json }
    if ($PayloadDir) {
        if (Test-Path -LiteralPath $PayloadDir) { Info "offline files: $PayloadDir" }
        else { Warn "offline folder $PayloadDir does not exist - using the internet"; $script:PayloadDir = '' }
    }
    try { New-Item -ItemType Directory -Force -Path $CA_Dir | Out-Null }
    catch { Fail "Cannot create $CA_Dir ($($_.Exception.Message)). Choose another folder: setup /dir=D:\CaseAnalyser" }
    try {
        $probe = Join-Path $CA_Dir '.write-test'
        Set-Content -LiteralPath $probe -Value 'x' -Encoding ASCII
        Remove-Item -LiteralPath $probe -Force
    } catch { Fail "Cannot write to $CA_Dir. Choose another folder: setup /dir=D:\CaseAnalyser" }
    try {
        $drive = New-Object System.IO.DriveInfo ([System.IO.Path]::GetPathRoot($CA_Dir))
        $freeGb = [math]::Round($drive.AvailableFreeSpace / 1GB, 1)
        if ($freeGb -lt 3) { Warn "only $freeGb GB free on $($drive.Name) - about 2 GB are needed, plus room for your cases" }
        else { Info "free disk space: $freeGb GB" }
    } catch {}
    # never turn an existing full installation into a reader by accident
    $wasInstalled = Test-Path -LiteralPath (Join-Path $CA_Dir 'windows\launch.pyw')
    $edFile = Join-Path $CA_Dir 'edition.txt'
    $prevEdition = ''
    if (Test-Path -LiteralPath $edFile) { $prevEdition = ((Get-Content -LiteralPath $edFile -TotalCount 1) + '').Trim().ToLower() }
    elseif ($wasInstalled) { $prevEdition = 'full' }
    $ed = $Edition
    if ($ed -eq 'reader' -and $prevEdition -eq 'full') {
        Info 'the full Arcanix MIRA is already installed here - keeping it (it includes MIRA Examine)'
        $ed = 'full'
    }
    $product = if ($ed -eq 'reader') { 'Arcanix MIRA Examine (free reader)' } else { 'Arcanix MIRA' }
    Ok "edition: $ed ($product)   version to install: $Ref"

    # -------------------------------------------------------------- 2. application files
    Step 2 8 'Application files'
    Refresh-Path
    $git = Find-Git
    $isGit = Test-Path -LiteralPath (Join-Path $CA_Dir '.git')
    $prevInfo = Read-SourceInfo $CA_Dir
    $rev = ''
    $sha = ''
    $srcZip = $null
    if ($PayloadDir) { $srcZip = First-Existing @((Join-Path $PayloadDir 'case-analyser-source.zip')) }
    if ($isGit -and $git -and -not $srcZip) {
        Invoke-Tool $git @('-C', $CA_Dir, 'remote', 'set-url', 'origin', "$CA_Repo.git") -Silent | Out-Null
        $rc = Invoke-Tool $git @('-C', $CA_Dir, 'fetch', '-q', 'origin', $Ref)
        if ($rc) { Fail "Could not download version '$Ref' from GitHub - check the internet connection and the version name." }
        $rc = Invoke-Tool $git @('-C', $CA_Dir, 'reset', '-q', '--hard', 'FETCH_HEAD')
        if ($rc) { Fail 'Could not update the application files. Close MIRA Process / MIRA Examine and run setup again.' }
        $sha = Get-ToolOutput $git @('-C', $CA_Dir, 'rev-parse', 'HEAD')
        $rev = Get-ToolOutput $git @('-C', $CA_Dir, 'log', '-1', '--format=%h %s')
        Write-SourceInfo $CA_Dir 'git' $CA_Repo $Ref $sha @()
        Ok 'updated the existing installation (git)'
    } else {
        if ($srcZip) {
            Info 'using the offline source archive'
        } else {
            $sha = Get-RemoteSha $CA_Repo $Ref
            $want = if ($sha) { $sha } else { $Ref }
            $srcZip = Join-Path $CA_Cache 'source.zip'
            Info 'downloading the application (about 10 MB)...'
            if (-not (Download-To "$CA_Repo/archive/$want.zip" $srcZip)) {
                Fail "Could not download version '$Ref' from GitHub - check the internet connection and the version name."
            }
            if ((Get-Item -LiteralPath $srcZip).Length -lt 200000) { Fail 'The downloaded application archive is incomplete - run setup again.' }
        }
        $prevEntries = @()
        if ($prevInfo -and $prevInfo.entries) { $prevEntries = @($prevInfo.entries) }
        try { $entries = @(Install-SourceZip $srcZip $CA_Dir $prevEntries) }
        catch { Fail $_.Exception.Message }
        Write-SourceInfo $CA_Dir 'zip' $CA_Repo $Ref $sha $entries
        $toolVer = ''
        try {
            $m = Select-String -LiteralPath (Join-Path $CA_Dir 'analyser\core\case.py') -Pattern 'TOOL_VERSION\s*=\s*"([^"]+)"' | Select-Object -First 1
            if ($m) { $toolVer = $m.Matches[0].Groups[1].Value }
        } catch {}
        $short = if ($sha) { $sha.Substring(0, 7) } else { $Ref }
        $rev = ("$toolVer $short").Trim()
        Ok 'application files installed'
    }
    if (-not (Test-Path -LiteralPath (Join-Path $CA_Dir 'windows\launch.pyw'))) { Fail 'The application files are incomplete - run setup again.' }
    Info "version: $rev"

    # -------------------------------------------------------------- 3. python
    Step 3 15 'Python runtime (private copy, about 15 MB download)'
    $venv   = Join-Path $CA_Dir '.venv'
    $venvPy = Join-Path $venv 'Scripts\python.exe'
    $pipOk = $false
    if (Test-Path -LiteralPath $venvPy) { $pipOk = ((Invoke-Tool $venvPy @('-m', 'pip', '--version') -Silent) -eq 0) }
    if ($pipOk) {
        Ok 'existing Python environment is healthy'
    } else {
        $python = Install-PrivatePython
        if ($python) { Ok "private Python: $python" }
        else {
            $python = Find-SystemPython
            if (-not $python) { Winget-Install 'Python.Python.3.12' 'Python 3.12'; $python = Find-SystemPython }
            if (-not $python) { Fail 'Python could not be downloaded or found. Check the internet connection (api.nuget.org) and run setup again.' }
            Ok "using the Python already on this computer: $python"
        }
        if (Test-Path -LiteralPath $venv) { Remove-Item -LiteralPath $venv -Recurse -Force }
        Info 'creating the environment...'
        $rc = Invoke-Tool $python @('-m', 'venv', '--without-pip', $venv)
        if ($rc -or -not (Test-Path -LiteralPath $venvPy)) { Fail 'Could not create the Python environment.' }
        $rc = Invoke-Tool $venvPy @('-m', 'ensurepip', '--upgrade', '--default-pip') -Silent
        if ($rc) {
            $gp = Join-Path $CA_Cache 'get-pip.py'
            if (Download-To 'https://bootstrap.pypa.io/get-pip.py' $gp) { Invoke-Tool $venvPy @($gp, '-q', '--no-warn-script-location') | Out-Null }
        }
        if ((Invoke-Tool $venvPy @('-m', 'pip', '--version') -Silent) -ne 0) { Fail 'pip could not be installed into the environment.' }
        Ok 'environment created'
    }

    # -------------------------------------------------------------- 4. libraries
    Step 4 25 'Python libraries (first time: 3-6 minutes, about 150 MB)'
    $pipArgs = @('-m', 'pip', 'install', '--disable-pip-version-check', '--no-warn-script-location', '--progress-bar', 'off', '-q')
    $wheels = $null
    if ($PayloadDir) { $wheels = First-Existing @((Join-Path $PayloadDir 'wheels')) }
    if ($wheels) {
        Info 'installing from the offline wheels folder'
        $pipArgs += @('--no-index', '--find-links', $wheels)
    } else {
        Invoke-Tool $venvPy ($pipArgs + @('--upgrade', 'pip')) -Silent | Out-Null
    }
    Info 'installing libraries - please wait...'
    $rc = Invoke-Tool $venvPy ($pipArgs + @('-r', (Join-Path $CA_Dir 'requirements.txt')))
    if ($rc) {
        Info 'retrying once...'
        $rc = Invoke-Tool $venvPy ($pipArgs + @('-r', (Join-Path $CA_Dir 'requirements.txt')))
    }
    if ($rc) { Fail 'Installing the Python libraries failed - see the messages above (internet connection? pypi.org blocked?).' }
    $dev = Join-Path $CA_Dir 'requirements-dev.txt'
    if (Test-Path -LiteralPath $dev) { Invoke-Tool $venvPy ($pipArgs + @('-r', $dev)) -Silent | Out-Null }
    Ok 'libraries installed'

    # -------------------------------------------------------------- 5. tools
    Step 5 60 'Archive and OCR tools (7-Zip, Tesseract OCR)'
    New-Item -ItemType Directory -Force -Path (Join-Path $CA_Dir 'tools') | Out-Null
    $sz = Find-7Zip
    if (-not $sz) { $sz = Install-Portable7Zip }
    if (-not $sz) { Winget-Install '7zip.7zip' '7-Zip'; $sz = Find-7Zip }
    if ($sz) { Ok "7-Zip: $sz" } else { Warn '7-Zip not installed - RAR/CAB/ISO archives will show as unsupported until it is.' }

    $tess = Find-Tesseract
    if (-not $tess) { $tess = Install-PortableTesseract $sz }
    if (-not $tess) { Winget-Install 'UB-Mannheim.TesseractOCR' 'Tesseract OCR'; $tess = Find-Tesseract }
    if ($tess) { Ok "Tesseract OCR: $tess" } else { Warn 'Tesseract OCR not installed - scanned PDFs will not be OCR''d until it is.' }

    # -------------------------------------------------------------- 6. OCR data
    Step 6 75 'OCR language data (English + Hindi)'
    $td = Join-Path $CA_Dir 'tools\tessdata'
    New-Item -ItemType Directory -Force -Path $td | Out-Null
    $missing = @()
    foreach ($l in 'eng', 'hin', 'osd') {
        $f = Join-Path $td "$l.traineddata"
        if ((Test-Path -LiteralPath $f) -and ((Get-Item -LiteralPath $f).Length -lt 100000)) { Remove-Item -LiteralPath $f -Force }
        if (-not (Test-Path -LiteralPath $f)) {
            $src = Get-File "tessdata_$l"
            if ($src) { Copy-Item -LiteralPath $src -Destination $f -Force } else { $missing += $l }
        }
    }
    if ($missing.Count) { Warn ("language data missing: " + ($missing -join ', ')) } else { Ok 'language data ready' }

    # -------------------------------------------------------------- 7. WebView2
    Step 7 82 'Microsoft Edge WebView2 runtime (needed for the application windows)'
    $wv = Get-WebView2Version
    if ($wv) { Ok "already installed ($wv)" }
    else {
        $done = $false
        try { $done = Install-WebView2 } catch { Warn "WebView2: $($_.Exception.Message)" }
        if ($done) { Ok "installed ($(Get-WebView2Version))" }
        else { Warn 'WebView2 could not be installed - the application will open in your web browser instead.' }
    }

    # -------------------------------------------------------------- 8. shortcuts, uninstall, updates
    Step 8 90 'Shortcuts, uninstall entry and updates'
    Set-Content -LiteralPath $edFile -Value $ed -Encoding ASCII
    $pyw = Join-Path $venv 'Scripts\pythonw.exe'
    if (-not (Test-Path -LiteralPath $pyw)) { $pyw = $venvPy }
    $launch  = Join-Path $CA_Dir 'windows\launch.pyw'
    $icons   = Join-Path $CA_Dir 'packaging\branding'
    $legacyIcons = Join-Path $CA_Dir 'packaging\icons'
    $procIcon = First-Existing @((Join-Path $icons 'mira-process.ico'), (Join-Path $legacyIcons 'processor.ico'))
    $examIcon = First-Existing @((Join-Path $icons 'mira-examine.ico'), (Join-Path $legacyIcons 'examiner.ico'))
    $setupIcon = First-Existing @((Join-Path $icons 'mira-setup.ico'), (Join-Path $legacyIcons 'setup.ico'))
    $shell   = New-Object -ComObject WScript.Shell
    $startMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Arcanix MIRA'
    New-Item -ItemType Directory -Force -Path $startMenu | Out-Null
    $desktop = [Environment]::GetFolderPath('Desktop')
    $psExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    function New-Link($path, $target, $arguments, $icon, $desc, $appId) {
        $s = $shell.CreateShortcut($path)
        $s.TargetPath = $target
        $s.Arguments = $arguments
        $s.WorkingDirectory = $CA_Dir
        $s.Description = $desc
        if ($icon) { $s.IconLocation = $icon }
        $s.Save()
        if ($appId -and -not (Set-LinkAppId $path $appId)) { Info "taskbar id not set on $path (icon may group under Python)" }
    }
    $dirs = @($startMenu)
    if (-not $CA_NoShortcuts) { $dirs += $desktop }
    foreach ($dir in $dirs) {
        if ($ed -eq 'full') {
            New-Link (Join-Path $dir 'Arcanix MIRA Process.lnk') $pyw "`"$launch`" processor" $procIcon 'Create cases and process evidence' 'Arcanix.MIRA.Process'
        }
        New-Link (Join-Path $dir 'Arcanix MIRA Examine.lnk')  $pyw "`"$launch`" examiner"  $examIcon 'Examine and analyse cases' 'Arcanix.MIRA.Examine'
    }
    New-Link (Join-Path $startMenu 'Update Arcanix MIRA now.lnk') $psExe `
        "-NoProfile -ExecutionPolicy Bypass -File `"$CA_Dir\windows\update.ps1`" -Show" $setupIcon 'Download and install the latest version now'
    New-Link (Join-Path $startMenu 'Uninstall Arcanix MIRA.lnk') $psExe `
        "-NoProfile -ExecutionPolicy Bypass -File `"$CA_Dir\windows\uninstall.ps1`"" $setupIcon 'Remove Arcanix MIRA from this computer (cases are kept)'
    New-Link (Join-Path $startMenu 'Arcanix MIRA folder.lnk') $CA_Dir '' $null 'Open the Arcanix MIRA folder'
    # shortcuts of the former product name (Case Processor / Case Examiner, Start menu folder "Case Analyser")
    # that point at THIS installation are replaced by the ones above
    $oldMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Case Analyser'
    foreach ($old in @((Join-Path $desktop 'Case Processor.lnk'), (Join-Path $desktop 'Case Examiner.lnk'))) {
        if (Test-Path -LiteralPath $old) {
            try {
                $o = $shell.CreateShortcut($old)
                if (("$($o.TargetPath) $($o.Arguments)").IndexOf($CA_Dir, [StringComparison]::OrdinalIgnoreCase) -ge 0) {
                    Remove-Item -LiteralPath $old -Force -ErrorAction Stop
                }
            } catch {}
        }
    }
    if (Test-Path -LiteralPath $oldMenu) { Remove-Item -LiteralPath $oldMenu -Recurse -Force -ErrorAction SilentlyContinue }
    Ok 'shortcuts created (Start menu > Arcanix MIRA)'

    try {
        $uk = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\CaseAnalyser'
        New-Item -Path $uk -Force | Out-Null
        $un = "`"$psExe`" -NoProfile -ExecutionPolicy Bypass -File `"$CA_Dir\windows\uninstall.ps1`""
        $vals = [ordered]@{
            DisplayName = $product; DisplayVersion = $rev; Publisher = 'Arcanix'
            InstallLocation = $CA_Dir; UninstallString = $un; QuietUninstallString = "$un -Quiet"
            InstallDate = (Get-Date -Format 'yyyyMMdd'); URLInfoAbout = $CA_Repo
        }
        if ($setupIcon) { $vals['DisplayIcon'] = $setupIcon }
        foreach ($k in $vals.Keys) { New-ItemProperty -Path $uk -Name $k -Value ([string]$vals[$k]) -PropertyType String -Force | Out-Null }
        New-ItemProperty -Path $uk -Name NoModify -Value 1 -PropertyType DWord -Force | Out-Null
        New-ItemProperty -Path $uk -Name NoRepair -Value 1 -PropertyType DWord -Force | Out-Null
        Ok 'uninstall entry registered (Settings > Apps)'
    } catch { Warn "could not register the uninstall entry ($($_.Exception.Message))" }

    $taskName = 'Case Analyser Auto-Update'
    $startupLink = Join-Path ([Environment]::GetFolderPath('Startup')) 'Case Analyser Auto-Update.lnk'
    $pinFile = Join-Path $CA_Dir 'pinned.txt'
    if ($CA_NoAutoUpdate -or $CA_RefExplicit) {
        $why = if ($CA_RefExplicit) { "version '$Ref' was chosen at setup" } else { 'automatic updates were switched off at setup' }
        Set-Content -LiteralPath $pinFile -Encoding ASCII -Value @(
            "pinned: $why", "ref: $Ref", "sha: $sha", "date: $((Get-Date).ToString('s'))",
            'Delete this file (or run setup again without /noupdate and /version) to allow updates again.')
        try { Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction Stop } catch {}
        Invoke-Tool 'schtasks.exe' @('/Delete', '/F', '/TN', $taskName) -Silent | Out-Null
        if (Test-Path -LiteralPath $startupLink) { Remove-Item -LiteralPath $startupLink -Force }
        Ok "automatic updates are OFF - this installation stays at: $rev"
    } else {
        if (Test-Path -LiteralPath $pinFile) { Remove-Item -LiteralPath $pinFile -Force }
        $vbs = Join-Path $CA_Dir 'windows\update-hidden.vbs'
        $registered = $false
        try {
            $action   = New-ScheduledTaskAction -Execute 'wscript.exe' -Argument "`"$vbs`""
            $atLogon  = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
            $every    = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 15)
            $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
                            -ExecutionTimeLimit (New-TimeSpan -Hours 1) -MultipleInstances IgnoreNew
            $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
            Register-ScheduledTask -TaskName $taskName -Action $action -Trigger @($atLogon, $every) -Settings $settings `
                -Principal $principal -Description 'Keeps Arcanix MIRA up to date from GitHub.' -Force | Out-Null
            $registered = $true
            Ok 'automatic updates: every 15 minutes and at sign-in'
        } catch {
            Info "full scheduled task not allowed ($($_.Exception.Message)) - using fallback"
        }
        if (-not $registered) {
            Invoke-Tool 'schtasks.exe' @('/Create', '/F', '/TN', $taskName, '/SC', 'MINUTE', '/MO', '15', '/TR', "wscript.exe `"$vbs`"") -Silent | Out-Null
            New-Link $startupLink 'wscript.exe' "`"$vbs`"" $null 'Update Arcanix MIRA at sign-in'
            Ok 'automatic updates: every 15 minutes + at sign-in (fallback mode)'
        }
    }

    # -------------------------------------------------------------- 9. check
    Step 9 96 'Final check'
    Set-Location $CA_Dir
    $rc = Invoke-Tool $venvPy @('-c', "import analyser.api.app, analyser.ingest, analyser.extract; print('engine OK')")
    if ($rc) { Fail 'The engine failed to load - see the messages above.' }
    Invoke-Tool $venvPy @('-c', "from analyser.api.routes.system import _archives as a; r=a(); r.pop('tools', None); m=[k for k,v in r.items() if not v]; print('archives: all supported' if not m else 'archives missing: ' + ', '.join(m))") | Out-Null
    $status = [ordered]@{ installed_at = (Get-Date).ToString('s'); version = $rev; dir = $CA_Dir; edition = $ed
                          ref = $Ref; pinned = [bool]($CA_NoAutoUpdate -or $CA_RefExplicit); setup = "$env:CA_SETUP_VERSION" } | ConvertTo-Json
    Set-Content -LiteralPath (Join-Path $CA_Data 'install-status.json') -Value $status -Encoding UTF8
    Set-Location $env:USERPROFILE

    Write-Host ''
    Write-Host ("[{0}/{0} 100%] Done" -f $CA_Steps) -ForegroundColor Cyan
    Write-Host "  $product is installed in $CA_Dir" -ForegroundColor Green
    if ($ed -eq 'full') { Write-Host '  Open "Arcanix MIRA Process" or "Arcanix MIRA Examine" from the desktop or Start menu.' -ForegroundColor Green }
    else { Write-Host '  Open "Arcanix MIRA Examine" from the desktop or Start menu.' -ForegroundColor Green }
    if ($CA_Launch) {
        $app = if ($ed -eq 'full') { 'processor' } else { 'examiner' }
        try {
            Start-Process -FilePath $pyw -ArgumentList "`"$launch`" $app" -WorkingDirectory $CA_Dir
            Info "starting Arcanix MIRA $(if ($app -eq 'processor') { 'Process' } else { 'Examine' })..."
        } catch { Warn "could not start the application ($($_.Exception.Message)) - use the shortcut" }
    }
    Write-Host ''
}

$CA_ExitCode = 0
$CA_Error = $null
try { Invoke-Setup }
catch {
    $CA_ExitCode = 1
    $CA_Error = ("$($_.Exception.Message)" -replace '^CA-SETUP: ', '')
    Write-Host ''
    Write-Host "  SETUP STOPPED: $CA_Error" -ForegroundColor Red
    if ("$($_.Exception.Message)" -notlike 'CA-SETUP:*') { Write-Host "  at: $($_.InvocationInfo.PositionMessage)" -ForegroundColor DarkGray }
    Write-Host "  Full log: $LogFile" -ForegroundColor Red
}
try { Set-Location $env:USERPROFILE } catch {}
try { Stop-Transcript | Out-Null } catch {}
if ($CA_FileMode) { exit $CA_ExitCode }
if ($CA_ExitCode) { throw "Arcanix MIRA setup stopped: $CA_Error" }
