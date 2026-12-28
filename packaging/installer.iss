; Inno Setup script for 人走屏灭 / Presence Screen.
;
;   "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" packaging\installer.iss
;
; Build order: PyInstaller first (packaging\presence-screen.spec), then this.
; The installer is per-user: no UAC prompt, no admin rights needed.
;
; ChineseSimplified.isl is taken from the official Inno Setup source tree
; (jrsoftware/issrc, Files/Languages/ChineseSimplified.isl) and is redistributed
; under the same terms as Inno Setup itself.

#define AppName "人走屏灭"
#define AppNameEn "Presence Screen"
#define AppVersion "1.2.0"
#define AppPublisher "1Lany2a"
#define AppUrl "https://github.com/1Lany2a/presence-screen"
#define AppExe "PresenceScreen.exe"
#ifndef AppSourceDir
  #define AppSourceDir "..\dist\PresenceScreen"
#endif

[Setup]
; A stable AppId keeps upgrades in one place; never change it after release.
AppId={{6F1C9A52-3B74-4C8E-9A13-5D2B7E4F0C81}
AppName={#AppName} ({#AppNameEn})
AppVersion={#AppVersion}
AppVerName={cm:Product} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppUrl}
AppSupportURL={#AppUrl}/issues
AppUpdatesURL={#AppUrl}/releases
DefaultDirName={autopf}\Presence Screen
DefaultGroupName={cm:Product}
DisableProgramGroupPage=yes
LicenseFile=..\LICENSE
OutputDir=..\dist
OutputBaseFilename=PresenceScreen-{#AppVersion}-setup
SetupIconFile=..\assets\app.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName} ({#AppNameEn})
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; per-user install: no administrator rights, no UAC prompt
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
VersionInfoVersion={#AppVersion}
VersionInfoDescription={#AppName} setup

[Languages]
Name: "chinesesimplified"; MessagesFile: "languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
english.Product=Presence Screen
chinesesimplified.Product=人走屏灭
english.StartAtLogin=Start in the background when I sign in
chinesesimplified.StartAtLogin=开机时自动启动（后台运行，不弹窗口）
english.StartOptions=Startup options:
chinesesimplified.StartOptions=启动选项：
english.RemoveData=Delete settings, logs and enrolled face data too? Choose No to keep them for reinstall.
chinesesimplified.RemoveData=是否同时删除设置、日志和已录入的人脸数据？选“否”保留（下次安装还能继续用）。

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "autostart"; Description: "{cm:StartAtLogin}"; GroupDescription: "{cm:StartOptions}"; Flags: unchecked

[Files]
Source: "{#AppSourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{cm:Product}"; Filename: "{app}\{#AppExe}"; Parameters: "--settings"; WorkingDir: "{app}"
Name: "{group}\{cm:UninstallProgram,{cm:Product}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{cm:Product}"; Filename: "{app}\{#AppExe}"; Parameters: "--settings"; WorkingDir: "{app}"; Tasks: desktopicon
Name: "{userstartup}\{cm:Product}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: autostart

[Run]
Filename: "{app}\{#AppExe}"; Parameters: "--settings"; Description: "{cm:LaunchProgram,{cm:Product}}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; make sure no copy keeps the camera busy while files are being removed
Filename: "{cmd}"; Parameters: "/c taskkill /f /im {#AppExe} >nul 2>&1"; Flags: runhidden; RunOnceId: "KillApp"

[Code]
{ Settings, logs, downloaded models and the face template live in
  %APPDATA%\presence-screen. They are personal (a face embedding), so ask. }
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{userappdata}\presence-screen');
    if DirExists(DataDir) and not UninstallSilent then
    begin
      { A silent uninstall keeps the data: deleting someone's enrolled face
        template cannot be undone, and a scripted uninstall must not decide it. }
      if MsgBox(CustomMessage('RemoveData') + #13#10 + #13#10 + DataDir,
                mbConfirmation, MB_YESNO) = IDYES then
        DelTree(DataDir, True, True, True);
    end;
  end;
end;
