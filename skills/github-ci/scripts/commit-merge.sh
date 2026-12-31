#!/usr/bin/env bash
set -euo pipefail

SOURCE="${BASH_SOURCE[0]}"
while [[ -L "$SOURCE" ]]; do
  DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
  SOURCE="$(readlink "$SOURCE")"
  [[ "$SOURCE" == /* ]] || SOURCE="$DIR/$SOURCE"
done
SCRIPT_DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"

usage() {
  cat <<'EOF'
Usage: commit-merge.sh <project-name-or-path> "<commit-message>"

Stages all changes, creates a commit (running configured git hooks),
merges the current branch into dev_ci and main, then pushes all branches.
Set GITHUB_CI_MERGE_TARGETS to override the target list.
EOF
}

if [[ $# -lt 2 || "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  [[ $# -ge 2 ]] || exit 2
  exit 0
fi

project="$1"
message="$2"
shift 2

if [[ -d "$project" ]]; then
  project_dir="$project"
elif [[ -d "$HOME/Codex/$project" ]]; then
  project_dir="$HOME/Codex/$project"
elif [[ -d "$PWD/$project" ]]; then
  project_dir="$PWD/$project"
else
  echo "Project directory not found: $project" >&2
  exit 2
fi

project_root="$(git -C "$project_dir" rev-parse --show-toplevel 2>/dev/null)" || {
  echo "Not a Git repository: $project_dir" >&2
  exit 2
}
cd "$project_root"

read -r -a targets <<< "${GITHUB_CI_MERGE_TARGETS:-dev_ci main}"
if [[ ${#targets[@]} -eq 0 ]]; then
  echo "No merge targets configured." >&2
  exit 2
fi

source_branch="$(git branch --show-current)"
if [[ -z "$source_branch" ]]; then
  echo "Refusing to commit on detached HEAD." >&2
  exit 2
fi
for target in "${targets[@]}"; do
  if [[ "$source_branch" == "$target" ]]; then
    echo "Run this from a development branch, not $target." >&2
    exit 2
  fi
  git show-ref --verify --quiet "refs/heads/$target" || {
    echo "Missing local branch: $target" >&2
    exit 2
  }
done

if [[ -n "$(git status --porcelain)" ]]; then
  git add -A
  git commit -m "$message"
else
  echo "No working tree changes to commit."
fi

commit="$(git rev-parse --short HEAD)"
git fetch origin --prune

for target in "${targets[@]}"; do
  git switch "$target"
  if git show-ref --verify --quiet "refs/remotes/origin/$target"; then
    git merge --ff-only "origin/$target"
  fi
  git merge --no-ff "$source_branch" -m "chore(merge): merge $source_branch into $target"
done
git switch "$source_branch"

git push origin "$source_branch"
for target in "${targets[@]}"; do
  git push origin "$target"
done

printf 'Committed %s on %s and pushed:' "$commit" "$source_branch"
for target in "${targets[@]}"; do
  printf ' %s=%s' "$target" "$(git rev-parse --short "$target")"
done
printf '\n'
