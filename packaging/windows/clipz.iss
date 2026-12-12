; Inno Setup script. Build with:  iscc /DAppVersion=2.0.0 packaging\windows\clipz.iss   (after PyInstaller)
#ifndef AppVersion
  #define AppVersion "2.0.0"
#endif

[Setup]
AppId={{6A1D0B77-4C4E-4F0E-9D9A-C11F2E000001}
AppName=Clipz
AppVersion={#AppVersion}
AppPublisher=Clipz
DefaultDirName={autopf}\Clipz
DefaultGroupName=Clipz
OutputDir=..\..\dist
OutputBaseFilename=Clipz-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\Clipz.exe
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
WizardStyle=modern

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "startup"; Description: "Start Clipz when I sign in (minimized to the tray)"; GroupDescription: "Startup:"

[Files]
Source: "..\..\dist\Clipz\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion createallsubdirs

[Icons]
Name: "{group}\Clipz"; Filename: "{app}\Clipz.exe"
Name: "{autodesktop}\Clipz"; Filename: "{app}\Clipz.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "Clipz"; ValueData: """{app}\Clipz.exe"" --background"; Flags: uninsdeletevalue; Tasks: startup

[Run]
Filename: "{app}\Clipz.exe"; Description: "Launch Clipz"; Flags: nowait postinstall skipifsilent
