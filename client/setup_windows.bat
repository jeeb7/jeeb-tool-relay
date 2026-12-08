@echo off
REM One-click: builds "Jeeb Tool Relay.exe" on this PC and opens it.
REM Needs nothing installed first: it fetches uv (which brings its own Python 3.12).
cd /d "%~dp0"

where uv >nul 2>nul
if errorlevel 1 (
  echo Installing uv ^(one time^)...
  powershell -ExecutionPolicy ByPass -NoProfile -Command "irm https://astral.sh/uv/install.ps1 | iex"
)
set "PATH=%USERPROFILE%\.local\bin;%PATH%"

echo Building the app ^(takes a minute the first time^)...
uv run --python 3.12 --with pynput --with pyinstaller --with certifi --with pillow pyinstaller --noconfirm --onedir --windowed ^
  --name "Jeeb Tool Relay" ^
  --add-data "chatrelay\defaults.json;chatrelay" ^
  --icon assets\icon.ico --add-data "assets\icon-256.png;assets" ^
  --hidden-import pynput.keyboard._win32 --hidden-import pynput.mouse._win32 ^
  --hidden-import chatrelay.overlay_win --hidden-import PIL.Image --hidden-import PIL.ImageOps ^
  run.py
if errorlevel 1 (
  echo.
  echo Build failed - copy the text above and send it over.
  pause
  exit /b 1
)

echo.
echo Built: dist\Jeeb Tool Relay\Jeeb Tool Relay.exe
start "" "dist\Jeeb Tool Relay\Jeeb Tool Relay.exe"
pause
