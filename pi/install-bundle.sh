#!/bin/bash
# Software-only install/update. USB image, gadget, settings and backup data are preserved.
set -euo pipefail
SOURCE=$(dirname "$(readlink -f "$0")")
exec python3 "$SOURCE/installer.py" --source "$SOURCE" "$@"
