#!/bin/sh
# Builds dist/Roblox Chat Relay.app  (run on a Mac, from this folder)
# Fill in chatrelay/defaults.json first.
#
# Signing: macOS ties Input Monitoring permission to the app's signature. An unsigned (ad-hoc)
# build gets a new identity every time, so the permission silently stops working after each rebuild.
# If a code-signing certificate called "Roblox Chat Relay Dev" exists in your keychain (see README),
# the app is signed with it and keeps its permission across rebuilds.
set -e
cd "$(dirname "$0")"
IDENTITY="${SIGN_IDENTITY:-}"  # optional: SIGN_IDENTITY="Your Cert" ./build_mac.sh

uv run --python 3.12 --with pyinstaller --with certifi --with pillow --with pyobjc-framework-Quartz --with pyobjc-framework-Cocoa \
  pyinstaller --noconfirm --windowed --name "Roblox Chat Relay" \
  --osx-bundle-identifier com.robloxchatrelay.app \
  --add-data "chatrelay/defaults.json:chatrelay" \
  --hidden-import Quartz --hidden-import AppKit \
  --hidden-import Foundation --hidden-import objc --hidden-import chatrelay.overlay_mac \
  --hidden-import PIL.Image --hidden-import PIL.ImageOps \
  run.py

APP="dist/Roblox Chat Relay.app"
if [ -n "$IDENTITY" ] && security find-identity -p codesigning | grep -q "\"$IDENTITY\""; then
  codesign --force --deep --sign "$IDENTITY" --identifier com.robloxchatrelay.app "$APP"
  codesign --verify --deep "$APP"
  echo "Signed with \"$IDENTITY\": Input Monitoring permission will survive rebuilds."
else
  echo "NOTE: ad-hoc signed (no SIGN_IDENTITY given)."
  echo "      Input Monitoring must be granted again after every rebuild."
fi
echo "Built: $APP"
