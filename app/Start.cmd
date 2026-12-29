@echo off
cd /d "%~dp0"
set "OWN=%LOCALAPPDATA%\QL Clip Studio\python\pythonw.exe"
if exist "%OWN%" (start "" "%OWN%" studio.py & exit /b)
where pyw >nul 2>nul && (start "" pyw studio.py) || (py studio.py || pause)
