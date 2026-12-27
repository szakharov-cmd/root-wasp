#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
command -v python3 >/dev/null || { echo "Install Python 3.10+ first"; exit 1; }
python3 -c 'import sys; assert sys.version_info >= (3,10), "Python 3.10+ required"'
command -v git >/dev/null || echo "Warning: git is missing; GitHub clone will be unavailable."
mkdir -p data
if command -v systemctl >/dev/null && systemctl --user show-environment >/dev/null 2>&1; then
  mkdir -p "$HOME/.config/systemd/user"
  APP="$(pwd -P)"
  PY="$(command -v python3)"
  # systemd unit has quoted paths; refuse characters that could alter unit syntax.
  case "$APP$PY" in *\"*|*%*|*\\*|*$'\n'*) echo "Use a simple checkout path"; exit 1;; esac
  cat > "$HOME/.config/systemd/user/root-wasp.service" <<EOF
[Unit]
Description=RootWasp local server
After=network.target

[Service]
Type=simple
WorkingDirectory="$APP"
ExecStart="$PY" "$APP/server.py"
Environment=STUDIO_PORT=3000
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now root-wasp.service
  systemctl --user restart root-wasp.service
  echo "RootWasp: http://127.0.0.1:3000"
else
  echo "systemd user session unavailable. Start with: ./start.sh"
fi
