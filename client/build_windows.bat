@echo off
REM Builds dist\Roblox Chat Relay.exe  (run on Windows with Python 3.12 from python.org)
REM Fill in chatrelay\defaults.json first.
cd /d "%~dp0"
py -3.12 -m pip install --upgrade pynput pyinstaller certifi
py -3.12 -m PyInstaller --noconfirm --onefile --windowed --name "Roblox Chat Relay" ^
  --add-data "chatrelay\defaults.json;chatrelay" ^
  --hidden-import pynput.keyboard._win32 --hidden-import pynput.mouse._win32 ^
  run.py
echo Built: dist\Roblox Chat Relay.exe
