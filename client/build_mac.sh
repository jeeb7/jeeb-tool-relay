#!/bin/sh
# Builds dist/Jeeb Tool Relay.app  (run on a Mac, from this folder)
# Fill in chatrelay/defaults.json first.
#
# Signing: macOS ties Input Monitoring permission to the app's signature. An unsigned (ad-hoc)
# build gets a new identity every time, so the permission silently stops working after each rebuild.
# If a code-signing certificate called "Jeeb Tool Relay Dev" exists in your keychain (see README),
# the app is signed with it and keeps its permission across rebuilds.
set -e
cd "$(dirname "$0")"
IDENTITY="${SIGN_IDENTITY:-Jeeb Tool Relay Dev}"  # or SIGN_IDENTITY="Your Cert" ./build_mac.sh

uv run --python 3.12 --with pyinstaller --with certifi --with pillow --with pyobjc-framework-Quartz --with pyobjc-framework-Cocoa \
  pyinstaller --noconfirm --windowed --name "Jeeb Tool Relay" \
  --osx-bundle-identifier com.jeebtoolrelay.app \
  --add-data "chatrelay/defaults.json:chatrelay" \
  --icon assets/icon.icns --add-data "assets/icon-256.png:assets" \
  --hidden-import Quartz --hidden-import AppKit \
  --hidden-import Foundation --hidden-import objc --hidden-import chatrelay.overlay_mac \
  --hidden-import PIL.Image --hidden-import PIL.ImageOps \
  run.py

APP="dist/Jeeb Tool Relay.app"
if [ -n "$IDENTITY" ] && security find-identity -p codesigning | grep -q "\"$IDENTITY\""; then
  codesign --force --deep --sign "$IDENTITY" --identifier com.jeebtoolrelay.app "$APP"
  codesign --verify --deep "$APP"
  echo "Signed with \"$IDENTITY\": Input Monitoring permission will survive rebuilds."
else
  echo "NOTE: ad-hoc signed (no SIGN_IDENTITY given)."
  echo "      Input Monitoring must be granted again after every rebuild."
fi
echo "Built: $APP"
