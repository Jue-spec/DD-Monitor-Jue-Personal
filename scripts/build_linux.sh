#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
python -m PyInstaller --clean --noconfirm DDMonitor.spec
cp scripts/run.sh dist/DDMonitor/
mkdir -p dist/DDMonitor/resources
cp resources/splash.jpg resources/vtb.csv dist/DDMonitor/resources/
cp LICENSE dist/DDMonitor/
cp docs/third-party-licenses.md dist/DDMonitor/THIRD-PARTY-LICENSES.md
cp -r docs/licenses dist/DDMonitor/
