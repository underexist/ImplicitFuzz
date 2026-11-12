#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
EX="$ROOT/extraction"
BUILD="$EX/build"
LLVM_LIB="/home/xujunru/.local/opt/llvm21-rpm/usr/lib64"
LLVM21_LIB="$LLVM_LIB/llvm21/lib64"
SVF_BUILD="/home/xujunru/implicitfuzz-toolchain/SVF/verify-llvm21-build4"
Z3_LIB="/home/xujunru/implicitfuzz-toolchain/z3-install/lib64"
RUN_LD="$LLVM_LIB:$LLVM21_LIB:$Z3_LIB:$SVF_BUILD/lib"

usage() {
  cat >&2 <<'EOF'
usage: run_reverse_lookup_smoke.sh [options]

Options:
  --rsrc-bc PATH       rsrc TU bitcode (default: /tmp/io_uring_rsrc.bc)
  --rw-bc PATH         rw TU bitcode (default: /tmp/io_uring_rw.bc)
  --rsrc-facts PATH    output rsrc facts (default: /tmp/io_uring_rsrc.facts.jsonl)
  --rw-facts PATH      output rw facts (default: /tmp/io_uring_rw.facts.jsonl)
  --db PATH            output SQLite DB (default: /tmp/reverse_lookup_smoke.db)
  --keep-facts         accepted for compatibility; facts are retained by default
EOF
  exit 2
}

RSRC_BC="/tmp/io_uring_rsrc.bc"
RW_BC="/tmp/io_uring_rw.bc"
RSRC_FACTS="/tmp/io_uring_rsrc.facts.jsonl"
RW_FACTS="/tmp/io_uring_rw.facts.jsonl"
DB="/tmp/reverse_lookup_smoke.db"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --rsrc-bc) [[ $# -ge 2 ]] || usage; RSRC_BC="$2"; shift 2 ;;
    --rw-bc) [[ $# -ge 2 ]] || usage; RW_BC="$2"; shift 2 ;;
    --rsrc-facts) [[ $# -ge 2 ]] || usage; RSRC_FACTS="$2"; shift 2 ;;
    --rw-facts) [[ $# -ge 2 ]] || usage; RW_FACTS="$2"; shift 2 ;;
    --db) [[ $# -ge 2 ]] || usage; DB="$2"; shift 2 ;;
    --keep-facts) shift ;;
    -h|--help) usage ;;
    *) echo "unknown option: $1" >&2; usage ;;
  esac
done

if [[ ! -f "$RSRC_BC" ]]; then
  fallback="/tmp/implicitfuzz-io_uring-all/bc/io_uring_rsrc.bc"
  [[ -f "$fallback" ]] && RSRC_BC="$fallback"
fi
if [[ ! -f "$RW_BC" ]]; then
  fallback="/tmp/implicitfuzz-io_uring-all/bc/io_uring_rw.bc"
  [[ -f "$fallback" ]] && RW_BC="$fallback"
fi

for required in "$RSRC_BC" "$RW_BC"; do
  if [[ ! -f "$required" ]]; then
    echo "missing bitcode: $required (pass --rsrc-bc/--rw-bc or prepare the full corpus)" >&2
    exit 2
  fi
done
[[ -x "$BUILD/implicitfuzz-extract" ]] || {
  echo "missing extractor: $BUILD/implicitfuzz-extract" >&2
  exit 2
}

mkdir -p "$(dirname "$RSRC_FACTS")" "$(dirname "$RW_FACTS")" "$(dirname "$DB")"

extract_one() {
  local bc="$1"
  local facts="$2"
  echo "extracting $(basename "$bc") -> $facts"
  env -u LD_LIBRARY_PATH LD_LIBRARY_PATH="$RUN_LD" \
    "$BUILD/implicitfuzz-extract" \
    -jsonl-out "$facts" \
    -primitive-summary "$EX/schema/primitive_summary.json" \
    "$bc"
}

extract_one "$RSRC_BC" "$RSRC_FACTS"
extract_one "$RW_BC" "$RW_FACTS"

cd "$ROOT"
python3 "$EX/scripts/build_reverse_lookup_smoke.py" \
  --facts "$RSRC_FACTS" \
  --facts "$RW_FACTS" \
  --db "$DB"
