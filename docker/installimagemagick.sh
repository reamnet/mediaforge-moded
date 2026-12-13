#!/usr/bin/env bash
set -euo pipefail

stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
cd "$stage"
version=7.1.2-38
curl -fsSL --retry 2 "https://github.com/ImageMagick/ImageMagick/releases/download/$version/ImageMagick-$version-x86_64.AppImage" -o magick
echo '77cd33eca32b54057a507887b65587c8f30356b8816695f141cad3d9eddc7585  magick' | sha256sum --check
chmod +x ./magick
./magick --appimage-extract
cp -r ./squashfs-root/usr/* /usr
ldconfig
magick -version
