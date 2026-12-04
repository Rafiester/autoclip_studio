#define AppName "AutoClip Studio"
#define AppVersion "1.0.0"
#define AppExe "AutoClipStudio.exe"
#define AppUserModelId "AutoClip.Studio"

[Setup]
AppId={{16022052-DEA3-4321-B240-28D17423C827}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Rafiester
AppPublisherURL=https://github.com/Rafiester/autoclip_studio
VersionInfoVersion={#AppVersion}.0
MinVersion=10.0.22000
DefaultDirName={localappdata}\Programs\AutoClip Studio
DefaultGroupName={#AppName}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#AppExe}
SetupIconFile=..\autoclip_studio\assets\autoclip.ico
OutputDir=..\release
OutputBaseFilename=AutoClip-Studio-v{#AppVersion}-Windows-x64-Setup
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Files]
Source: "..\dist\windows\standalone\AutoClipStudio\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Tasks]
Name: desktopicon; Description: "Create a desktop shortcut"; Flags: unchecked

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"; AppUserModelID: "{#AppUserModelId}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon; AppUserModelID: "{#AppUserModelId}"

[Run]
Filename: "{app}\{#AppExe}"; Description: "Launch AutoClip Studio"; Flags: nowait postinstall skipifsilent
