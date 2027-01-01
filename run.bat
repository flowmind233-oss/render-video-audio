@echo off
chcp 65001 >nul
cd /d "%~dp0"
py render_app.py
if errorlevel 1 python render_app.py
pause
