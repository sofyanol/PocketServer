@echo off
cd /d "%~dp0"
if exist "%~dp0bin\scrcpy.exe" (
    start "" "%~dp0bin\scrcpy.exe" -d -S --power-off-on-close
) else (
    scrcpy -d -S --power-off-on-close
)
