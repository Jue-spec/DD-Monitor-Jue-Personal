#!/bin/zsh
set -eu
cd "$(dirname "$0")/.."
python -m PyInstaller --clean --noconfirm DDMonitor.spec
for target in dist/DDMonitor dist/DDMonitor.app/Contents/MacOS; do
    mkdir -p "$target/resources"
    cp resources/splash.jpg resources/vtb.csv "$target/resources/"
    cp LICENSE "$target/"
    cp docs/third-party-licenses.md "$target/THIRD-PARTY-LICENSES.md"
    cp -r docs/licenses "$target/"
done
