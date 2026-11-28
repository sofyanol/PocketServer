@echo off
setlocal
cd /d "%~dp0"
set "IP=192.168.1.100"
set "PORT=8082"
if exist "%~dp0..\..\.env" (
    for /f "usebackq tokens=1,2 delims==" %%A in ("%~dp0..\..\.env") do (
        if "%%A"=="POCKETSERVER_IP" set "IP=%%B"
        if "%%A"=="POCKETSERVER_MEDIA_PORT" set "PORT=%%B"
    )
)

set "ADB=%~dp0adb\adb.exe"
if not exist "%ADB%" set "ADB=adb"

"%ADB%" get-state 1>nul 2>nul
if %errorlevel%==0 (
    echo [USB Connected] Routing fast transfer over USB cable...
    "%ADB%" forward tcp:18082 tcp:%PORT% >nul 2>&1
    start "" "http://127.0.0.1:18082"
) else (
    echo [Wi-Fi Mode] Opening Media Manager over Wi-Fi...
    start "" "http://%IP%:%PORT%"
)
