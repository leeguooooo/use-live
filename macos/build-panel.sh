#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if test -f package.py; then
  python3 package.py
else
  shasum -a256 -c use-live.sha256
  mkdir -p dist
  cp use-live dist/use-live
fi
stage=$(mktemp -d "${TMPDIR:-/tmp}/use-live-panel.XXXXXX")
trap 'rm -rf "$stage"' EXIT
app="$stage/Use Live.app"
dest="${PANEL_OUTPUT_DIR:-dist}/Use Live.app"
if test -e "$dest" || test -L "$dest"; then
  echo "Destination exists. Set PANEL_OUTPUT_DIR to a fresh directory." >&2
  exit 1
fi
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
if test -n "${PANEL_EXECUTABLE:-}"; then
  cp "$PANEL_EXECUTABLE" "$app/Contents/MacOS/UseLivePanel"
else
  xcrun swiftc -parse-as-library -j 1 -target "$(uname -m)-apple-macos14.0" macos/FamilyPanel.swift -o "$app/Contents/MacOS/UseLivePanel"
fi
cp dist/use-live "$app/Contents/Resources/use-live"
python3 - "$app" <<'PY'
import plistlib,subprocess,sys
from pathlib import Path
version=subprocess.check_output(["dist/use-live","--version"],text=True).strip()
(Path(sys.argv[1])/"Contents/Info.plist").write_bytes(plistlib.dumps(dict(
    CFBundleIdentifier="com.leeguooooo.use-live.panel",CFBundleName="Use Live",
    CFBundlePackageType="APPL",CFBundleExecutable="UseLivePanel",CFBundleShortVersionString=version,
    CFBundleVersion=version,LSMinimumSystemVersion="14.0",NSHighResolutionCapable=True)))
PY
codesign --force --sign - "$app"
codesign --verify --strict "$app"
mkdir -p "$(dirname "$dest")"
mv "$app" "$dest"
codesign --verify --strict "$dest"
