@echo off
setlocal
set "IP=192.168.1.100"
set "PORT=8081"
if exist "%~dp0..\..\.env" (
    for /f "usebackq tokens=1,2 delims==" %%A in ("%~dp0..\..\.env") do (
        if "%%A"=="POCKETSERVER_IP" set "IP=%%B"
        if "%%A"=="POCKETSERVER_DASHBOARD_PORT" set "PORT=%%B"
    )
)
start "" "http://%IP%:%PORT%"
