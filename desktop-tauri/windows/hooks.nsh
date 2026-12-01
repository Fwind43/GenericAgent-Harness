; GA Harness: replace the Electron desktop build in place during the first Tauri install.
; Data is moved (never copied) before the Electron uninstaller runs, and the uninstaller only
; runs when nothing is left in the old data folders.

!include "StrFunc.nsh"
; Tauri's installer template already declares StrLoc; declaring it twice breaks makensis.
!ifndef StrLoc_INCLUDED
  ${StrLoc}
!endif

!define GAH_ELECTRON_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\7a4641ff-3cec-5e36-bea9-cbb40e3cae85"
!define GAH_ELECTRON_EXE "ga-harness-desktop.exe"

; Input on the stack: QuietUninstallString. Output: Electron install directory or "".
Function GAH_ParseElectronDir
  Exch $0
  Push $1
  Push $2
  Push $3
  StrCpy $1 $0 1
  StrCmp $1 '"' 0 +2
    StrCpy $0 $0 "" 1
  StrLen $3 "\Uninstall ${GAH_ELECTRON_EXE}"
  StrCpy $2 0
  loop:
    StrCpy $1 $0 $3 $2
    StrCmp $1 "" notfound
    StrCmp $1 "\Uninstall ${GAH_ELECTRON_EXE}" found
    IntOp $2 $2 + 1
    Goto loop
  found:
    StrCpy $0 $0 $2
    IfFileExists "$0\Uninstall ${GAH_ELECTRON_EXE}" done notfound
  notfound:
    StrCpy $0 ""
  done:
  Pop $3
  Pop $2
  Pop $1
  Exch $0
FunctionEnd

; Electron writes its uninstall key in the 64-bit registry view.
!macro GAH_ELECTRON_DIR ROOT OUT
  ${If} ${RunningX64}
    SetRegView 64
  ${EndIf}
  ReadRegStr ${OUT} ${ROOT} "${GAH_ELECTRON_KEY}" "QuietUninstallString"
  ${If} ${RunningX64}
    SetRegView lastused
  ${EndIf}
  Push ${OUT}
  Call GAH_ParseElectronDir
  Pop ${OUT}
!macroend

; Close a running Electron build (and its backend child processes) so its data is not locked.
!macro GAH_CLOSE_ELECTRON
  DetailPrint "Closing the running Electron build"
  nsExec::Exec 'taskkill /IM "${GAH_ELECTRON_EXE}" /T'
  Pop $R3
  Sleep 1500
  nsExec::Exec 'taskkill /F /IM "${GAH_ELECTRON_EXE}" /T'
  Pop $R3
  Sleep 1000
!macroend

; $R6 collects the items moved during this install so a partial move can be rolled back.
!macro GAH_MOVE_ELECTRON_ITEM NAME
  ${If} ${FileExists} "$R8\${NAME}\*.*"
  ${AndIfNot} ${FileExists} "$R7\${NAME}\*.*"
    DetailPrint "Moving ${NAME} from the Electron build"
    ClearErrors
    Rename "$R8\${NAME}" "$R7\${NAME}"
    ${If} ${Errors}
      DetailPrint "Could not move $R8\${NAME}"
    ${Else}
      StrCpy $R6 "$R6|${NAME}"
    ${EndIf}
  ${EndIf}
!macroend

!macro GAH_ROLLBACK_ELECTRON_ITEM NAME
  ${StrLoc} $R3 "$R6|" "|${NAME}|" ">"
  ${If} $R3 != ""
  ${AndIfNot} ${FileExists} "$R8\${NAME}\*.*"
    DetailPrint "Restoring ${NAME} to the Electron build"
    Rename "$R7\${NAME}" "$R8\${NAME}"
  ${EndIf}
!macroend

!macro NSIS_HOOK_PREINSTALL
  StrCpy $R8 ""
  ${If} $GahHandoff == 1
    ; An automatic handoff must leave the old executable and its data usable on failure.
    ${If} ${FileExists} "$INSTDIR\${GAH_ELECTRON_EXE}"
      Abort "Cannot install the migration build over the Electron recovery installation"
    ${EndIf}
  ${Else}
    !insertmacro GAH_ELECTRON_DIR SHCTX $R8
  ${EndIf}
  ${If} $R8 != ""
    ; Tauri app data always lives in the installing user's local app data.
    SetShellVarContext current
    StrCpy $R7 "$LOCALAPPDATA\${BUNDLEID}"
    ${If} $MultiUser.InstallMode == "AllUsers"
      SetShellVarContext all
    ${EndIf}
    CreateDirectory "$R7"
    !insertmacro GAH_CLOSE_ELECTRON
    StrCpy $R6 ""
    !insertmacro GAH_MOVE_ELECTRON_ITEM "data"
    !insertmacro GAH_MOVE_ELECTRON_ITEM "GenericAgent"
    ${If} ${FileExists} "$R8\data\*.*"
    ${OrIf} ${FileExists} "$R8\GenericAgent\*.*"
      DetailPrint "Electron data was not moved; keeping the Electron build installed"
      !insertmacro GAH_ROLLBACK_ELECTRON_ITEM "data"
      !insertmacro GAH_ROLLBACK_ELECTRON_ITEM "GenericAgent"
    ${Else}
      FileOpen $R4 "$R7\.electron-installer-move" w
      FileWrite $R4 "$R8"
      FileClose $R4
      StrCpy $R5 "/currentuser"
      StrCmp $MultiUser.InstallMode "AllUsers" 0 +2
        StrCpy $R5 "/allusers"
      DetailPrint "Removing the Electron build"
      ExecWait '"$R8\Uninstall ${GAH_ELECTRON_EXE}" $R5 /S /KEEP_APP_DATA _?=$R8'
      Delete "$R8\Uninstall ${GAH_ELECTRON_EXE}"
      SetOutPath $INSTDIR
    ${EndIf}
  ${EndIf}
!macroend
