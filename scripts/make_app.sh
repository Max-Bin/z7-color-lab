#!/bin/sh
# Build a double-clickable launcher next to the project folder.
set -e
root=$(cd "$(dirname "$0")/.." && pwd)
app="$(dirname "$root")/Z7 Color Lab.app"
[ -e "$app" ] && { echo "Already exists: $app"; exit 1; }
osacompile -o "$app" -e "do shell script quoted form of \"$root/.venv/bin/python\" & \" \" & quoted form of \"$root/launcher.py\" & \" >/dev/null 2>&1 &\""
echo "$app"
