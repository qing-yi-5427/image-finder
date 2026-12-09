; A GUI prerequisite must complete before Tauri's reinstall page can remove an
; older installation. Silent installs and /UPDATE also pass through PREINSTALL.
!define MUI_CUSTOMFUNCTION_GUIINIT ImageFinderWebViewGuiInit
!define IF_EDGE_KEY "Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"

Var IfEdgeVersion
Var IfEdgeResult
Var IfEdgeReady
Var IfEdgeMessage
Var IfEdgeInteractive

Function ImageFinderProbeWebView
  ${If} ${RunningX64}
    ReadRegStr $IfEdgeVersion HKLM "SOFTWARE\WOW6432Node\${IF_EDGE_KEY}" "pv"
  ${Else}
    ReadRegStr $IfEdgeVersion HKLM "SOFTWARE\${IF_EDGE_KEY}" "pv"
  ${EndIf}
  ${VersionCompare} "$IfEdgeVersion" "0.0.0.0" $IfEdgeReady
  ${If} $IfEdgeReady != 1
    ReadRegStr $IfEdgeVersion HKCU "SOFTWARE\${IF_EDGE_KEY}" "pv"
    ${VersionCompare} "$IfEdgeVersion" "0.0.0.0" $IfEdgeReady
  ${EndIf}
FunctionEnd

Function ImageFinderCheckInteractive
  StrCpy $IfEdgeInteractive 0
  IfSilent done
  ClearErrors
  ${GetOptions} $CMDLINE "/P" $IfEdgeResult
  IfErrors 0 done
  ClearErrors
  ${GetOptions} $CMDLINE "/UPDATE" $IfEdgeResult
  IfErrors 0 done
  StrCpy $IfEdgeInteractive 1
  done:
FunctionEnd

Function ImageFinderWebViewGuiInit
  Call ImageFinderProbeWebView
  ${If} $IfEdgeReady == 1
    Return
  ${EndIf}
  Call ImageFinderCheckInteractive
  ${If} $IfEdgeInteractive == 1
    MessageBox MB_OKCANCEL|MB_ICONINFORMATION "Image Finder needs Microsoft Edge WebView2. Select OK to download and install Microsoft's runtime, or Cancel to exit." /SD IDCANCEL IDOK prepare
    SetErrorLevel 1
    Quit
  ${EndIf}
  prepare:
  Call ImageFinderEnsureWebView
FunctionEnd

Function ImageFinderEnsureWebView
  Call ImageFinderProbeWebView
  ${If} $IfEdgeReady == 1
    Return
  ${EndIf}
  InitPluginsDir
  DetailPrint "Downloading the Microsoft Edge WebView2 bootstrapper..."
  NSISdl::download /TIMEOUT=30000 "https://go.microsoft.com/fwlink/p/?LinkId=2124703" "$PLUGINSDIR\MicrosoftEdgeWebview2Setup.exe"
  Pop $IfEdgeResult
  ${If} $IfEdgeResult != "success"
    StrCpy $IfEdgeMessage "WebView2 download failed ($IfEdgeResult)."
    Goto failed
  ${EndIf}

  ; Pass the private file path without interpolating it into PowerShell code.
  ; The read lock prevents replacement between verification and CreateProcess.
  System::Call 'kernel32::SetEnvironmentVariableW(w "IMAGE_FINDER_INSTALLER_WEBVIEW2_FILE", w "$PLUGINSDIR\MicrosoftEdgeWebview2Setup.exe") i .s'
  Pop $IfEdgeResult
  ${If} $IfEdgeResult == 0
    StrCpy $IfEdgeMessage "Could not prepare WebView2 verification."
    Goto failed
  ${EndIf}
  ClearErrors
  ExecWait `"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -Command "\
    $$ErrorActionPreference='Stop'; $$env:PSModulePath=$$PSHOME+'\Modules'; try { \
    $$p=$$env:IMAGE_FINDER_INSTALLER_WEBVIEW2_FILE; $$f=[IO.File]::OpenRead($$p); \
    $$s=Get-AuthenticodeSignature -LiteralPath $$p; $$v=(Get-Item -LiteralPath $$p).VersionInfo; \
    if ($$s.Status -ne 'Valid' -or $$s.SignerCertificate.GetNameInfo('SimpleName',$$false) -ne 'Microsoft Corporation' \
    -or $$v.OriginalFilename -ne 'MicrosoftEdgeUpdateSetup.exe' -or $$v.ProductName -ne 'Microsoft Edge Update') { exit 3 }; \
    $$c=Start-Process -FilePath $$p -ArgumentList '/silent','/install' -WindowStyle Hidden -PassThru; \
    $$f.Dispose(); $$c.WaitForExit(); exit $$c.ExitCode } catch { exit 4 }"` $IfEdgeResult
  ${If} ${Errors}
  ${OrIf} $IfEdgeResult != 0
    StrCpy $IfEdgeMessage "Could not verify or install Microsoft's WebView2 runtime ($IfEdgeResult)."
    Goto failed
  ${EndIf}
  Call ImageFinderProbeWebView
  ${If} $IfEdgeReady == 1
    Return
  ${EndIf}
  StrCpy $IfEdgeMessage "The WebView2 installer finished without registering a runtime."

  failed:
  StrCpy $IfEdgeMessage "$IfEdgeMessage Install Microsoft's Evergreen Standalone Installer (x64) and run setup again."
  DetailPrint "$IfEdgeMessage"
  Call ImageFinderCheckInteractive
  ${If} $IfEdgeInteractive == 1
    MessageBox MB_ICONSTOP|MB_OK "$IfEdgeMessage" /SD IDOK
  ${Else}
    System::Call 'kernel32::AttachConsole(i -1)'
    System::Call 'kernel32::GetStdHandle(i -12) p .s'
    Pop $IfEdgeResult
    FileWrite $IfEdgeResult "$IfEdgeMessage$\r$\n"
  ${EndIf}
  SetErrorLevel 2
  Quit
FunctionEnd

!macro NSIS_HOOK_PREINSTALL
  Call ImageFinderEnsureWebView
!macroend
