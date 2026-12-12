#!/bin/zsh
# Builds macapp/build/Podx.app (Apple Silicon only). --install also copies it to /Applications.
#
# The app carries its own Python, so it runs on any Mac with macOS 14 or later, with
# nothing else installed. Signed with a "Developer ID Application" certificate when the
# keychain has one (hardened runtime + secure timestamp, as notarization requires; see
# release.sh), otherwise ad-hoc, which is only good for this Mac.
set -euo pipefail
cd "$(dirname "$0")"
ROOT=..
./fetch-deps.sh >/dev/null
VENDOR=vendor
APP=build/Podx.app
C=$APP/Contents
rm -rf "$APP"
mkdir -p "$C/MacOS" "$C/Resources" "$C/Frameworks"

# --- Python -------------------------------------------------------------------
# Only what podx needs: no headers, Tcl/Tk, test suite, IDLE, pip or static library.
PY=$C/Resources/python
STDLIB=lib/python3.13
rsync -a "$VENDOR/python/" "$PY/" \
  --exclude /.version --exclude /include --exclude /share --exclude /lib/pkgconfig \
  --exclude '/lib/tcl*' --exclude '/lib/tk*' --exclude '/lib/itcl*' --exclude '/lib/thread*' \
  --exclude '/lib/libtcl*' --exclude '/lib/libtk*' \
  --exclude "/$STDLIB/test" --exclude "/$STDLIB/idlelib" --exclude "/$STDLIB/tkinter" \
  --exclude "/$STDLIB/turtledemo" --exclude "/$STDLIB/turtle.py" --exclude "/$STDLIB/ensurepip" \
  --exclude "/$STDLIB/pydoc_data" --exclude "/$STDLIB/venv" --exclude "/$STDLIB/site-packages/*" \
  --exclude "/$STDLIB/config-3.13-darwin" --exclude "/$STDLIB/lib-dynload/_tkinter*" \
  --exclude '/bin/idle*' --exclude '/bin/pip*' --exclude '/bin/pydoc*' --exclude '/bin/*-config' \
  --exclude '__pycache__'

# podx itself, installed like a package so `python -m podx` finds it.
rsync -a --exclude '__pycache__' "$ROOT/src/podx" "$PY/$STDLIB/site-packages/"

# Precompile everything: the app never writes .pyc files (that would break its signature),
# so without these every launch would compile from source. unchecked-hash survives the
# timestamps changing when the app is copied or unzipped.
"$PY/bin/python3" -I -m compileall -q -j 0 --invalidation-mode unchecked-hash "$PY/lib" >/dev/null

# --- The app ------------------------------------------------------------------
SPARKLE=$VENDOR/sparkle
swiftc -O -parse-as-library -target arm64-apple-macos14.0 App.swift \
  -F "$SPARKLE" -framework Sparkle -Xlinker -rpath -Xlinker @executable_path/../Frameworks \
  -o "$C/MacOS/Podx"
ditto "$SPARKLE/Sparkle.framework" "$C/Frameworks/Sparkle.framework"
cp Info.plist "$C/"
if [[ ! -f AppIcon.icns ]]; then
  swiftc -O makeicon.swift -o build/makeicon && build/makeicon build/AppIcon.iconset
  iconutil -c icns build/AppIcon.iconset -o AppIcon.icns
fi
cp AppIcon.icns "$C/Resources/"

# --- Signing ------------------------------------------------------------------
IDENTITY=$(security find-identity -v -p codesigning | sed -n 's/.*"\(Developer ID Application: .*\)"/\1/p' | head -1)
if [[ -n $IDENTITY ]]; then
  OPTS=(--options runtime --timestamp)
else
  echo "warning: no Developer ID Application certificate; signing ad-hoc (this Mac only)"
  IDENTITY=-
  OPTS=()
fi
sign() { codesign --force "${OPTS[@]}" -s "$IDENTITY" "$@"; }

# Inside out: every Mach-O in the Python tree, then the interpreter, then Sparkle's
# helpers and framework, then the app (which seals everything else as resources).
find "$PY" -type f \( -name '*.so' -o -name '*.dylib' \) -print0 | xargs -0 -n 40 -P 4 \
  codesign --force "${OPTS[@]}" -s "$IDENTITY"
sign "$PY/bin/python3.13"
SP=$C/Frameworks/Sparkle.framework/Versions/B
for x in "$SP"/XPCServices/*.xpc "$SP/Autoupdate" "$SP/Updater.app" "$C/Frameworks/Sparkle.framework"; do
  sign "$x"
done
sign "$APP"
codesign --verify --deep --strict "$APP"

if [[ ${1:-} == --install ]]; then
  osascript -e 'tell application id "com.jeffchuwa.podx" to quit' >/dev/null 2>&1 || true
  pkill -x Podx 2>/dev/null || true
  sleep 1
  rm -rf /Applications/Podx.app
  ditto "$APP" /Applications/Podx.app
  echo "Installed /Applications/Podx.app"
fi
echo "Built macapp/$APP ($(du -sh "$APP" | cut -f1))"
