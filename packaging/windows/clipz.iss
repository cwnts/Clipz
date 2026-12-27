; Inno Setup script. After PyInstaller:  iscc /DAppVersion=<version> packaging\windows\clipz.iss
#ifndef AppVersion
  #error Pass the version, for example /DAppVersion=1.2.3
#endif

[Setup]
AppId={{6A1D0B77-4C4E-4F0E-9D9A-C11F2E000001}
AppName=Clipz
AppVersion={#AppVersion}
AppVerName=Clipz {#AppVersion}
AppPublisher=Clipz
AppPublisherURL=https://github.com/cwnts/Clipz
AppSupportURL=https://github.com/cwnts/Clipz/issues
VersionInfoVersion={#AppVersion}
DefaultDirName={autopf}\Clipz
DefaultGroupName=Clipz
DisableProgramGroupPage=yes
OutputDir=..\..\dist
OutputBaseFilename=Clipz-Setup-{#AppVersion}
SetupIconFile=..\icons\clipz.ico
Compression=lzma2
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
UninstallDisplayIcon={app}\Clipz.exe
UninstallDisplayName=Clipz
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
WizardStyle=modern
CloseApplications=force

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "startup"; Description: "Start Clipz when I sign in (minimized to the tray)"; GroupDescription: "Startup:"

[InstallDelete]
; Files of the previous version that this one no longer has must not be left behind.
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\ffmpeg"

[Files]
Source: "..\..\dist\Clipz\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion createallsubdirs

[Icons]
Name: "{group}\Clipz"; Filename: "{app}\Clipz.exe"
Name: "{autodesktop}\Clipz"; Filename: "{app}\Clipz.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "Clipz"; ValueData: """{app}\Clipz.exe"" --background"; Flags: uninsdeletevalue; Tasks: startup

[UninstallRun]
; A running app or recorder would keep its files from being removed. /T also ends the ffmpeg it started.
Filename: "{sys}\taskkill.exe"; Parameters: "/F /T /IM Clipz.exe"; Flags: runhidden; RunOnceId: "StopApp"
Filename: "{sys}\taskkill.exe"; Parameters: "/F /T /IM clipz-cli.exe"; Flags: runhidden; RunOnceId: "StopRecorder"

[Run]
Filename: "{app}\Clipz.exe"; Description: "Launch Clipz"; Flags: nowait postinstall skipifsilent
