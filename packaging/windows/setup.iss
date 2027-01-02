#ifndef Version
#error Version must be supplied by packaging/windows/build.py
#endif
[Setup]
AppId=FrameOurWork.Workbench.Calico
AppName=Frame-Our-Work
AppVersion={#Version}
DefaultDirName={localappdata}\Programs\FrameOurWork
DefaultGroupName=Frame-Our-Work
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist\windows\{#Version}
OutputBaseFilename=Frame-Our-Work-{#Version}-Setup
SetupIconFile=..\..\assets\fow.ico
UninstallDisplayIcon={app}\frame-our-work.exe
Compression=lzma2
WizardStyle=modern
CloseApplications=force
CloseApplicationsFilter=frame-our-work.exe
[Tasks]
Name: desktopicon; Description: "{cm:CreateDesktopIcon}"
[Files]
Source: "..\dist\windows\{#Version}\frame-our-work.exe"; DestDir: "{app}"
[Icons]
Name: "{group}\Frame-Our-Work"; Filename: "{app}\frame-our-work.exe"; IconFilename: "{app}\frame-our-work.exe"; AppUserModelID: "FrameOurWork.Workbench.Calico"
Name: "{userdesktop}\Frame-Our-Work"; Filename: "{app}\frame-our-work.exe"; IconFilename: "{app}\frame-our-work.exe"; AppUserModelID: "FrameOurWork.Workbench.Calico"; Tasks: desktopicon
[Run]
Filename: "{app}\frame-our-work.exe"; Description: "Launch Frame-Our-Work"; Flags: nowait postinstall; Check: ShouldLaunchAfterUpdate
[Code]
function HasUpdateParameter(): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if Uppercase(ParamStr(I)) = '/FOWUPDATE' then
    begin
      Result := True;
      Exit;
    end;
end;

function ShouldLaunchAfterUpdate(): Boolean;
begin
  Result := (not WizardSilent) or HasUpdateParameter();
end;
