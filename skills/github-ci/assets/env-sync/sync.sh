#!/usr/bin/env bash
set +x
set -euo pipefail
here="$(cd -- "$(dirname -- "$0")" && pwd)"
exec python3 -I -B "$here/sync.py" "$@"
