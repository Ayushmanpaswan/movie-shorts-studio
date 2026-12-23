@echo off
cd /d "%~dp0"
if not exist "%~dp0.venv\Scripts\pythonw.exe" (
    call "%~dp0Install.bat"
    exit /b
)
wscript.exe "%~dp0LaunchApp.vbs"
