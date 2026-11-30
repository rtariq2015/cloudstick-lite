#!/bin/bash
# Legacy progress download now applies the full validated software release.
set -euo pipefail
SOURCE=$(dirname "$(readlink -f "$0")")
exec bash "$SOURCE/install-bundle.sh" "$@"
