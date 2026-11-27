#!/usr/bin/env bash
# Copy syz-execprog / syz-executor (and optionally a static bpftrace) into every VM.
#   SYZ=/path/to/syzkaller KEY=/path/to/key bash scripts/push_vm_tools.sh 10021 10022 10023 10024
# The VMs run with -snapshot, so files copied at runtime are lost on restart: bake them into the image
# once instead (mount the image and copy into /root and /usr/bin), or run this script after every boot.
set -euo pipefail
SYZ=${SYZ:?set SYZ to the syzkaller checkout}
KEY=${KEY:?set KEY to the VM ssh key}
BPFTRACE=${BPFTRACE:-}   # optional path to a static bpftrace binary
OPTS=(-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -i "$KEY")
for port in "$@"; do
  scp "${OPTS[@]}" -P "$port" "$SYZ/bin/linux_amd64/syz-execprog" "$SYZ/bin/linux_amd64/syz-executor" root@localhost:/root/
  if [ -n "$BPFTRACE" ]; then scp "${OPTS[@]}" -P "$port" "$BPFTRACE" root@localhost:/usr/bin/bpftrace; fi
  ssh "${OPTS[@]}" -p "$port" root@localhost 'chmod +x /root/syz-execprog /root/syz-executor; bpftrace --version'
done
