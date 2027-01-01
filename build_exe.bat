@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Build RenderVideoAudio.exe ===
echo Menginstall PyInstaller + faster-whisper...
py -m pip install --upgrade pyinstaller faster-whisper
if errorlevel 1 (
  echo Gagal install. Pastikan Python terinstall dan centang "Add python.exe to PATH".
  pause
  exit /b 1
)
echo Membangun .exe (bisa beberapa menit)...
py -m PyInstaller --noconfirm --clean RenderVideoAudio.spec
if errorlevel 1 (
  echo Build gagal.
  pause
  exit /b 1
)
echo Mengunduh FFmpeg untuk dibundel di samping .exe...
powershell -NoProfile -Command "Invoke-WebRequest -Uri 'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip' -OutFile 'ffmpeg.zip'; Expand-Archive -Force 'ffmpeg.zip' 'ffmpeg-tmp'; $bin = Get-ChildItem -Recurse 'ffmpeg-tmp' -Filter ffmpeg.exe | Select-Object -First 1; Copy-Item (Join-Path $bin.Directory 'ffmpeg.exe') 'dist\RenderVideoAudio\'; Copy-Item (Join-Path $bin.Directory 'ffprobe.exe') 'dist\RenderVideoAudio\'; Remove-Item -Recurse -Force 'ffmpeg-tmp','ffmpeg.zip'"
echo.
echo SELESAI. Aplikasi ada di folder: dist\RenderVideoAudio\
echo Jalankan: dist\RenderVideoAudio\RenderVideoAudio.exe
echo Folder itu boleh dipindah/dizip utuh ke PC Windows lain (tanpa install Python).
pause
