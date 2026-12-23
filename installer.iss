; Script de instalador do Flow para Inno Setup 6
; Gere primeiro o executavel com: pyinstaller flow.spec --clean --noconfirm
; Depois abra este arquivo no Inno Setup e clique em Build -> Compile (ou rode .\build.ps1)

#define MyAppName "Flow"
#define MyAppVersion "1.5.2"
#define MyAppPublisher "RafaelParoni"
#define MyAppURL "https://github.com/RafaelParoni/Flow"
#define MyAppExeName "Flow.exe"

[Setup]
AppId={{8F5E3B2A-9D1C-4A7E-B6F0-3C2A1E9D4B55}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=Output
OutputBaseFilename=Flow-Setup-v{#MyAppVersion}
SetupIconFile=favicon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "autostart"; Description: "Iniciar o Flow automaticamente com o Windows"; GroupDescription: "Opções adicionais:"; Flags: unchecked

[Files]
Source: "dist\Flow\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Desinstalar {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "Flow"; ValueData: """{app}\{#MyAppExeName}"""; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "schtasks.exe"; Parameters: "/Create /TN ""FlowBootService"" /TR ""\""{app}\{#MyAppExeName}\"" --boot-service"" /SC ONSTART /RU ""SYSTEM"" /RL HIGHEST /F"; Flags: runhidden; Tasks: autostart
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "schtasks.exe"; Parameters: "/End /TN ""FlowBootService"""; Flags: runhidden; RunOnceId: "StopFlowBootService"
Filename: "taskkill.exe"; Parameters: "/F /IM {#MyAppExeName}"; Flags: runhidden; RunOnceId: "KillFlowExe"
Filename: "schtasks.exe"; Parameters: "/Delete /TN ""FlowBootService"" /F"; Flags: runhidden; RunOnceId: "RemoveFlowBootService"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  // Encerra o servico SYSTEM de boot e todos os processos Flow.exe antes de substituir arquivos
  Exec('schtasks.exe', '/End /TN "FlowBootService"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec('taskkill.exe', '/F /IM Flow.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(1000);
  Result := '';
end;
