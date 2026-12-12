@echo off
setlocal
cd /d "%~dp0.."
set "SONALORE_PACKAGED=1"
if not defined SONALORE_DATA_DIR set "SONALORE_DATA_DIR=%LOCALAPPDATA%\SonaLore"
if not defined SONALORE_MODEL_PATH set "SONALORE_MODEL_PATH=%SONALORE_DATA_DIR%\models\Qwen3-ASR-1.7B"
if /i "%~1"=="data" goto data
if /i "%~1"=="prepare" goto prepare
if /i "%~1"=="status" goto status
if /i "%~1"=="stop" goto stop
if "%~1"=="" goto start
if /i "%~1"=="start" goto start
echo Usage: sonalore [start^|stop^|status^|data^|prepare]
exit /b 2
:data
echo "%SONALORE_DATA_DIR%"
exit /b 0
:prepare
if not exist ".venv\Scripts\python.exe" (
  echo Run Start SonaLore or sonalore start once to install dependencies.
  exit /b 1
)
".venv\Scripts\python.exe" -m sonalore_app.model_setup prepare
exit /b %ERRORLEVEL%
:status
".venv\Scripts\python.exe" -m sonalore_app.service_control status
exit /b %ERRORLEVEL%
:stop
call stop_sonalore.bat
exit /b %ERRORLEVEL%
:start
call start_sonalore.bat
exit /b %ERRORLEVEL%
