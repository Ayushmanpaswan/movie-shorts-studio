@echo off
setlocal EnableDelayedExpansion
title Movie Shorts Studio - Installer
set "SRC_DIR=%~dp0"
if "%SRC_DIR:~-1%"=="\" set "SRC_DIR=%SRC_DIR:~0,-1%"
set "INSTALL_DIR=%LOCALAPPDATA%\MovieShortsStudio"

echo ============================================================
echo   Movie Shorts Studio - Windows App Installer
echo   100%% Free ^& Local Video Shorts Cutter + AI Subtitles
echo ============================================================
echo.
echo Installing to: %INSTALL_DIR%
echo.

REM --- 1. Locate or Install Python 3.10+ ---
set "PYTHON_EXE="
where python >nul 2>nul && for /f "delims=" %%P in ('where python') do (
    "%%P" -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>nul && if not defined PYTHON_EXE set "PYTHON_EXE=%%P"
)
if not defined PYTHON_EXE (
    where py >nul 2>nul && (
        py -3 -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>nul && for /f "delims=" %%P in ('py -3 -c "import sys; print(sys.executable)"') do set "PYTHON_EXE=%%P"
    )
)
if not defined PYTHON_EXE (
    for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do (
        if exist "%%D\python.exe" set "PYTHON_EXE=%%D\python.exe"
    )
)

if not defined PYTHON_EXE (
    echo [1/5] Python 3.10+ not found. Installing via winget...
    where winget >nul 2>nul
    if errorlevel 1 (
        echo ERROR: Python 3.10+ is required and winget is unavailable.
        echo Install Python from https://www.python.org/downloads/ and re-run Install.bat.
        pause
        exit /b 1
    )
    winget install -e --id Python.Python.3.12 --scope user --accept-source-agreements --accept-package-agreements
    for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do (
        if exist "%%D\python.exe" set "PYTHON_EXE=%%D\python.exe"
    )
    if not defined PYTHON_EXE (
        echo Python installed. Please double-click Install.bat once more so PATH refreshes.
        pause
        exit /b 1
    )
)
echo [1/5] Python ready: %PYTHON_EXE%

REM --- 2. Locate or Install FFmpeg ---
set "FFMPEG_FOUND="
if exist "%SRC_DIR%\bin\ffmpeg.exe" set "FFMPEG_FOUND=1"
if exist "%INSTALL_DIR%\bin\ffmpeg.exe" set "FFMPEG_FOUND=1"
where ffmpeg >nul 2>nul && set "FFMPEG_FOUND=1"
if not defined FFMPEG_FOUND (
    for /r "%LOCALAPPDATA%\Microsoft\WinGet\Packages" %%F in (ffmpeg.exe) do (
        if exist "%%F" set "FFMPEG_FOUND=1"
    )
)
if not defined FFMPEG_FOUND (
    echo [2/5] Installing FFmpeg Essentials via winget...
    where winget >nul 2>nul
    if errorlevel 1 (
        echo WARNING: Could not auto-install FFmpeg. Place ffmpeg.exe ^& ffprobe.exe in "%INSTALL_DIR%\bin\".
    ) else (
        winget install -e --id Gyan.FFmpeg.Essentials --accept-source-agreements --accept-package-agreements
    )
) else (
    echo [2/5] FFmpeg ready.
)

REM --- 3. Copy App Files to Permanent App Directory ---
echo [3/5] Copying Movie Shorts Studio files to "%INSTALL_DIR%"...
if not exist "%INSTALL_DIR%" mkdir "%INSTALL_DIR%"
if /I not "%SRC_DIR%"=="%INSTALL_DIR%" (
    robocopy "%SRC_DIR%" "%INSTALL_DIR%" /E /XD .venv workspace_data dist __pycache__ /XF *.pyc >nul
    if errorlevel 8 (
        echo ERROR: Failed to copy app files.
        pause
        exit /b 1
    )
)

REM --- 4. Setup Python Virtual Environment & Dependencies ---
if not exist "%INSTALL_DIR%\.venv\Scripts\python.exe" (
    echo [4/5] Creating app environment...
    "%PYTHON_EXE%" -m venv "%INSTALL_DIR%\.venv"
    if errorlevel 1 (
        echo ERROR: Could not create virtual environment.
        pause
        exit /b 1
    )
) else (
    echo [4/5] Updating app packages...
)

"%INSTALL_DIR%\.venv\Scripts\python.exe" -m pip install --upgrade pip
"%INSTALL_DIR%\.venv\Scripts\python.exe" -m pip install -r "%INSTALL_DIR%\requirements.txt"
if errorlevel 1 (
    echo ERROR: Failed to install dependencies. Check internet connection and re-run Install.bat.
    pause
    exit /b 1
)

REM --- 5. Create Desktop & Start Menu App Shortcuts ---
echo [5/5] Creating Desktop app icon ("Movie Shorts Studio")...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ws = New-Object -ComObject WScript.Shell; " ^
  "$desktop = [Environment]::GetFolderPath('Desktop'); " ^
  "$startMenu = Join-Path ([Environment]::GetFolderPath('Programs')) 'Movie Shorts Studio.lnk'; " ^
  "$deskLink = Join-Path $desktop 'Movie Shorts Studio.lnk'; " ^
  "foreach ($p in @($deskLink, $startMenu)) { " ^
  "  $s = $ws.CreateShortcut($p); " ^
  "  $s.TargetPath = 'wscript.exe'; " ^
  "  $s.Arguments = '\"%INSTALL_DIR%\LaunchApp.vbs\"'; " ^
  "  $s.WorkingDirectory = '%INSTALL_DIR%'; " ^
  "  $s.Description = 'Movie Shorts Studio - Cut Movies into Shorts'; " ^
  "  if (Test-Path '%INSTALL_DIR%\static\app.ico') { $s.IconLocation = '%INSTALL_DIR%\static\app.ico' }; " ^
  "  $s.Save(); " ^
  "}"

echo.
echo ============================================================
echo   Installed Successfully!
echo   App added to your Desktop: "Movie Shorts Studio"
echo   You can safely delete the downloaded/unzipped setup folder.
echo ============================================================
echo.
choice /C YN /N /M "Open Movie Shorts Studio app now? [Y/N]: "
if errorlevel 2 goto :done
wscript.exe "%INSTALL_DIR%\LaunchApp.vbs"

:done
endlocal
