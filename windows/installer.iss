; Inno Setup 6 script for Answer Booklet Scanner (Windows 64-bit)
; Requires dist\AnswerBookletScanner\ built by PyInstaller (`build_windows.bat`).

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

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"
Name: "{group}\Setup Instructions"; Filename: "{app}\INSTRUCTIONS.md"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(AppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
