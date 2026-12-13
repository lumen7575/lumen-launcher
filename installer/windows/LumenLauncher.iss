; Установщик Lumen Launcher для Windows (Inno Setup 6).
; Собирается командой tools\build.ps1; вручную:
;   ISCC.exe /DAppVersion=1.2.0 installer\windows\LumenLauncher.iss
;
; По умолчанию ставится только для текущего пользователя (без прав администратора) в
; %LOCALAPPDATA%\Programs\Lumen Launcher — так работает встроенное автообновление.
; Данные игрока (%APPDATA%\LumenLauncher: сборки, миры, аккаунты) при удалении программы сохраняются.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\LumenLauncher"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\release"
#endif
; AppId и AppName можно переопределить для тестовой сборки (/DAppId=... /DAppName=...), чтобы она не
; пересекалась с установленным лаунчером
#ifndef AppId
  #define AppId "{{7E3C1F52-9B1E-4C0A-9F5D-3A2B8C6D1E47}"
#endif
#ifndef AppName
  #define AppName "Lumen Launcher"
#endif
#define AppExe "LumenLauncher.exe"

[Setup]
AppId={#AppId}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Lumen
VersionInfoVersion={#AppVersion}
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName} Setup
DefaultDirName={autopf}\Lumen Launcher
DefaultGroupName=Lumen Launcher
DisableProgramGroupPage=yes
DisableReadyPage=no
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#OutputDir}
OutputBaseFilename=LumenLauncher-{#AppVersion}-Setup
SetupIconFile=..\..\assets\lumen.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
WizardStyle=modern
Compression=lzma2/ultra64
SolidCompression=yes
CloseApplications=yes
RestartApplications=no
ShowLanguageDialog=auto

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
russian.KeepData=Ваши сборки, миры и аккаунты хранятся отдельно (%APPDATA%\LumenLauncher) и останутся на месте.
english.KeepData=Your modpacks, worlds and accounts are stored separately (%APPDATA%\LumenLauncher) and are kept.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
; файлы прежней версии программы (не данные игрока) — чтобы не оставались устаревшие библиотеки
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Messages]
russian.FinishedLabel=Установка [name] завершена.%n%nЗапустить лаунчер можно ярлыком на рабочем столе или из меню «Пуск».
english.FinishedLabel=Setup has finished installing [name].%n%nStart the launcher from the desktop or Start menu shortcut.

[Code]
procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpReady then
    WizardForm.ReadyMemo.Lines.Add(#13#10 + ExpandConstant('{cm:KeepData}'));
end;
