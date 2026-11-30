#!/usr/bin/env bash
# Check out the engine's data branch into ./data (read-only for people and managers; only the tick writes it).
set -euo pipefail
cd "$(dirname "$0")/.."
if git fetch --quiet --depth 1 origin data 2>/dev/null; then
  git worktree remove --force data 2>/dev/null || rm -rf data
  git worktree prune
  git worktree add --quiet --detach data FETCH_HEAD
  echo "data synced: $(git -C data log -1 --format='%s (%cr)')"
else
  echo "no data branch yet: the first tick has not landed" >&2
  exit 3
fi
