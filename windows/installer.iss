; Inno Setup 6 script for Answer Booklet Scanner (Windows 64-bit)
; Requires dist\AnswerBookletScanner\ built by PyInstaller (`build_windows.bat`).
; Optionally bundles any offline driver installers placed in windows\drivers\.

#define AppName "Answer Booklet Scanner"
#define AppVersion "1.0.0"
#define AppExeName "AnswerBookletScanner.exe"
#define DistDir "..\dist\AnswerBookletScanner"

[Setup]
AppId={{7B2E4C9A-6E1D-4F3A-9C88-5A3B7E2D1F01}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Scanner App
DefaultDirName={autopf}\AnswerBookletScanner
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
OutputDir=output
OutputBaseFilename=AnswerBookletScanner-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#DistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\INSTRUCTIONS.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "setup_drivers.ps1"; DestDir: "{app}\windows"; Flags: ignoreversion
Source: "drivers\*"; DestDir: "{app}\windows\drivers"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"
Name: "{group}\Check and Install Scanner Drivers"; Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-ExecutionPolicy Bypass -NoExit -File ""{app}\windows\setup_drivers.ps1"""
Name: "{group}\Setup Instructions"; Filename: "{app}\INSTRUCTIONS.md"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon

[Run]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-ExecutionPolicy Bypass -NoExit -File ""{app}\windows\setup_drivers.ps1"""; Description: "Check and install scanner drivers (Ricoh fi-8170 / common brands)"; Flags: postinstall runascurrentuser waituntilterminated skipifsilent
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(AppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
