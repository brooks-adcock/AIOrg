#!/bin/sh
set -e
cd /app/code
export PYTHONPATH="/app/code${PYTHONPATH:+:$PYTHONPATH}"
exec python main.py
