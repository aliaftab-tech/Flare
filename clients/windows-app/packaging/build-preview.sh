#!/usr/bin/env bash
# Linux cross-build packaging. Supply the Windows x64 release built with
# tauri/custom-protocol and its matching x64 WebView2Loader.dll.
set -euo pipefail
cd "$(dirname "$0")/../../.."
exe=${1:?Expected absolute path to freefall-desktop.exe}
loader=${2:?Expected absolute path to WebView2Loader.dll}
out=$PWD/clients/windows-app/packaging/out
mkdir -p "$out"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
stage=$tmp/Flare
site=$stage/brain/python/Lib/site-packages
mkdir -p "$stage/bin"
cp "$exe" "$stage/bin/freefall-desktop.exe"
cp "$loader" "$stage/bin/WebView2Loader.dll"
cp LICENSE "$stage/"
cp clients/windows-app/src-tauri/icons/icon.ico "$stage/Flare.ico"
python3 scripts/dmg_brain.py check-lock --target windows
python3 -m pip install --target "$site" --platform win_amd64 --python-version 3.13 --abi cp313 \
  --implementation cp --no-compile --no-deps --only-binary=:all: --require-hashes \
  -r scripts/brain-lock-windows.txt --report "$tmp/report.json"
python3 scripts/dmg_brain.py check-report --target windows --report "$tmp/report.json"
curl -fsSL https://api.nuget.org/v3-flatcontainer/python/3.13.17/python.3.13.17.nupkg -o "$tmp/python.zip"
echo "dce409744b088f94c6e37ba41f8100c384c27e029e843237364c602d30d475e5  $tmp/python.zip" | sha256sum -c -
unzip -q "$tmp/python.zip" 'tools/*' -x 'tools/Lib/site-packages/*' 'tools/Lib/ensurepip/*' 'tools/include/*' 'tools/libs/*' -d "$tmp"
cp -r "$tmp/tools/." "$stage/brain/python/"
cp -r src/freefall "$site/"
find "$site/freefall" -type d -name __pycache__ -prune -exec rm -r {} +
makensis -DSTAGE="$stage" -DOUTPUT="$out/Flare-Setup.exe" clients/windows-app/packaging/preview.nsi
(cd "$out" && sha256sum Flare-Setup.exe > SHA256SUMS.txt)
