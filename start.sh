#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname -- "$0")"
if [[ -x .rootwasp/runtime/bin/ollama ]]; then
    # Use the installed services rather than launching a conflicting second server.
    exec systemctl --user start root-wasp.service
fi
# Developer mode with separately configured local Ollama (disable cloud yourself).
exec python3 server.py
