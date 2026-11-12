#!/usr/bin/env bash
# Build a seed-only initramfs with the exact syzkaller runtime selected by the
# caller. This is remote-QEMU infrastructure, not a replacement for the
# historical M3.3 harness.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")" && pwd)
PROG=${1:?usage: build_initramfs-current.sh <prog.syz> <out.cpio.gz>}
OUT=${2:?}
SRC=${EXECVERIFY_BASE_INITRAMFS:-/home/xujunru/syzkaller-docker/out/initramfs}
EXECPROG=${EXECVERIFY_EXECPROG:?EXECVERIFY_EXECPROG is required}
EXECUTOR=${EXECVERIFY_EXECUTOR:?EXECVERIFY_EXECUTOR is required}

STAGE=$(mktemp -d)
cleanup() { rm -rf "$STAGE"; }
trap cleanup EXIT
cp -a "$SRC"/. "$STAGE"/
cp "$EXECPROG" "$STAGE/syz-execprog"
cp "$EXECUTOR" "$STAGE/syz-executor"

# The current linux_amd64 executor is dynamically linked while the historical
# initramfs executor is static-pie. Copy its glibc runtime explicitly.
for lib in /lib64/libstdc++.so.6 /lib64/libm.so.6 /lib64/libgcc_s.so.1 \
    /lib64/libc.so.6 /lib64/ld-linux-x86-64.so.2; do
    cp "$lib" "$STAGE/lib64/"
done

cp "$ROOT/initramfs/init" "$STAGE/init"
chmod +x "$STAGE/init"
cp "$PROG" "$STAGE/repro.syz"
( cd "$STAGE" && find . | cpio -o -H newc 2>/dev/null | gzip -9 ) > "$OUT"
echo "built $OUT ($(du -h "$OUT" | cut -f1)) with prog $PROG"
