@echo off
rem Double-click to start vrec and open its web page (http://127.0.0.1:8765).
rem Close this window to stop it.
cd /d "%~dp0"
title vrec
python -m uv run vrec serve --open
if errorlevel 1 pause
