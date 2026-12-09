@echo off
setlocal
"%~dp0backend\node.exe" "%~dp0backend\import-electron.mjs" --use-default-electron-profile
if errorlevel 1 (
  pause
  exit /b 1
)
start "" "%~dp0image-finder-tauri-probe.exe"
