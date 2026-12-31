#!/usr/bin/env bash
set -euo pipefail

SOURCE="${BASH_SOURCE[0]}"
while [[ -L "$SOURCE" ]]; do
  DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
  SOURCE="$(readlink "$SOURCE")"
  [[ "$SOURCE" == /* ]] || SOURCE="$DIR/$SOURCE"
done
SCRIPT_DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
INIT="$SCRIPT_DIR/init.py"

usage() {
  cat <<'EOF'
Usage: init-project.sh <project-name-or-path> [init.py options...]

With only a project name, defaults to:
  --workflows --parallel-verify --staging dev_ci

The generator always previews first and asks for confirmation in a terminal.
Do not pass --apply directly. Use init.py with --upgrade for managed updates.
EOF
}

if [[ "${1:-}" == "--yes" ]]; then
  echo "--yes is not supported; review the preview and confirm interactively." >&2
  exit 2
fi
if [[ $# -lt 1 || "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  [[ $# -ge 1 ]] || exit 2
  exit 0
fi

project="$1"
shift
for arg in "$@"; do
  if [[ "$arg" == "--apply" ]]; then
    echo "init-project.sh previews before applying; confirm interactively instead of passing --apply" >&2
    exit 2
  fi
done

if [[ -d "$project" ]]; then
  project_dir="$project"
elif [[ -d "$HOME/Codex/$project" ]]; then
  project_dir="$HOME/Codex/$project"
elif [[ -d "$PWD/$project" ]]; then
  project_dir="$PWD/$project"
else
  echo "Project directory not found: $project" >&2
  echo "Pass a path or place the project under $HOME/Codex or the current directory." >&2
  exit 2
fi

project_root="$(git -C "$project_dir" rev-parse --show-toplevel 2>/dev/null)" || {
  echo "Not a Git repository: $project_dir" >&2
  exit 2
}
cd "$project_root"

has_mode=0
for arg in "$@"; do
  case "$arg" in
    --shared|--workflows|--mode)
      has_mode=1
      ;;
    --mode=*)
      has_mode=1
      ;;
  esac
done

run_init() {
  if [[ $has_mode -eq 0 ]]; then
    python3 "$INIT" --workflows --parallel-verify --staging dev_ci "$@"
  else
    python3 "$INIT" "$@"
  fi
}

run_init "$@"
if [[ ! -t 0 ]]; then
  echo "Preview only. Run in a terminal to confirm, or invoke init.py with --apply after explicit confirmation." >&2
  exit 0
fi
read -r -p "Apply these changes? [y/N] " answer
case "$answer" in
  y|Y|yes|YES) ;;
  *) echo "Preview only; nothing written." >&2; exit 0 ;;
esac
run_init "$@" --apply
