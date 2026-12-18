# =====================================================================================
#  Case Analyser - prepare an OFFLINE bundle for computers without internet (air-gapped labs).
#
#  Run on a Windows 10/11 64-bit computer WITH internet:
#
#    powershell -NoProfile -ExecutionPolicy Bypass -File windows\make-offline-bundle.ps1 -Out D:\CaseAnalyserOffline
#
#  Result:  <Out>\payload\   every file setup would download (names and SHA-256 from versions.json),
#                            the application source zip and a "wheels" folder with all Python libraries
#  Then copy CaseAnalyserSetup.exe / CaseExaminerSetup.exe next to the payload folder, put the whole
#  folder on a USB drive and run the exe on the offline computer: it uses payload\ instead of the internet.
#
#    -Ref <ref>    branch, tag or commit of the application to bundle (default main)
#    -Repo <url>   https://github.com/<owner>/<name>
# =====================================================================================
param(
    [Parameter(Mandatory = $true)][string]$Out,
    [string]$Ref = 'main',
    [string]$Repo = 'https://github.com/cybersecurindia/case-analyser-public'
)
$ErrorActionPreference = 'Stop'
$ProgressPreference    = 'SilentlyContinue'
try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch {}

$payload = Join-Path $Out 'payload'
New-Item -ItemType Directory -Force -Path $payload | Out-Null
$versions = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'versions.json') -Raw | ConvertFrom-Json

Write-Host "Offline bundle -> $payload"
foreach ($prop in $versions.files.PSObject.Properties) {
    $spec = $prop.Value
    if ($prop.Name -eq 'webview2') { continue }      # the small bootstrapper needs internet itself; the full installer is bundled
    $dest = Join-Path $payload $spec.file
    $ok = $false
    if (Test-Path -LiteralPath $dest) {
        $ok = ((Get-Item -LiteralPath $dest).Length -ge [long]$spec.min_size) -and
              (-not $spec.sha256 -or ((Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash -eq ([string]$spec.sha256).ToUpper()))
    }
    if ($ok) { Write-Host "  have  $($spec.file)"; continue }
    Write-Host "  get   $($spec.file)"
    Invoke-WebRequest -UseBasicParsing -Uri $spec.url -OutFile $dest
    if ((Get-Item -LiteralPath $dest).Length -lt [long]$spec.min_size) { throw "$($spec.file): download incomplete" }
    if ($spec.sha256 -and ((Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash -ne ([string]$spec.sha256).ToUpper())) {
        throw "$($spec.file): SHA-256 does not match versions.json"
    }
}

Write-Host "  get   case-analyser-source.zip ($Ref)"
$src = Join-Path $payload 'case-analyser-source.zip'
Invoke-WebRequest -UseBasicParsing -Uri "$Repo/archive/$Ref.zip" -OutFile $src
if ((Get-Item -LiteralPath $src).Length -lt 200000) { throw 'source archive: download incomplete' }

# Python libraries as wheels, downloaded with the same pinned Python that setup installs
Write-Host '  get   Python libraries (wheels)'
Add-Type -AssemblyName System.IO.Compression.FileSystem
$work = Join-Path $Out '.work'
if (Test-Path -LiteralPath $work) { Remove-Item -LiteralPath $work -Recurse -Force }
[System.IO.Compression.ZipFile]::ExtractToDirectory((Join-Path $payload $versions.files.python.file), (Join-Path $work 'py'))
[System.IO.Compression.ZipFile]::ExtractToDirectory($src, (Join-Path $work 'src'))
$py = Join-Path $work 'py\tools\python.exe'
$srcRoot = @(Get-ChildItem -LiteralPath (Join-Path $work 'src') -Directory)[0].FullName
$wheels = Join-Path $payload 'wheels'
New-Item -ItemType Directory -Force -Path $wheels | Out-Null
$ErrorActionPreference = 'Continue'
& $py -m ensurepip --default-pip 2>&1 | Out-Null
& $py -m pip download --disable-pip-version-check --only-binary=:all: -d $wheels pip 2>&1 | Out-Host
foreach ($req in 'requirements.txt', 'requirements-dev.txt') {
    $f = Join-Path $srcRoot $req
    if (Test-Path -LiteralPath $f) {
        & $py -m pip download --disable-pip-version-check --only-binary=:all: -d $wheels -r $f 2>&1 | Out-Host
        if ($LASTEXITCODE) {
            Write-Host '  (a library has no ready-made wheel - downloading source packages as well)'
            & $py -m pip download --disable-pip-version-check -d $wheels -r $f 2>&1 | Out-Host
        }
        if ($LASTEXITCODE) { throw "pip download failed for $req" }
    }
}
$ErrorActionPreference = 'Stop'
Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue

$size = [math]::Round(((Get-ChildItem -LiteralPath $payload -Recurse -File | Measure-Object Length -Sum).Sum) / 1MB)
Write-Host ''
Write-Host "Done: $payload ($size MB)"
Write-Host 'Copy CaseAnalyserSetup.exe and/or CaseExaminerSetup.exe next to the "payload" folder and run it on the offline computer.'
