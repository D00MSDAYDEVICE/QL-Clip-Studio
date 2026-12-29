@echo off
cd /d "%~dp0"
rem Opens the app with a window that shows every message. For when nothing happens.
set "OWN=%LOCALAPPDATA%\QL Clip Studio\python\python.exe"
if exist "%OWN%" ("%OWN%" studio.py) else (py studio.py)
pause
