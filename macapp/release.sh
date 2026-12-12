#!/bin/zsh
# Publishes a new version of Podx to GitHub Releases (repo jeffchuwa/podx), where every
# installed copy finds it through Sparkle.
#
#   macapp/release.sh 2.1 "修复了 xxx；新增 yyy"
#
# Builds and signs the app, then uploads:
#   Podx-<v>.zip   the update Sparkle downloads (EdDSA-signed with the key in the login keychain)
#   Podx-<v>.dmg   the installer for a new Mac
#   Podx.dmg       the same, under a fixed name: .../releases/latest/download/Podx.dmg
#   appcast.xml    the feed the app checks: .../releases/latest/download/appcast.xml
# and installs the new build in /Applications on this Mac.
set -e
VERSION=$1; NOTES=${2:-"Podx $1"}
[[ $VERSION =~ '^[0-9]+\.[0-9]+(\.[0-9]+)?$' ]] || { echo "usage: macapp/release.sh 2.1 \"更新说明\""; exit 1; }
REPO=jeffchuwa/podx
cd "$(dirname "$0")"
# Needs, once: xcrun notarytool store-credentials podx-notary --apple-id … --team-id VJRWY26AGT
# (any profile for that team works; set NOTARY_PROFILE to use another).

NOTARY_PROFILE=${NOTARY_PROFILE:-podx-notary}
SPARKLE=vendor/sparkle

# The build number Sparkle compares: 1.2 -> 10200, 1.2.3 -> 10203.
parts=(${(s:.:)VERSION}); BUILD=$(( parts[1] * 10000 + parts[2] * 100 + ${parts[3]:-0} ))
if gh release view "v$VERSION" --repo $REPO >/dev/null 2>&1; then echo "v$VERSION is already released"; exit 1; fi
plutil -replace CFBundleShortVersionString -string "$VERSION" Info.plist
plutil -replace CFBundleVersion -string "$BUILD" Info.plist
# The CLI reports the same version as the app.
sed -i '' "s/^__version__ = .*/__version__ = \"$VERSION\"/" ../src/podx/__init__.py
sed -i '' "s/^version = .*/version = \"$VERSION\"/" ../pyproject.toml

./build.sh
APP=build/Podx.app
codesign --verify --deep --strict "$APP"

DIST="build/dist/$VERSION"; rm -rf "build/dist"; mkdir -p "$DIST"
ZIP="$DIST/Podx-$VERSION.zip"; DMG="$DIST/Podx-$VERSION.dmg"
ditto -c -k --sequesterRsrc --keepParent "$APP" "$ZIP"

# Signed with a Developer ID: have Apple notarize it, so a new Mac opens it without a warning.
# Needs, once: xcrun notarytool store-credentials <profile> --apple-id … --team-id …
NOTARIZE=0
codesign -dvv "$APP" 2>&1 | grep -q "Authority=Developer ID Application" && NOTARIZE=1
if (( NOTARIZE )); then
  xcrun notarytool submit "$ZIP" --keychain-profile $NOTARY_PROFILE --wait
  xcrun stapler staple "$APP"
  rm "$ZIP"; ditto -c -k --sequesterRsrc --keepParent "$APP" "$ZIP"      # again, with the ticket inside
fi

STAGE="build/dmg-stage"; rm -rf "$STAGE"; mkdir -p "$STAGE"
ditto "$APP" "$STAGE/Podx.app"
ln -s /Applications "$STAGE/Applications"
hdiutil create -quiet -volname "Podx $VERSION" -srcfolder "$STAGE" -ov -format UDZO "$DMG"
rm -rf "$STAGE"
if (( NOTARIZE )); then
  codesign --force --timestamp -s "$(codesign -dvv "$APP" 2>&1 | sed -n 's/^Authority=\(Developer ID Application: .*\)/\1/p')" "$DMG"
  xcrun notarytool submit "$DMG" --keychain-profile $NOTARY_PROFILE --wait
  xcrun stapler staple "$DMG"
fi
cp "$DMG" "$DIST/Podx.dmg"

SIG=$($SPARKLE/bin/sign_update --account podx "$ZIP")      # sparkle:edSignature="…" length="…"
MINOS=$(plutil -extract LSMinimumSystemVersion raw Info.plist)
NOTES_HTML=$(print -r -- "$NOTES" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g' -e 's/；/；<br\/>/g')
cat > "$DIST/appcast.xml" <<EOF
<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle">
  <channel>
    <title>Podx</title>
    <item>
      <title>Podx $VERSION</title>
      <pubDate>$(LC_ALL=C date -u "+%a, %d %b %Y %H:%M:%S +0000")</pubDate>
      <sparkle:version>$BUILD</sparkle:version>
      <sparkle:shortVersionString>$VERSION</sparkle:shortVersionString>
      <sparkle:minimumSystemVersion>$MINOS</sparkle:minimumSystemVersion>
      <description><![CDATA[<p>$NOTES_HTML</p>]]></description>
      <enclosure url="https://github.com/$REPO/releases/download/v$VERSION/Podx-$VERSION.zip"
                 type="application/octet-stream" $SIG />
    </item>
  </channel>
</rss>
EOF

gh release create "v$VERSION" --repo $REPO --target main --title "Podx $VERSION" --notes "$NOTES" \
  "$ZIP" "$DMG" "$DIST/Podx.dmg" "$DIST/appcast.xml"

osascript -e 'tell application id "com.jeffchuwa.podx" to quit' >/dev/null 2>&1 || true; sleep 1; pkill -x Podx 2>/dev/null || true
rm -rf /Applications/Podx.app
ditto "$APP" /Applications/Podx.app
open /Applications/Podx.app
echo "Released v$VERSION: https://github.com/$REPO/releases/tag/v$VERSION"
