# =====================================================================================
#  Arcanix MIRA - background updater (run by the "Case Analyser Auto-Update" task every
#  15 minutes and at sign-in, hidden). Also available as Start menu > Arcanix MIRA >
#  "Update Arcanix MIRA now" (runs with -Show).
#
#  0. pinned.txt in the install folder -> never update (explains why with -Show; -Force overrides once)
#     channel.txt = 'stable' -> only tagged releases vX.Y.Z are installed (docs/RELEASE.md)
#  1. look for a newer version of the installed branch on GitHub; nothing new -> exit quietly
#       git checkout (.git + git.exe present): git fetch / reset
#       zip install (no git needed):           download the source zip and swap the application files
#  2. your cases, demo data, .venv, runtime and tools are kept
#  3. install new/changed Python libraries (retried next run if files are locked)
#  4. run the quick test suite at low priority
#  5. Windows notification: what changed + test result; status in %LOCALAPPDATA%\CaseAnalyser
# =====================================================================================
param([switch]$Show, [switch]$Force)

$ErrorActionPreference = 'Continue'
$ProgressPreference    = 'SilentlyContinue'
$Dir  = Split-Path -Parent $PSScriptRoot
$Data = Join-Path $env:LOCALAPPDATA 'CaseAnalyser'
New-Item -ItemType Directory -Force -Path $Data | Out-Null
$Log        = Join-Path $Data 'update.log'
$StatusFile = Join-Path $Data 'update-status.json'
$PendingDeps = Join-Path $Data 'pending-deps'
$DefaultRepo = 'https://github.com/cybersecurindia/case-analyser-public'
try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch {}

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
function Hash-Requirements {
    $h = ''
    foreach ($f in @(Get-ChildItem -LiteralPath $Dir -Filter 'requirements*.txt' -ErrorAction SilentlyContinue | Sort-Object Name)) {
        $h += (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256).Hash
    }
    return $h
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
# >>> update-channel  (docs/RELEASE.md)
# channel.txt in %LOCALAPPDATA%\CaseAnalyser (or in the install folder): 'stable' -> install only tagged releases
# vMAJOR.MINOR.PATCH (no pre-releases); anything else or no file -> follow the installed branch as before.
function Read-Channel {
    foreach ($f in @((Join-Path $Data 'channel.txt'), (Join-Path $Dir 'channel.txt'))) {
        if (Test-Path -LiteralPath $f) {
            $c = ((Get-Content -LiteralPath $f -TotalCount 1) -as [string])
            if ($c) { return $c.Trim().ToLowerInvariant() }
        }
    }
    return ''
}
# Newest release tag of $repo: @{ tag = 'v1.2.3'; sha = '<commit>' } or $null.
# 1. GitHub tags API  https://api.github.com/repos/<owner>/<repo>/tags   2. fallback: git ls-remote --tags
function Get-LatestReleaseTag([string]$repo, [string]$gitExe) {
    $cands = @()
    try {
        $api = ($repo -replace '^https://github\.com/', 'https://api.github.com/repos/') + '/tags?per_page=100'
        $tags = Invoke-RestMethod -UseBasicParsing -Uri $api -UserAgent 'case-analyser-setup' -ErrorAction Stop
        foreach ($t in @($tags)) {
            if ([string]$t.name -match '^v(\d+)\.(\d+)\.(\d+)$') {
                $cands += [pscustomobject]@{ tag = [string]$t.name; sha = [string]$t.commit.sha
                                             ver = [version]"$($Matches[1]).$($Matches[2]).$($Matches[3])" }
            }
        }
    } catch { Log "stable channel: tags API unavailable ($($_.Exception.Message))" }
    if (-not $cands.Count -and $gitExe -and (Test-Path -LiteralPath $gitExe)) {
        foreach ($ln in @(& $gitExe ls-remote --tags "$repo.git" 2>$null)) {
            if ($ln -match '^([0-9a-f]{40})\s+refs/tags/(v(\d+)\.(\d+)\.(\d+))(\^\{\})?$') {
                $cands += [pscustomobject]@{ tag = $Matches[2]; sha = $Matches[1]
                                             ver = [version]"$($Matches[3]).$($Matches[4]).$($Matches[5])" }
            }
        }
    }
    if (-not $cands.Count) { return $null }
    $best = $cands | Sort-Object ver -Descending | Select-Object -First 1
    return @{ tag = $best.tag; sha = $best.sha }
}
# <<< update-channel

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

# >>> shortcut-migration  (product renamed "Case Analyser" -> "Arcanix MIRA"; docs/INSTALLER.md)
# Replaces shortcuts of the former names that point at THIS installation (desktop + Start menu folder
# "Case Analyser") with shortcuts of the new names in the Start menu folder "Arcanix MIRA": same target, arguments,
# working folder and window style, new icon. An old shortcut is removed only after its replacement was saved.
# Idempotent (nothing left to do once the old shortcuts are gone); never throws; runs on every updater start, so
# the first run of this script after the update that delivered it does the work.
function Update-LegacyShortcuts([string]$dir) {
    try {
        $dir = $dir.TrimEnd('\')
        $shell = New-Object -ComObject WScript.Shell
        $programs = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
        $oldMenu = Join-Path $programs 'Case Analyser'
        $newMenu = Join-Path $programs 'Arcanix MIRA'
        $desktop = [Environment]::GetFolderPath('Desktop')
        $branding = Join-Path $dir 'packaging\branding'
        $map = @(
            @($desktop, 'Case Processor', $desktop, 'Arcanix MIRA Process', 'mira-process.ico'),
            @($desktop, 'Case Examiner', $desktop, 'Arcanix MIRA Examine', 'mira-examine.ico'),
            @($oldMenu, 'Case Processor', $newMenu, 'Arcanix MIRA Process', 'mira-process.ico'),
            @($oldMenu, 'Case Examiner', $newMenu, 'Arcanix MIRA Examine', 'mira-examine.ico'),
            @($oldMenu, 'Update Case Analyser now', $newMenu, 'Update Arcanix MIRA now', 'mira-setup.ico'),
            @($oldMenu, 'Uninstall Case Analyser', $newMenu, 'Uninstall Arcanix MIRA', 'mira-setup.ico'),
            @($oldMenu, 'Case Analyser folder', $newMenu, 'Arcanix MIRA folder', '')
        )
        $moved = 0
        foreach ($m in $map) {
            $old = Join-Path $m[0] ($m[1] + '.lnk')
            if (-not (Test-Path -LiteralPath $old)) { continue }
            $o = $shell.CreateShortcut($old)
            $mine = ($o.TargetPath -ieq $dir) -or
                    (("$($o.TargetPath) $($o.Arguments)").IndexOf($dir + '\', [StringComparison]::OrdinalIgnoreCase) -ge 0)
            if (-not $mine) { continue }
            New-Item -ItemType Directory -Force -Path $m[2] | Out-Null
            $newPath = Join-Path $m[2] ($m[3] + '.lnk')
            $n = $shell.CreateShortcut($newPath)
            $n.TargetPath = $o.TargetPath
            $n.Arguments = $o.Arguments
            $n.WorkingDirectory = $o.WorkingDirectory
            $n.Description = ([string]$o.Description) -replace 'Case Analyser', 'Arcanix MIRA'
            if ($o.WindowStyle) { $n.WindowStyle = $o.WindowStyle }
            $icon = if ($m[4]) { Join-Path $branding $m[4] } else { '' }
            if ($icon -and (Test-Path -LiteralPath $icon)) { $n.IconLocation = $icon }
            elseif ($o.IconLocation) { $n.IconLocation = $o.IconLocation }
            $n.Save()
            if (Test-Path -LiteralPath $newPath) {
                Remove-Item -LiteralPath $old -Force -ErrorAction SilentlyContinue
                $moved++
            }
        }
        if ((Test-Path -LiteralPath $oldMenu) -and -not @(Get-ChildItem -LiteralPath $oldMenu -Force -ErrorAction SilentlyContinue).Count) {
            Remove-Item -LiteralPath $oldMenu -Force -ErrorAction SilentlyContinue
        }
        # uninstall entry (Settings > Apps): new display name and publisher (the key name stays CaseAnalyser)
        $uk = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\CaseAnalyser'
        $u = Get-ItemProperty -LiteralPath $uk -ErrorAction SilentlyContinue
        if ($u -and ([string]$u.InstallLocation).TrimEnd('\') -ieq $dir) {
            $names = @{ 'Case Analyser' = 'Arcanix MIRA'; 'Case Examiner (free reader)' = 'Arcanix MIRA Examine (free reader)' }
            if ($names.ContainsKey([string]$u.DisplayName)) { Set-ItemProperty -LiteralPath $uk -Name DisplayName -Value $names[[string]$u.DisplayName] }
            if ([string]$u.Publisher -eq 'Case Analyser') { Set-ItemProperty -LiteralPath $uk -Name Publisher -Value 'Arcanix' }
            $setupIcon = Join-Path $branding 'mira-setup.ico'
            if ((Test-Path -LiteralPath $setupIcon) -and $u.DisplayIcon -and ([string]$u.DisplayIcon -ne $setupIcon)) {
                Set-ItemProperty -LiteralPath $uk -Name DisplayIcon -Value $setupIcon
            }
        }
        if ($moved) { Log "renamed $moved shortcut(s) to Arcanix MIRA" }
        # taskbar identity (System.AppUserModel.ID) on this installation's app shortcuts; once per installation
        # folder (marker in %LOCALAPPDATA%\CaseAnalyser), again whenever a shortcut was just renamed
        $marker = Join-Path $env:LOCALAPPDATA 'CaseAnalyser\shortcut-appid-v1.txt'
        $prev = if (Test-Path -LiteralPath $marker) { [string](Get-Content -LiteralPath $marker -Raw -ErrorAction SilentlyContinue) } else { '' }
        if ($moved -or $prev.Trim() -ine $dir) {
            $ids = 0; $failed = 0
            foreach ($folder in @($desktop, $newMenu)) {
                foreach ($app in @(@('Arcanix MIRA Process', 'Arcanix.MIRA.Process'), @('Arcanix MIRA Examine', 'Arcanix.MIRA.Examine'))) {
                    $lnk = Join-Path $folder ($app[0] + '.lnk')
                    if (-not (Test-Path -LiteralPath $lnk)) { continue }
                    $l = $shell.CreateShortcut($lnk)
                    if (("$($l.TargetPath) $($l.Arguments)").IndexOf($dir + '\', [StringComparison]::OrdinalIgnoreCase) -lt 0) { continue }
                    if (Set-LinkAppId $lnk $app[1]) { $ids++ } else { $failed++ }
                }
            }
            if (-not $failed) {
                New-Item -ItemType Directory -Force -Path (Split-Path -Parent $marker) | Out-Null
                Set-Content -LiteralPath $marker -Value $dir -Encoding UTF8
            }
            Log "taskbar id set on $ids shortcut(s)$(if ($failed) { ", $failed failed" })"
        }
    } catch { Log "shortcut rename skipped: $($_.Exception.Message)" }
}
# <<< shortcut-migration

# one updater at a time
$mutex = New-Object System.Threading.Mutex($false, 'Local\CaseAnalyserUpdate')
if (-not $mutex.WaitOne(0)) { Log 'another update is running - skipped'; Done 0 }

try {
    # ---------------------------------------------------------------- pinned installations never update
    $pin = Join-Path $Dir 'pinned.txt'
    if ((Test-Path -LiteralPath $pin) -and -not $Force) {
        if ($Show) {
            Write-Host 'This installation is pinned - automatic and manual updates are switched off.'
            Write-Host ''
            Get-Content -LiteralPath $pin | ForEach-Object { Write-Host "  $_" }
            Write-Host ''
            Write-Host 'To update anyway: run the setup program again without /noupdate and /version,'
            Write-Host "or delete $pin and choose 'Update Arcanix MIRA now' again."
        }
        Done 0
    }

    # former product name -> Arcanix MIRA shortcuts (every run, cheap and idempotent; also after "up to date")
    Update-LegacyShortcuts $Dir

    [System.Diagnostics.Process]::GetCurrentProcess().PriorityClass = 'BelowNormal'
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
    $py = Join-Path $Dir '.venv\Scripts\python.exe'
    Set-Location $Dir

    $info = Read-SourceInfo $Dir
    $ref  = 'main'
    $repo = $DefaultRepo
    if ($info -and $info.ref)  { $ref = [string]$info.ref }
    if ($info -and $info.repo) { $repo = ([string]$info.repo) -replace '\.git$', '' }
    $git = (Get-Command git -ErrorAction SilentlyContinue).Source
    if (-not $git) { $git = "$env:ProgramFiles\Git\cmd\git.exe" }
    $channel = Read-Channel
    if ($channel -eq 'stable') {
        $rel = Get-LatestReleaseTag $repo $git
        if (-not $rel) { Log 'stable channel: no release tag found (offline, or none published yet) - staying on the installed version'; Done 0 }
        if ($Show) { Log "stable channel: newest release $($rel.tag)" }
        $ref = $rel.tag
    }
    $useGit = (Test-Path -LiteralPath (Join-Path $Dir '.git')) -and (Test-Path -LiteralPath $git) -and
              -not ($info -and $info.mode -eq 'zip')

    $summary = ''
    $version = ''
    if ($useGit) {
        # ------------------------------------------------------------ git checkout
        & $git fetch -q origin $ref 2>&1 | Out-Null
        if ($LASTEXITCODE) { Log 'offline or GitHub unreachable - will retry'; Done 0 }
        $old = (& $git rev-parse HEAD).Trim()
        $new = (& $git rev-parse FETCH_HEAD).Trim()
        if ($old -eq $new -and -not (Test-Path $PendingDeps) -and -not $Force) {
            if ($Show) { Log 'Already up to date.' }
            Done 0
        }
        if ($old -ne $new) {
            $changed  = & $git diff --name-only $old $new
            $subjects = & $git log --format='- %s' "$old..$new"
            & $git reset -q --hard FETCH_HEAD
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
        $version = (& $git log -1 --format='%h %s').Trim()
    } else {
        # ------------------------------------------------------------ zip install (no git needed)
        $old = ''
        $prevEntries = @()
        if ($info -and $info.sha)     { $old = [string]$info.sha }
        if ($info -and $info.entries) { $prevEntries = @($info.entries) }
        $new = Get-RemoteSha $repo $ref
        if (-not $new) { Log 'offline or GitHub unreachable - will retry'; Done 0 }
        if ($old -eq $new -and -not (Test-Path $PendingDeps) -and -not $Force) {
            if ($Show) { Log 'Already up to date.' }
            Done 0
        }
        if ($old -ne $new) {
            $cache = Join-Path $Data 'downloads'
            New-Item -ItemType Directory -Force -Path $cache | Out-Null
            $zip = Join-Path $cache 'source-update.zip'
            try {
                if (Test-Path -LiteralPath $zip) { Remove-Item -LiteralPath $zip -Force }
                Invoke-WebRequest -UseBasicParsing -Uri "$repo/archive/$new.zip" -OutFile $zip -ErrorAction Stop
            } catch { Log "download failed ($($_.Exception.Message)) - will retry"; Done 0 }
            if (-not (Test-Path -LiteralPath $zip) -or (Get-Item -LiteralPath $zip).Length -lt 200000) {
                Log 'the downloaded update is incomplete - will retry'; Done 0
            }
            $reqBefore = Hash-Requirements
            try { $entries = @(Install-SourceZip $zip $Dir $prevEntries) }
            catch { Log "$($_.Exception.Message) - will retry"; Done 1 }
            Write-SourceInfo $Dir 'zip' $repo $ref $new $entries
            Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue
            $oldShort = if ($old) { $old.Substring(0, 7) } else { '(unknown)' }
            Log "updated $oldShort -> $($new.Substring(0,7))"
            if ((Hash-Requirements) -ne $reqBefore) { New-Item -ItemType File -Force -Path $PendingDeps | Out-Null }
            $summary = "version $($new.Substring(0,7))"
            if ($old) {
                try {
                    $api = ($repo -replace '^https://github\.com/', 'https://api.github.com/repos/') + "/compare/$old...$new"
                    $cmp = Invoke-RestMethod -UseBasicParsing -Uri $api -UserAgent 'case-analyser-setup' -ErrorAction Stop
                    $subjects = @($cmp.commits | ForEach-Object { ([string]$_.commit.message -split "`n")[0] })
                    [array]::Reverse($subjects)
                    $subjects | ForEach-Object { Log "  - $_" }
                    if ($subjects.Count) { $summary = $subjects[0] }
                    if ($subjects.Count -gt 1) { $summary += " (+$($subjects.Count - 1) more)" }
                } catch {}
            }
        }
        $version = $new.Substring(0, 7)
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
            Log 'library install failed (Arcanix MIRA open?) - will retry next run'
            Toast 'Arcanix MIRA update waiting' 'Close MIRA Process and MIRA Examine so the update can finish installing.'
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
        version    = $version
        tests_ok   = $testsOk
        tests      = "$last"
    }
    $status | ConvertTo-Json | Set-Content -Path $StatusFile -Encoding UTF8

    $running = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
               Where-Object { $_.CommandLine -match 'launch\.pyw|analyser' }
    $restart = if ($running) { ' Restart Arcanix MIRA Process / Examine to use it.' } else { '' }
    if ($testsOk) {
        Toast 'Arcanix MIRA updated' ("$summary" + $restart).Trim()
    } else {
        Toast 'Arcanix MIRA updated - tests FAILED' "$last. Details: $Log"
    }
    Done 0
}
finally {
    $mutex.ReleaseMutex() | Out-Null
}
