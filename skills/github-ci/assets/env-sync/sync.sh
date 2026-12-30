#!/usr/bin/env bash
set +x
set -euo pipefail
here="$(cd -- "$(dirname -- "$0")" && pwd)"
if [[ "${1:-}" == "--check-hook" || "${1:-}" == "--run" ]]; then
  exec python3 -I -B "$here/pre_push.py" "$@"
fi
exec python3 -I -B "$here/sync.py" "$@"
