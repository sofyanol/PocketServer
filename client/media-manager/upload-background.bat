@echo off
cd /d "%~dp0"
title Background Uploader - PocketServer

if "%~1"=="" (
    echo Select files from the dialog window...
    start /min "" python "%~dp0bg_upload.py" --cat movies
    exit /b
)

echo Starting resilient background upload (sleep-prevented with auto-resume)...
start /min "" python "%~dp0bg_upload.py" --cat movies %*
