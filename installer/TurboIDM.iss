; ============================================================================
; TurboIDM — Single-File Windows Installer Script (Inno Setup 6)
; Compiles dist\TurboIDM\* into a single downloadable: TurboIDM-Setup.exe
;
; After installation finishes, TurboIDM automatically launches with `--first-run`,
; extracts the Browser Extension permanently to %LOCALAPPDATA%\TurboIDM\BrowserExtension,
; and automatically opens the user's browser with the Extension Add message & guide!
; ============================================================================

#define MyAppName "TurboIDM"
#define MyAppVersion "6.42.6"
#define MyAppPublisher "MD. ZIHAD"
#define MyAppExeName "TurboIDM.exe"

[Setup]
AppId={{8D6B4A2E-7A4E-4D1A-9F53-3B8E7C1A6420}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
VersionInfoCompany={#MyAppPublisher}
VersionInfoCopyright=Copyright (c) 2026 {#MyAppPublisher}
VersionInfoDescription=TurboIDM Installer
VersionInfoProductName={#MyAppName}
VersionInfoVersion={#MyAppVersion}.0
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
AllowNoIcons=yes
OutputDir=..\dist\installer
OutputBaseFilename=TurboIDM-Setup
SetupIconFile=..\assets\app_icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &Desktop shortcut"; GroupDescription: "Additional shortcuts:"
Name: "startupicon"; Description: "Start {#MyAppName} automatically with Windows"; GroupDescription: "Startup:"; Flags: unchecked

[Files]
; Full fast-startup PyInstaller bundle (includes Python runtime, PyQt6, yt-dlp, deno, curl-cffi, ffmpeg, assets, browser_extension)
Source: "..\dist\TurboIDM\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Also place a clean copy of the browser extension directly inside the install folder & permanent user folder
Source: "..\browser_extension\*"; DestDir: "{localappdata}\TurboIDM\BrowserExtension"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{group}\Install Browser Extension"; Filename: "{app}\{#MyAppExeName}"; Parameters: "--setup-extension"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
; Optional Start with Windows (Current User)
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "TurboIDM"; ValueData: """{app}\{#MyAppExeName}"""; Flags: uninsdeletevalue; Tasks: startupicon

[Run]
; Automatically launch TurboIDM right after install & trigger automatic Browser Extension setup popup + browser guide!
Filename: "{app}\{#MyAppExeName}"; Parameters: "--first-run"; Description: "Launch {#MyAppName} and open Browser Extension Setup"; Flags: nowait postinstall skipifsilent

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  { Ensure any minimized system-tray TurboIDM instance is cleanly terminated before overwriting files & binding port 26143 }
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM TurboIDM.exe /T', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM TurboIDM-Portable.exe /T', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(400);
  Result := '';
end;
