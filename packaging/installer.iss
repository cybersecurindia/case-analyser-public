; Arcanix MIRA - Inno Setup 6.3+ script (built by build.bat)
;
;   ISCC /DAppVersion=0.1.0 /DSourceDir=<...>\build\pyinstaller\dist\CaseAnalyser /DRedistDir=<...>\build\redist
;        /DOutputDir=<...>\dist packaging\installer.iss
;
; Per-machine install to "C:\Program Files\Case Analyser" (CaseProcessor.exe, CaseExaminer.exe, _internal\, tools\).
; Start menu (folder "Arcanix MIRA"): Arcanix MIRA Process, Arcanix MIRA Examine, Generate demo data (-> Documents\CaseAnalyser Demo of the user who
; runs it). Optional desktop icons. Explorer integration (Windows cannot associate a folder by its name ending,
; and "case.db" is not an extension):
;   * right-click any folder            -> "Open in Arcanix MIRA Examine"   (a *.case folder, or a folder holding one)
;   * right-click inside a folder        -> "Open in Arcanix MIRA Examine"   (background of an opened *.case folder)
;   * right-click a .db file (case.db)   -> "Open in Arcanix MIRA Examine"   (extra verb only; the default .db handler is kept)
; Cases (Documents\Cases or wherever they were created) and per-user data (%LOCALAPPDATA%\CaseAnalyser) are never
; removed by the uninstaller.

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\build\pyinstaller\dist\CaseAnalyser"
#endif
#ifndef RedistDir
  #define RedistDir "..\build\redist"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif
#if Ver < EncodeVer(6, 3, 0)
  #error Inno Setup 6.3 or newer is required (winget install -e --id JRSoftware.InnoSetup)
#endif

#define AppName "Arcanix MIRA"
#define AppPublisherName "Arcanix"
; install folder and AppId are unchanged from the former product name "Case Analyser": upgrades find the existing
; installation (same AppId), and existing shortcuts / scripts that point at the folder keep working
#define InstallFolder "Case Analyser"
#define ExamVerb "CaseAnalyser.OpenInExaminer"

