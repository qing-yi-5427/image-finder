!macro customInstall
  ; The notice stays readable at Chromium's original path. Leave programs and
  ; runtime resources uncompressed so launching and browsing need no extra CPU.
  Push $0
  System::Call 'kernel32::GetFileAttributesW(w "$INSTDIR\LICENSES.chromium.html") i .r0'
  ; A missing entry (-1), directory (0x10), or reparse point (0x400) is skipped.
  IntOp $0 $0 & 0x410
  ${If} $0 == 0
    nsExec::Exec /TIMEOUT=15000 '"$SYSDIR\compact.exe" /C /EXE:LZX /Q "$INSTDIR\LICENSES.chromium.html"'
    ; Compression is optional on filesystems and Windows versions that support it.
    Pop $0
  ${EndIf}
  Pop $0
!macroend
