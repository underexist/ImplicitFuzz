#!/usr/bin/env bash
# Build syz-aflow with the OpenAI-compatible (DeepSeek) provider, WITHOUT touching the pinned syzkaller tree.
#   SYZ=/home/xujunru/syzkaller-d30566576f/syzkaller bash scripts/build_syz_aflow.sh
# Creates a git worktree next to the pinned checkout (same commit d305), applies
# patches/syzkaller-d305-openai-provider.patch there, runs the adapter's unit tests and builds
# <worktree>/syz-aflow. Point seedgen.syz_aflow at the printed path.
set -euo pipefail
HERE=$(cd "$(dirname "$0")/.." && pwd)
SYZ=${SYZ:?set SYZ to the pinned syzkaller checkout}
WT=${WT:-$(dirname "$SYZ")/syzkaller-aflow-openai}
PATCH=$HERE/patches/syzkaller-d305-openai-provider.patch
FETCH_PATCH=$HERE/patches/syzkaller-d305-fetch-requested-ref.patch
[ -f "${SYZ_ENV:-$(dirname "$SYZ")/env.sh}" ] && . "${SYZ_ENV:-$(dirname "$SYZ")/env.sh}" || true

if [ ! -d "$WT" ]; then
  git -C "$SYZ" worktree add --detach "$WT" HEAD
fi
cd "$WT"
apply_patch() {
  local p=$1
  local name
  name=$(basename "$p")
  if git apply --check "$p" 2>/dev/null; then
    git apply "$p"
    echo "applied $name" >&2
  elif git apply --reverse --check "$p" 2>/dev/null; then
    echo "patch $name already applied" >&2
  else
    echo "error: patch $name is incompatible with the current source (not applied, not already present)" >&2
    return 1
  fi
}
apply_patch "$PATCH"
apply_patch "$FETCH_PATCH"

verify_fetch_requested_ref() {
  # The fetch patch must be in the tree; a successful go build is not enough.
  if ! grep -q "Fetch the requested commit, tag, or branch" pkg/vcs/git.go; then
    echo "error: pkg/vcs/git.go does not contain the requested-ref fetchRemote change" >&2
    return 1
  fi
  # Exercise the patched command shape: fetch a named tag, not every remote tag.
  local tmp src dst
  tmp=$(mktemp -d)
  src=$tmp/src
  dst=$tmp/dst
  git init -q "$src"
  git -C "$src" config user.email "build@example"
  git -C "$src" config user.name "build"
  git -C "$src" commit --allow-empty -qm "base"
  git -C "$src" tag v6.1
  git init -q "$dst"
  git -C "$dst" remote add r "$src"
  if ! git -C "$dst" fetch --force r v6.1; then
    echo "error: git fetch --force <remote> v6.1 failed in the local smoke test" >&2
    rm -rf "$tmp"
    return 1
  fi
  if [ ! -s "$dst/.git/FETCH_HEAD" ]; then
    echo "error: FETCH_HEAD empty after fetching the requested tag" >&2
    rm -rf "$tmp"
    return 1
  fi
  rm -rf "$tmp"
  echo "fetch-refspec verified: requested tag fetch populated FETCH_HEAD" >&2
}
verify_fetch_requested_ref

go test ./pkg/aflow/backend/openai/
go build -o syz-aflow ./tools/syz-aflow
./syz-aflow 2>&1 | head -3 || true
echo "built: $WT/syz-aflow"
echo "note: 'built' means the binary compiled; fetch-refspec verification is the line above."
