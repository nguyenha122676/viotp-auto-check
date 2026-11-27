@echo off
cd /d "%~dp0"
py -m pip install -r requirements.txt
if not exist ".env" copy ".env.example" ".env" >nul
echo.
echo Cai dat hoan tat! Hay mo file .env de dien VIOTP_API_TOKEN (hoac nhap truc tiep tren giao dien), sau do chay run.bat.
pause
