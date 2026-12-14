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
; сборка для Windows 7 (tools\build.ps1 -Variant win7): /DMinVersion=6.1sp1 /DOutputSuffix=-Windows7. AppId тот же —
; после перехода на Windows 10/11 обычная версия ставится поверх
#ifndef MinVersion
  #define MinVersion "10.0"
#endif
#ifndef OutputSuffix
  #define OutputSuffix ""
#endif
; функция, по которой установщик для Windows 7 проверяет обновление KB2533623 (переопределяется только в проверке)
#ifndef CheckProc
  #define CheckProc "AddDllDirectory"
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
MinVersion={#MinVersion}
OutputDir={#OutputDir}
OutputBaseFilename=LumenLauncher-{#AppVersion}{#OutputSuffix}-Setup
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
russian.NeedKB2533623=Для Lumen Launcher на Windows 7 нужно обновление Windows KB2533623 (входит в обычные обновления Windows 7 SP1).%n%nУстановите обновления через «Центр обновления Windows» (или KB2533623 с сайта Microsoft) и запустите установку снова.
english.NeedKB2533623=Lumen Launcher on Windows 7 needs Windows update KB2533623 (part of the regular Windows 7 SP1 updates).%n%nInstall updates via Windows Update (or KB2533623 from Microsoft) and run Setup again.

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

#if MinVersion != "10.0"
// Сборка для Windows 7: Python 3.8 загружает библиотеки через AddDllDirectory — она есть только с KB2533623
function GetModuleHandle(lpModuleName: String): THandle;
  external 'GetModuleHandleW@kernel32.dll stdcall';
function GetProcAddress(hModule: THandle; lpProcName: AnsiString): THandle;
  external 'GetProcAddress@kernel32.dll stdcall';

function InitializeSetup(): Boolean;
begin
  Result := GetProcAddress(GetModuleHandle('kernel32.dll'), '{#CheckProc}') <> 0;
  if not Result then
    SuppressibleMsgBox(CustomMessage('NeedKB2533623'), mbCriticalError, MB_OK, IDOK);
end;
#endif
