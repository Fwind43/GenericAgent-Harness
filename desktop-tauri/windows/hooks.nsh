; Electron publishes a per-user handoff after it stops its backend. Only Tauri reads it.
; Apply the same recovery-directory guard to interactive, silent and /GAHHandoff installs.
!macro NSIS_HOOK_PREINSTALL
  ${If} ${FileExists} "$INSTDIR\ga-harness-desktop.exe"
  ${OrIf} ${FileExists} "$INSTDIR\Uninstall ga-harness-desktop.exe"
    Abort "This directory contains GA Harness (Electron). Choose a separate directory for Tauri."
  ${EndIf}
!macroend
