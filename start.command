#!/bin/sh
# macOS: double-click to connect this Mac to your Linux computer
cd "$(dirname "$0")" || exit 1
exec python3 client.py --name mac "$@"
