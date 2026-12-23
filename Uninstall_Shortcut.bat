@echo off
echo Removing Movie Shorts Studio Desktop and Start Menu shortcuts...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$d = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Movie Shorts Studio.lnk'; " ^
  "$m = Join-Path ([Environment]::GetFolderPath('Programs')) 'Movie Shorts Studio.lnk'; " ^
  "Remove-Item -Force -ErrorAction SilentlyContinue $d, $m"
echo Shortcuts removed. You can delete this folder anytime to uninstall completely.
pause
