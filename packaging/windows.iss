#ifndef StageDir
  #error StageDir must be defined
#endif
#ifndef ProductVersion
  #error ProductVersion must be defined
#endif
[Setup]
AppId=OptimizeVDB
AppName=OptimizeVDB
AppVersion={#ProductVersion}
DefaultDirName={localappdata}\Programs\OptimizeVDB
DefaultGroupName=OptimizeVDB
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
UsePreviousAppDir=no
UninstallDisplayIcon={app}\payload\OptimizeVDB.exe
Compression=lzma2/fast
SolidCompression=yes
SetupLogging=yes
CloseApplications=yes
RestartApplications=no
[Files]
; Extract only the first-party prerequisite script and manifest, not a runtime binary.
Source: "vc-runtime.ps1"; Flags: dontcopy
Source: "{#StageDir}\notices\vc-runtime-prerequisite.json"; Flags: dontcopy
Source: "{#StageDir}\*"; DestDir: "{app}\payload"; Flags: ignoreversion recursesubdirs createallsubdirs
[Icons]
Name: "{autoprograms}\OptimizeVDB\OptimizeVDB"; Filename: "{app}\payload\OptimizeVDB.exe"
[Code]
// Never overwrite an old NSIS install or mix different runtime trees.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Params: String;
  ExitCode: Integer;
begin
  Result := '';
  if DirExists(ExpandConstant('{app}\payload')) then begin
    Result := 'Uninstall the previous OptimizeVDB version first.';
    Exit;
  end;

  ExtractTemporaryFile('vc-runtime.ps1');
  ExtractTemporaryFile('vc-runtime-prerequisite.json');
  Params := '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' +
    ExpandConstant('{tmp}\vc-runtime.ps1') + '" -Manifest "' +
    ExpandConstant('{tmp}\vc-runtime-prerequisite.json') + '"';
  if WizardSilent then
    Params := Params + ' -Quiet';
  Log('Checking Microsoft VC++ x64 system runtime');
  { The current Setup engine is x86; explicitly launch 64-bit PowerShell. }
  if not Exec(ExpandConstant('{sysnative}\WindowsPowerShell\v1.0\powershell.exe'),
      Params, ExpandConstant('{tmp}'), SW_HIDE, ewWaitUntilTerminated, ExitCode) then begin
    Result := 'Cannot start Microsoft runtime prerequisite check: ' + SysErrorMessage(ExitCode);
    Exit;
  end;
  Log('Microsoft runtime prerequisite exit code: ' + IntToStr(ExitCode));
  if ExitCode = 3010 then begin
    NeedsRestart := True;
    Result := 'Restart Windows and run OptimizeVDB Setup again.';
  end else if ExitCode <> 0 then
    Result := 'Microsoft VC++ x64 runtime is required. Check your internet connection and allow the Microsoft installer to run. See ' +
      ExpandConstant('{localappdata}\OptimizeVDB-vc-runtime.log');
end;
