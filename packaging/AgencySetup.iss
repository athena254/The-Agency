; The Agency -- Inno Setup installer script (build via build_installer.ps1).
; The frozen application lives in ..\dist-installer\Agency (PyInstaller onedir,
; produced from packaging\Agency.spec). NO secret of any kind is packaged:
; first run creates %LOCALAPPDATA%\TheAgency\.env from a template and prompts
; for the API key there. Runtime data NEVER lives in {app} and is preserved
; across upgrade/uninstall (only the app dir itself is removed on uninstall).

#define MyAppName "The Agency"
#define MyAppVersion GetStringFileInfo(SourcePath + "..\dist-installer\Agency\Agency.exe", "ProductVersion")
#define MyAppPublisher "Danny Dis"
#define MyAppExeName "Agency.exe"

[Setup]
AppId={{7F3A9C2E-4B6D-4E8A-9C1F-2D5B8A0E6F47}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL=https://github.com/athena254/The-Agency
DefaultDirName={autopf}\The Agency
DefaultGroupName=The Agency
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
MinVersion=10.0
OutputDir=..\dist-installer
OutputBaseFilename=Setup_TheAgency_v{#MyAppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}
ChangesAssociations=no
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Files]
Source: "..\dist-installer\Agency\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs solidbreak
#if FileExists("vendor\vc_redist.x64.exe")
; Bundled only when packaging\vendor\vc_redist.x64.exe was staged first
; (build_installer.ps1 -VcRedistPath). Absent => setup still succeeds.
Source: "vendor\vc_redist.x64.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall
#endif

[Icons]
Name: "{autoprograms}\The Agency"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\The Agency"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
#if FileExists("vendor\vc_redist.x64.exe")
Filename: "{tmp}\vc_redist.x64.exe"; Parameters: "/install /quiet /norestart"; StatusMsg: "Installing Visual C++ runtime..."; Flags: waituntilterminated
#endif
Filename: "{app}\{#MyAppExeName}"; Description: "Launch The Agency"; Flags: nowait postinstall skipifsilent unchecked

[UninstallDelete]
; Remove the application directory only. User data under
; %LOCALAPPDATA%\TheAgency (.env with the API key, databases, logs) is kept.
Type: filesandordirs; Name: "{app}"
