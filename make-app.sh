#!/bin/sh
# Builds ~/Applications/FreshFreaks.app, a tiny launcher that runs freshfreaks.py
# from this folder. Run it again after moving this folder.
set -e
cd "$(dirname "$0")"
APP="$HOME/Applications/FreshFreaks.app"
rm -rf "$APP"
mkdir -p "$HOME/Applications"
osacompile -o "$APP" \
  -e "do shell script \"'$(command -v python3)' '$PWD/freshfreaks.py' > /dev/null 2>&1 &\""
# Use our icon instead of the default script icon.
cp icon.icns "$APP/Contents/Resources/applet.icns"
rm -f "$APP/Contents/Resources/Assets.car"
/usr/libexec/PlistBuddy -c "Delete :CFBundleIconName" "$APP/Contents/Info.plist" 2>/dev/null || true
codesign --force -s - "$APP" 2>/dev/null
touch "$APP"
echo "Created $APP"
