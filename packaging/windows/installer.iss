; Inno Setup script for the Windows installer. Per-user install: no administrator rights.
; Build after PyInstaller, from the repository root:
;     iscc /DAppVersion=9.0.1 packaging\windows\installer.iss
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
LicenseFile=..\..\LICENSE

[Files]
Source: "..\..\dist\OfflineAIArchive\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\Offline AI Archive"; Filename: "{app}\OfflineAIArchive.exe"; Comment: "Start the Offline AI Archive and open it in your browser"
Name: "{group}\Uninstall Offline AI Archive"; Filename: "{uninstallexe}"
Name: "{userdesktop}\Offline AI Archive"; Filename: "{app}\OfflineAIArchive.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Run]
Filename: "{app}\OfflineAIArchive.exe"; Description: "Start Offline AI Archive now"; Flags: nowait postinstall skipifsilent

; Settings, keys and state live in %APPDATA%\Offline AI Archive and are kept on uninstall,
; so a reinstall keeps the signing key and the chosen archive folder.
