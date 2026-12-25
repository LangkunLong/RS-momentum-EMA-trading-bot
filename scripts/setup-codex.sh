#!/bin/sh
# Run from a trusted checkout. Use the same development extras as CI.
set -eu
cd "$(dirname "$0")/.."
if [ ! -x .venv/bin/python ]; then
    python -m venv .venv
fi
.venv/bin/python -m pip install -r requirements.txt '.[gepa]'
.venv/bin/python -m pip check
