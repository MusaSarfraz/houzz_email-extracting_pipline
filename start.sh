#!/usr/bin/env bash
# Start Lead Desk on macOS / Linux. All the setup logic is in start.py.
cd "$(dirname "$0")"
exec "$(command -v python3 || command -v python)" start.py "$@"
