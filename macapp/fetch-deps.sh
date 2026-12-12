#!/bin/zsh
# Downloads the two things Podx.app bundles but this repository does not store, into
# macapp/vendor/ (git-ignored). Both are pinned and checked against a SHA-256, and a
# download that does not match is deleted, never unpacked.
#
#   python/       CPython from astral-sh/python-build-standalone (relocatable, arm64)
#   sparkle/      Sparkle, the auto-update framework, plus its signing tools
set -euo pipefail
cd "$(dirname "$0")"
VENDOR=vendor
mkdir -p "$VENDOR/downloads"

PY_VERSION=3.13.18
PY_BUILD=20261124
PY_FILE="cpython-$PY_VERSION+$PY_BUILD-aarch64-apple-darwin-install_only_stripped.tar.gz"
PY_URL="https://github.com/astral-sh/python-build-standalone/releases/download/$PY_BUILD/${PY_FILE//+/%2B}"
PY_SHA=296f0903cccda15a5c9d3d8393cd2204718aeffd9b095a00f812d75c7b1c0967

SPARKLE_VERSION=2.10.1
SPARKLE_FILE="Sparkle-$SPARKLE_VERSION.tar.xz"
SPARKLE_URL="https://github.com/sparkle-project/Sparkle/releases/download/$SPARKLE_VERSION/$SPARKLE_FILE"
SPARKLE_SHA=1a856d2a9edb8e628de88121d7be04cf0e2167f8641650b78fca00b14244cf27

fetch() {  # url file sha256
  local dest="$VENDOR/downloads/$2"
  if [[ ! -f $dest ]]; then
    echo "Downloading $2"
    curl -fL --retry 3 -o "$dest.part" "$1"
    mv "$dest.part" "$dest"
  fi
  local got=$(shasum -a 256 "$dest" | cut -d' ' -f1)
  if [[ $got != $3 ]]; then
    rm -f "$dest"
    echo "error: $2 has SHA-256 $got, expected $3. Deleted it." >&2
    exit 1
  fi
}

if [[ ! -x $VENDOR/python/bin/python3 || $(cat $VENDOR/python/.version 2>/dev/null) != "$PY_VERSION+$PY_BUILD" ]]; then
  fetch "$PY_URL" "$PY_FILE" "$PY_SHA"
  rm -rf "$VENDOR/python"
  tar -xzf "$VENDOR/downloads/$PY_FILE" -C "$VENDOR"      # unpacks to python/
  echo "$PY_VERSION+$PY_BUILD" > "$VENDOR/python/.version"
fi

if [[ ! -d $VENDOR/sparkle/Sparkle.framework || $(cat $VENDOR/sparkle/.version 2>/dev/null) != "$SPARKLE_VERSION" ]]; then
  fetch "$SPARKLE_URL" "$SPARKLE_FILE" "$SPARKLE_SHA"
  rm -rf "$VENDOR/sparkle"; mkdir -p "$VENDOR/sparkle"
  tar -xJf "$VENDOR/downloads/$SPARKLE_FILE" -C "$VENDOR/sparkle"
  echo "$SPARKLE_VERSION" > "$VENDOR/sparkle/.version"
fi
echo "Dependencies ready in macapp/$VENDOR"
