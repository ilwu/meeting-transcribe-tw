#!/bin/sh
# Update to the latest version: git pull, check packages, replace the whisper engine if outdated, run the self-check.
cd "$(dirname "$0")"
if [ -x .venv/bin/python ]; then PY=.venv/bin/python; else PY=python3; fi
# exec: the shell is replaced before git pull can change this file under it.
exec "$PY" utils/update.py
