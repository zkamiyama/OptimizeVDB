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
Source: "{#StageDir}\*"; DestDir: "{app}\payload"; Flags: ignoreversion recursesubdirs createallsubdirs
[Icons]
Name: "{autoprograms}\OptimizeVDB\OptimizeVDB"; Filename: "{app}\payload\OptimizeVDB.exe"
[Code]
// Never overwrite an old NSIS install or mix different runtime trees.
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if DirExists(ExpandConstant('{app}\payload')) then
    Result := 'Uninstall the previous OptimizeVDB version first.';
end;
