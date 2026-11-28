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
  if ! grep -q "func (git \*gitRepo) installFetchedName" pkg/vcs/git.go; then
    echo "error: pkg/vcs/git.go does not contain installFetchedName (single-ref fetch must install a local tag/branch)" >&2
    return 1
  fi
  # FETCH_HEAD being non-empty is not enough: `git fetch <remote> <tag>`
  # writes objects but does not create refs/tags/<name>, so checkout fails.
  # The unit test checks CheckoutCommit of an annotated tag, a lightweight
  # tag, and a branch, including that the name itself resolves afterwards.
  if ! go test ./pkg/vcs/ -count=1 -timeout 120s -run 'TestGitCheckoutFetchedName'; then
    echo "error: TestGitCheckoutFetchedName failed; named-ref checkout after single-ref fetch is not working" >&2
    return 1
  fi
  echo "fetch-refspec verified: CheckoutCommit resolves annotated tags, lightweight tags, and branches" >&2
}
verify_fetch_requested_ref

go test ./pkg/aflow/backend/openai/
go build -o syz-aflow ./tools/syz-aflow
./syz-aflow 2>&1 | head -3 || true
echo "built: $WT/syz-aflow"
echo "note: 'built' means the binary compiled; named-ref checkout verification is the line above."
