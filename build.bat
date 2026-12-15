@echo off
rem Rebuild dist\MoaMail\MoaMail.exe (keeps saved settings). See build.py.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe python -m venv .venv
.venv\Scripts\python.exe build.py
pause
