; Additions to electron-builder's installer: the firewall and the engine.

; Windows must not open the app again while its files are being replaced. The new version
; sets this up again when it starts.
!macro customInit
  nsExec::Exec 'schtasks /Delete /TN "Secure Home watch" /F'
  Pop $0
!macroend

; Phones on the same private network may reach the phone service, and so may the owner's own
; devices in Tailscale, whose addresses are in 100.64.0.0/10. Nothing else may.
!macro customInstall
  nsExec::Exec 'netsh advfirewall firewall delete rule name="Secure Home phone app"'
  Pop $0
  nsExec::Exec 'netsh advfirewall firewall add rule name="Secure Home phone app" dir=in action=allow program="$INSTDIR\${APP_EXECUTABLE_FILENAME}" protocol=TCP localport=8790 profile=private remoteip=localsubnet'
  Pop $0
  nsExec::Exec 'netsh advfirewall firewall add rule name="Secure Home phone app" dir=in action=allow program="$INSTDIR\${APP_EXECUTABLE_FILENAME}" protocol=TCP localport=8790 profile=any localip=100.64.0.0/10 remoteip=100.64.0.0/10'
  Pop $0
!macroend

; An update removes the old version first. That must not touch the engine.
!macro customUnInstall
  ${ifNot} ${isUpdated}
    nsExec::Exec 'schtasks /Delete /TN "Secure Home watch" /F'
    Pop $0
    ; Without the app nothing would lock the screen after Windows signed in by itself.
    nsExec::Exec '"$WINDIR\Sysnative\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$INSTDIR\resources\setup\signin.ps1" -Turn remove -User none'
    Pop $0
    nsExec::Exec 'netsh advfirewall firewall delete rule name="Secure Home phone app"'
    Pop $0
    ; This installer is a 32-bit program, which finds Windows' own WSL only by this name.
    StrCpy $1 "$WINDIR\Sysnative\wsl.exe"
    ${if} ${FileExists} "$PROGRAMFILES64\WSL\wsl.exe"
      StrCpy $1 "$PROGRAMFILES64\WSL\wsl.exe"
    ${endIf}
    nsExec::Exec '"$1" --terminate SecureHome'
    Pop $0
    MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "Also delete the camera settings, connected phones and saved incidents?$\r$\n$\r$\nChoose No if you want to install Secure Home again. The recordings in your Secure-Home folder stay either way." /SD IDNO IDNO keep
      nsExec::Exec '"$1" --unregister SecureHome'
      Pop $0
      SetShellVarContext current
      RMDir /r "$APPDATA\Secure Home"
      SetShellVarContext all
    keep:
  ${endIf}
!macroend

; Runs after the old version was removed. Without its window (/S), as the .msi runs it, the
; installer would otherwise wait forever for an answer to a message that nobody can see.
!macro customUnInstallCheck
  ${if} ${Errors}
    DetailPrint "Could not start the old version's uninstaller"
  ${elseif} $R0 != 0
    MessageBox MB_OK|MB_ICONEXCLAMATION "$(uninstallFailed): $R0" /SD IDOK
    SetErrorLevel 2
    Quit
  ${endif}
!macroend
!macro customUnInstallCheckCurrentUser
  !insertmacro customUnInstallCheck
!macroend
