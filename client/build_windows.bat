@echo off
REM Builds dist\Jeeb Tool Relay.exe  (run on Windows with Python 3.12 from python.org)
REM Fill in chatrelay\defaults.json first.
cd /d "%~dp0"
py -3.12 -m pip install --upgrade pynput pyinstaller certifi pillow
py -3.12 -m PyInstaller --noconfirm --onefile --windowed --name "Jeeb Tool Relay" ^
  --add-data "chatrelay\defaults.json;chatrelay" ^
  --icon assets\icon.ico --add-data "assets\icon-256.png;assets" ^
  --hidden-import pynput.keyboard._win32 --hidden-import pynput.mouse._win32 ^
  --hidden-import chatrelay.overlay_win --hidden-import PIL.Image --hidden-import PIL.ImageOps ^
  run.py
echo Built: dist\Jeeb Tool Relay.exe
