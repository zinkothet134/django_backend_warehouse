#!/usr/bin/env bash
# Run in the Linux Seenode build environment, AFTER installing requirements.txt.
set -euo pipefail
cd "$(dirname "$0")"
if [[ "$(uname -s)" != Linux ]]; then
  echo 'This installer is for the Linux deployment environment only.' >&2
  exit 1
fi
export PLAYWRIGHT_BROWSERS_PATH=0
python -c 'import PIL, playwright; print("Python rendering dependencies available")'
apt-get update
apt-get install -y --no-install-recommends fontconfig fonts-noto-core tzdata
python -m playwright install --with-deps --only-shell chromium
fc-cache -f
python check_native_render_runtime.py
