@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist "%~dp0maimai-cn-dhcToolkit.exe" (
  echo Main EXE is missing. Extract the entire ZIP first.
  pause
  exit /b 1
)
start "" /D "%~dp0" "%~dp0maimai-cn-dhcToolkit.exe"
if errorlevel 1 (
  echo Could not start the application. Run the root EXE directly.
  pause
  exit /b 1
)
exit /b 0
