@echo off
cd /d "%~dp0"
powershell -NoProfile -Command "Start-Process -FilePath 'py' -ArgumentList 'main.py' -WorkingDirectory '%~dp0' -Verb RunAs"
