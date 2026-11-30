#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
if [[ "$(id -u)" == 0 ]]; then
  echo 'Run as a regular Linux user with sudo access, not root.' >&2
  exit 1
fi
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-dev build-essential ffmpeg fontconfig ca-certificates openssh-server logrotate
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python scripts/build_publishers.py --download-go
mkdir -p data/downloads logs
chmod 700 data data/downloads logs
printf '%s\n' 'Base installation ready. Next: scripts/configure.py, setup_colab_transfer.py, then install PM2/start the bot. See docs/INSTALL.md.'
