#!/usr/bin/env sh
command -v python3 >/dev/null || { echo "Install Python 3.9+ first (e.g. sudo apt install python3)."; exit 1; }
exec python3 "$(dirname "$0")/install.py" "$@"
