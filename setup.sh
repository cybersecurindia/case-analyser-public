#!/usr/bin/env bash
# Case Analyser - setup for Linux (Debian/Ubuntu). Installs system tools if apt is available.
set -e
cd "$(dirname "$0")"
if command -v apt-get >/dev/null 2>&1; then
  SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"
  $SUDO apt-get update -qq
  $SUDO apt-get install -y -qq python3-venv tesseract-ocr tesseract-ocr-hin 7zip unar pst-utils || true
  $SUDO apt-get install -y -qq 7zip-rar || true   # RAR codec for 7-Zip (non-free component)
fi
[ -d .venv ] || python3 -m venv .venv
. .venv/bin/activate
pip install -q --upgrade pip
pip install -r requirements.txt
python -m analyser.extract.ocr || true
echo "Setup complete. Run ./start.sh"
