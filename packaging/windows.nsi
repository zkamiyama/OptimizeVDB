Unicode true
!include "MUI2.nsh"
Name "OptimizeVDB (development)"
OutFile "$%OVDB_INSTALLER%"
InstallDir "$LOCALAPPDATA\Programs\OptimizeVDB"
RequestExecutionLevel user
SetCompressor /SOLID lzma
!define MUI_ABORTWARNING
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"
Section "Application" SEC_APP
  SetShellVarContext current
  RMDir /r "$INSTDIR\payload"
  SetOutPath "$INSTDIR\payload"
  File /r "$%OVDB_STAGE%\*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateDirectory "$SMPROGRAMS\OptimizeVDB"
  CreateShortcut "$SMPROGRAMS\OptimizeVDB\OptimizeVDB.lnk" "$INSTDIR\payload\OptimizeVDB.exe"
  CreateShortcut "$SMPROGRAMS\OptimizeVDB\Uninstall.lnk" "$INSTDIR\Uninstall.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\OptimizeVDB" "DisplayName" "OptimizeVDB (development)"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\OptimizeVDB" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\OptimizeVDB" "InstallLocation" "$INSTDIR"
SectionEnd
Section "Uninstall"
  SetShellVarContext current
  Delete "$SMPROGRAMS\OptimizeVDB\OptimizeVDB.lnk"
  Delete "$SMPROGRAMS\OptimizeVDB\Uninstall.lnk"
  RMDir "$SMPROGRAMS\OptimizeVDB"
  RMDir /r "$INSTDIR\payload"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\OptimizeVDB"
SectionEnd
