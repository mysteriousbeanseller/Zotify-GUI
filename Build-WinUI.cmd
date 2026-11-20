@echo off
setlocal
cd /d "%~dp0"
set "ZOTIFY_RUNTIME=%~1"
if not defined ZOTIFY_RUNTIME set "ZOTIFY_RUNTIME=%USERPROFILE%\Downloads\Zotify-GUI\dist\Zotify-GUI-Windows"
if not exist "%ZOTIFY_RUNTIME%\python\python.exe" (
  echo Your existing Zotify app was not found.
  echo Drag the Zotify-GUI-Windows folder onto this script, or run:
  echo Build-WinUI.cmd "C:\path\to\Zotify-GUI-Windows"
  pause
  exit /b 1
)
"%ZOTIFY_RUNTIME%\python\python.exe" "%~dp0build_winui.py" --runtime "%ZOTIFY_RUNTIME%"
if errorlevel 1 (
  echo Build stopped. Please share the error above.
) else (
  echo Open dist\Zotify-WinUI-Windows\Zotify.exe
)
pause

