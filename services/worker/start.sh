#!/bin/sh
set -e
export PYTHONPATH="/app/code:/app/shared${PYTHONPATH:+:$PYTHONPATH}"
cd /app/code
exec python main.py
