; Inno Setup script for the Windows installer. Per-user install: no administrator rights.
; Build after PyInstaller, from the repository root:
;     iscc /DAppVersion=9.0.2 packaging\windows\installer.iss
; Output: dist\installer\OfflineAIArchive-Setup-<version>.exe
; Signing the installer needs a code-signing certificate (see packaging/README.md).

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6F1C2B9E-6D0A-4C7E-9B5A-2E4A8C1D7F30}
AppName=Offline AI Archive
AppVersion={#AppVersion}
AppPublisher=Offline AI Archive
DefaultDirName={localappdata}\Programs\Offline AI Archive
DefaultGroupName=Offline AI Archive
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\..\dist\installer
OutputBaseFilename=OfflineAIArchive-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName=Offline AI Archive
UninstallDisplayIcon={app}\OfflineAIArchive.exe
LicenseFile=..\..\LICENSE
SetupIconFile=app.ico
CloseApplications=force
CloseApplicationsFilter=*.exe,*.dll,*.pyd
RestartApplications=no
AlwaysShowDirOnReadyPage=yes
SetupMutex=OfflineAIArchiveSetup

[Files]
Source: "..\..\dist\OfflineAIArchive\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\Offline AI Archive"; Filename: "{app}\OfflineAIArchive.exe"; IconFilename: "{app}\OfflineAIArchive.exe"; Comment: "Open Offline AI Archive"
Name: "{group}\Uninstall Offline AI Archive"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Offline AI Archive"; Filename: "{app}\OfflineAIArchive.exe"; IconFilename: "{app}\OfflineAIArchive.exe"; Tasks: desktopicon; Comment: "Open Offline AI Archive"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"

[Run]
Filename: "{app}\OfflineAIArchive.exe"; Description: "Start Offline AI Archive now"; Flags: nowait postinstall skipifsilent

[Code]
function ImageRunning(const ImageName: String): Boolean;
var
  ResultCode: Integer;
begin
  Result := False;
  if Exec(ExpandConstant('{cmd}'),
          '/C tasklist /NH /FO CSV | findstr /I /C:"' + ImageName + '"',
          '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    Result := ResultCode = 0;
end;

function ArchiveRunning: Boolean;
begin
  Result := ImageRunning('OfflineAIArchive.exe') or ImageRunning('offline-ai-archive.exe');
end;

procedure TaskKillImage(const ImageName: String; Force: Boolean);
var
  ResultCode: Integer;
  Params: String;
begin
  if Force then
    Params := '/F /T /IM ' + ImageName
  else
    Params := '/T /IM ' + ImageName;
  Exec(ExpandConstant('{sys}\taskkill.exe'), Params, '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

function StopRunningArchive: String;
var
  Tries: Integer;
begin
  Result := '';
  if not ArchiveRunning then
    Exit;
  TaskKillImage('OfflineAIArchive.exe', False);
  TaskKillImage('offline-ai-archive.exe', False);
  Sleep(800);
  for Tries := 1 to 10 do
  begin
    if not ArchiveRunning then
      Exit;
    TaskKillImage('OfflineAIArchive.exe', True);
    TaskKillImage('offline-ai-archive.exe', True);
    Sleep(400);
  end;
  if ArchiveRunning then
    Result := 'Offline AI Archive is still running and Setup could not close it. End OfflineAIArchive.exe in Task Manager, then run Setup again.';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  NeedsRestart := False;
  Result := StopRunningArchive;
end;

function InitializeUninstall: Boolean;
begin
  Result := StopRunningArchive = '';
end;

// Settings, keys and state live in %APPDATA%\Offline AI Archive and are kept on uninstall,
// so a reinstall keeps the signing key and the chosen archive folder.
