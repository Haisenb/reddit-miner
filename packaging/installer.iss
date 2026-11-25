; Inno Setup 6 script for the Reddit Miner installation wizard (run through packaging\build.bat,
; which passes /DAppVersion=<version>). Input: dist\reddit-miner\ from PyInstaller.
; Output: dist\RedditMiner-Setup-<version>.exe
;
; Installs for all users into Program Files (asks for administrator approval), adds Start menu
; and optional desktop shortcuts and a normal uninstaller (Settings > Apps). Each person's data
; stays in their own Documents\reddit-miner and is never touched by setup or uninstall.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppName "Reddit Miner"
#define AppExe "Reddit Miner.exe"

[Setup]
AppId={{A995100A-6304-4291-B05C-3DF64D0222A6}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
VersionInfoVersion={#AppVersion}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist
OutputBaseFilename=RedditMiner-Setup-{#AppVersion}
SetupIconFile=reddit-miner.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
CloseApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\reddit-miner\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; files from an older version that a new build no longer has
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
; start it as the person who ran setup (not as the administrator), so it uses their data folder
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent runasoriginaluser

[Code]
// Reddit Miner keeps running in the notification area, so stop it before files are replaced
// or removed. Its unfinished jobs show as paused at the next start.
procedure StopRunningCopies();
var
  Code: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM "Reddit Miner.exe"', '', SW_HIDE,
       ewWaitUntilTerminated, Code);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM "reddit-miner-cli.exe"', '', SW_HIDE,
       ewWaitUntilTerminated, Code);
  Sleep(500);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopRunningCopies();
  Result := '';
end;

function InitializeUninstall(): Boolean;
begin
  StopRunningCopies();
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and not UninstallSilent then
    MsgBox('Reddit Miner was removed. Your data (subreddits, exports, analyses) is still in ' +
           'Documents\reddit-miner; delete that folder yourself if you no longer need it.',
           mbInformation, MB_OK);
end;