[Setup]
AppId={{6B0E5C1A-3F5E-4C55-9A57-2C3F7A0D9E41}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisherName}
VersionInfoVersion={#AppVersion}
VersionInfoDescription={#AppName} Setup
DefaultDirName={autopf}\{#InstallFolder}
DefaultGroupName={#AppName}
; upgrades from "Case Analyser": use the new Start menu folder (the old one is removed in [InstallDelete])
UsePreviousGroup=no
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir={#OutputDir}
OutputBaseFilename=CaseAnalyser-Setup-{#AppVersion}
SetupIconFile=branding\mira-setup.ico
UninstallDisplayIcon={app}\CaseExaminer.exe
UninstallDisplayName={#AppName} {#AppVersion}
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
LZMANumBlockThreads=4
ChangesAssociations=yes
; Running apps and ingest jobs hold these mutexes (analyser/desktop/instance.py, analyser/runtime.py): Setup asks
; to close them instead of replacing files under a running process.
AppMutex=CaseAnalyser.processor,CaseAnalyser.examiner,CaseAnalyser.ingest
CloseApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Messages]
SetupAppRunningError=MIRA Process, MIRA Examine or a processing job is still running.%n%nClose the applications (and wait for running processing jobs to finish or cancel them in MIRA Process), then click OK to continue.

[Tasks]
Name: "desktopicon"; Description: "Create &desktop icons"; GroupDescription: "Additional icons:"; Flags: unchecked
Name: "explorer"; Description: "Add ""Open in Arcanix MIRA Examine"" to the Explorer context menu of folders and case.db"; GroupDescription: "Explorer integration:"

[InstallDelete]
; a clean runtime folder on upgrade (no stale modules from an older version)
Type: filesandordirs; Name: "{app}\_internal"
; shortcuts of the former product name (Case Analyser: Case Processor / Case Examiner) - replaced by [Icons]
Type: filesandordirs; Name: "{autoprograms}\Case Analyser"
Type: files; Name: "{autodesktop}\Case Processor.lnk"
Type: files; Name: "{autodesktop}\Case Examiner.lnk"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
#ifexist AddBackslash(RedistDir) + "MicrosoftEdgeWebview2Setup.exe"
Source: "{#RedistDir}\MicrosoftEdgeWebview2Setup.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall; Check: NeedsWebView2
#endif

[Icons]
Name: "{group}\Arcanix MIRA Process"; Filename: "{app}\CaseProcessor.exe"; WorkingDir: "{app}"; Comment: "Create cases, add evidence and run processing"
Name: "{group}\Arcanix MIRA Examine"; Filename: "{app}\CaseExaminer.exe"; WorkingDir: "{app}"; Comment: "Open and analyse a case"
Name: "{group}\Generate demo data"; Filename: "{app}\CaseProcessor.exe"; Parameters: "--demo-data"; WorkingDir: "{app}"; Comment: "Write the fictional Operation Silver Harbour dataset to Documents\CaseAnalyser Demo"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Arcanix MIRA Process"; Filename: "{app}\CaseProcessor.exe"; WorkingDir: "{app}"; Tasks: desktopicon
Name: "{autodesktop}\Arcanix MIRA Examine"; Filename: "{app}\CaseExaminer.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Registry]
; Win+R "CaseExaminer" / "CaseProcessor"
Root: HKLM; Subkey: "Software\Microsoft\Windows\CurrentVersion\App Paths\CaseExaminer.exe"; ValueType: string; ValueName: ""; ValueData: "{app}\CaseExaminer.exe"; Flags: uninsdeletekey
Root: HKLM; Subkey: "Software\Microsoft\Windows\CurrentVersion\App Paths\CaseProcessor.exe"; ValueType: string; ValueName: ""; ValueData: "{app}\CaseProcessor.exe"; Flags: uninsdeletekey
; folders
Root: HKA; Subkey: "Software\Classes\Directory\shell\{#ExamVerb}"; ValueType: string; ValueName: ""; ValueData: "Open in Arcanix MIRA Examine"; Flags: uninsdeletekey; Tasks: explorer
Root: HKA; Subkey: "Software\Classes\Directory\shell\{#ExamVerb}"; ValueType: string; ValueName: "Icon"; ValueData: """{app}\CaseExaminer.exe"",0"; Tasks: explorer
Root: HKA; Subkey: "Software\Classes\Directory\shell\{#ExamVerb}\command"; ValueType: string; ValueName: ""; ValueData: """{app}\CaseExaminer.exe"" ""%1"""; Tasks: explorer
; inside an opened folder (background)
Root: HKA; Subkey: "Software\Classes\Directory\Background\shell\{#ExamVerb}"; ValueType: string; ValueName: ""; ValueData: "Open in Arcanix MIRA Examine"; Flags: uninsdeletekey; Tasks: explorer
Root: HKA; Subkey: "Software\Classes\Directory\Background\shell\{#ExamVerb}"; ValueType: string; ValueName: "Icon"; ValueData: """{app}\CaseExaminer.exe"",0"; Tasks: explorer
Root: HKA; Subkey: "Software\Classes\Directory\Background\shell\{#ExamVerb}\command"; ValueType: string; ValueName: ""; ValueData: """{app}\CaseExaminer.exe"" ""%V"""; Tasks: explorer
; case.db (extra verb on .db files; does not take over the default .db handler)
Root: HKA; Subkey: "Software\Classes\SystemFileAssociations\.db\shell\{#ExamVerb}"; ValueType: string; ValueName: ""; ValueData: "Open in Arcanix MIRA Examine"; Flags: uninsdeletekey; Tasks: explorer
Root: HKA; Subkey: "Software\Classes\SystemFileAssociations\.db\shell\{#ExamVerb}"; ValueType: string; ValueName: "Icon"; ValueData: """{app}\CaseExaminer.exe"",0"; Tasks: explorer
Root: HKA; Subkey: "Software\Classes\SystemFileAssociations\.db\shell\{#ExamVerb}\command"; ValueType: string; ValueName: ""; ValueData: """{app}\CaseExaminer.exe"" ""%1"""; Tasks: explorer
; "Open with" list entry for case.db
Root: HKA; Subkey: "Software\Classes\Applications\CaseExaminer.exe"; ValueType: string; ValueName: "FriendlyAppName"; ValueData: "Arcanix MIRA Examine"; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\Classes\Applications\CaseExaminer.exe\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\CaseExaminer.exe"" ""%1"""
Root: HKA; Subkey: "Software\Classes\Applications\CaseExaminer.exe\SupportedTypes"; ValueType: string; ValueName: ".db"; ValueData: ""

[Run]
#ifexist AddBackslash(RedistDir) + "MicrosoftEdgeWebview2Setup.exe"
Filename: "{tmp}\MicrosoftEdgeWebview2Setup.exe"; Parameters: "/silent /install"; StatusMsg: "Installing the Microsoft Edge WebView2 Runtime..."; Flags: waituntilterminated; Check: NeedsWebView2
#endif
Filename: "{app}\CaseProcessor.exe"; Description: "Start Arcanix MIRA Process"; Flags: nowait postinstall skipifsilent unchecked

[UninstallDelete]
; only what the applications create inside the program folder; cases and %LOCALAPPDATA%\CaseAnalyser are kept
Type: filesandordirs; Name: "{app}\_internal\__pycache__"

[Code]
const
  WebView2Key = 'Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';

function HasWebView2Version(RootKey: Integer; SubKey: String): Boolean;
var
  V: String;
begin
  Result := RegQueryStringValue(RootKey, SubKey, 'pv', V) and (V <> '') and (V <> '0.0.0.0');
end;

function NeedsWebView2: Boolean;
begin
  Result := not (HasWebView2Version(HKLM, 'SOFTWARE\WOW6432Node\' + WebView2Key) or
                 HasWebView2Version(HKLM, 'SOFTWARE\' + WebView2Key) or
                 HasWebView2Version(HKCU, 'Software\' + WebView2Key));
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and NeedsWebView2 then
    Log('WebView2 Runtime still missing after setup - the applications will show a hint on start.');
end;
