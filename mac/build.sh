#!/bin/zsh
# Builds ./build/Orbit.app from main.swift (no Xcode project). server.py, the pages and vendor/ go inside the app.
#   ./mac/build.sh            build only
#   ./mac/build.sh --install  build, then copy to ~/Applications
set -e
cd "$(dirname "$0")"
ROOT="$(cd .. && pwd)"
APP="$ROOT/build/Orbit.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
swiftc -O main.swift -o "$APP/Contents/MacOS/Orbit" -framework AppKit -framework WebKit
cp "$ROOT/server.py" "$ROOT/index.html" "$ROOT/space.html" "$APP/Contents/Resources/"
cp -R "$ROOT/vendor" "$APP/Contents/Resources/"
# icon: icon.swift → iconset → .icns
[ -f icon.png ] || swift icon.swift icon.png
SET=$(mktemp -d)/Orbit.iconset; mkdir -p "$SET"
for s in 16 32 128 256 512; do
  sips -z $s $s icon.png --out "$SET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) icon.png --out "$SET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$SET" -o "$APP/Contents/Resources/Orbit.icns"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Orbit</string>
  <key>CFBundleDisplayName</key><string>Orbit</string>
  <key>CFBundleIconFile</key><string>Orbit</string>
  <key>CFBundleIdentifier</key><string>app.orbit.public</string>
  <key>CFBundleExecutable</key><string>Orbit</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>LSUIElement</key><true/>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict></plist>
PLIST
codesign --force --sign - "$APP" >/dev/null 2>&1 || true
echo "Built $APP"
if [ "$1" = "--install" ]; then
  mkdir -p ~/Applications
  rm -rf ~/Applications/Orbit.app
  cp -R "$APP" ~/Applications/
  echo "Installed ~/Applications/Orbit.app"
fi
