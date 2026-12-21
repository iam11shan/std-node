#!/bin/sh
cd "$(dirname "$0")"
exec python3 serve.py config.json
