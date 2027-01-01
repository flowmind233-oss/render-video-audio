@echo off
chcp 65001 >nul
echo Menginstall faster-whisper untuk auto lirik (sekali saja)...
py -m pip install -r "%~dp0requirements.txt"
if errorlevel 1 python -m pip install -r "%~dp0requirements.txt"
echo.
echo Mengecek FFmpeg...
ffmpeg -version >nul 2>&1
if errorlevel 1 (
  echo FFmpeg TIDAK ditemukan. Install dulu: winget install Gyan.FFmpeg
  echo lalu tutup dan buka lagi aplikasi ini.
) else (
  echo FFmpeg OK.
)
echo Selesai. Jalankan run.bat untuk membuka aplikasi.
pause
