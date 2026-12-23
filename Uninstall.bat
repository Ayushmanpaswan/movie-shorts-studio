@echo off
echo Uninstalling Movie Shorts Studio...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$d = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Movie Shorts Studio.lnk'; " ^
  "$m = Join-Path ([Environment]::GetFolderPath('Programs')) 'Movie Shorts Studio.lnk'; " ^
  "Remove-Item -Force -ErrorAction SilentlyContinue $d, $m"
echo Desktop and Start Menu shortcuts removed.
choice /C YN /N /M "Also delete installed app files in %LOCALAPPDATA%\MovieShortsStudio? [Y/N]: "
if errorlevel 2 goto :done
rmdir /s /q "%LOCALAPPDATA%\MovieShortsStudio"
echo App files removed.
:done
pause
