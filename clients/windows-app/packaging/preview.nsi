; makensis -DSTAGE=<absolute payload directory> -DOUTPUT=<absolute exe path> preview.nsi
Unicode true
RequestExecutionLevel user
!include "MUI2.nsh"
!include "x64.nsh"
Name "Flare"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\Flare Preview"
SetCompressor /SOLID lzma
!define APP "$INSTDIR\bin\freefall-desktop.exe"
!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\FlarePreview"
!define MUI_ICON "${STAGE}/Flare.ico"
!define MUI_UNICON "${STAGE}/Flare.ico"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TEXT "Setup will install Flare Preview for your Windows account. Close any running copy of Flare first.$\r$\n$\r$\nPython is included. Microsoft Edge WebView2 Runtime is required."
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_LICENSE "${STAGE}/LICENSE"
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "${APP}"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_OK "Flare requires 64-bit Windows."
    Abort
  ${EndIf}
FunctionEnd

Section "Flare"
  SetShellVarContext current
  SetOutPath "$INSTDIR"
  File /r "${STAGE}/*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  SetOutPath "$INSTDIR\bin"
  CreateShortcut "$SMPROGRAMS\Flare.lnk" "${APP}" "" "$INSTDIR\Flare.ico" 0
  CreateShortcut "$DESKTOP\Flare.lnk" "${APP}" "" "$INSTDIR\Flare.ico" 0
  WriteRegStr HKCU "${KEY}" "DisplayName" "Flare Preview"
  WriteRegStr HKCU "${KEY}" "DisplayVersion" "0.4.1-preview.1"
  WriteRegStr HKCU "${KEY}" "DisplayIcon" "$INSTDIR\Flare.ico"
  WriteRegStr HKCU "${KEY}" "Publisher" "Ali Aftab"
  WriteRegStr HKCU "${KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${KEY}" "NoRepair" 1
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  Delete "$SMPROGRAMS\Flare.lnk"
  Delete "$DESKTOP\Flare.lnk"
  DeleteRegKey HKCU "${KEY}"
  Delete "$INSTDIR\bin\freefall-desktop.exe"
  Delete "$INSTDIR\bin\WebView2Loader.dll"
  RMDir "$INSTDIR\bin"
  RMDir /r "$INSTDIR\brain\python"
  RMDir "$INSTDIR\brain"
  Delete "$INSTDIR\Flare.ico"
  Delete "$INSTDIR\LICENSE"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
SectionEnd
