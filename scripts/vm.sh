#!/usr/bin/env bash
# Start / stop / restart the QEMU VMs used by the ft/st arms.
#   bash scripts/vm.sh start-all        # boots VMs 0..N-1
#   bash scripts/vm.sh restart <index>  # used by vm.restart_cmd between tasks and after crashes
#   bash scripts/vm.sh stop-all
# Every VM runs with -snapshot, so a restart gives a clean disk. KASLR is disabled so that
# KCOV PCs match vmlinux. Adjust the variables below (or export them before calling).
set -euo pipefail

N_VMS=${N_VMS:-4}
BASE_PORT=${BASE_PORT:-10021}
KERNEL=${KERNEL:-/path/to/linux/arch/x86/boot/bzImage}
IMAGE=${IMAGE:-/path/to/bullseye.img}
MEM=${MEM:-4096}
CPUS=${CPUS:-2}
RUN_DIR=${RUN_DIR:-/tmp/ifz-vms}
mkdir -p "$RUN_DIR"

start() {
  local i=$1 port=$((BASE_PORT + $1))
  qemu-system-x86_64 \
    -m "$MEM" -smp "$CPUS" -enable-kvm -cpu host -machine q35 \
    -kernel "$KERNEL" \
    -append "console=ttyS0 root=/dev/sda earlyprintk=serial net.ifnames=0 nokaslr panic_on_warn=0 oops=panic panic=1" \
    -drive file="$IMAGE",format=raw,if=none,id=d0 -device ahci,id=ahci -device ide-hd,drive=d0,bus=ahci.0 \
    -snapshot \
    -net user,host=10.0.2.10,hostfwd=tcp:127.0.0.1:${port}-:22 -net nic,model=e1000 \
    -no-reboot -display none -serial file:"$RUN_DIR/vm$i.console.log" \
    -pidfile "$RUN_DIR/vm$i.pid" -daemonize
  echo "vm$i started (ssh port $port)"
}

stop() {
  local pidf="$RUN_DIR/vm$1.pid"
  if [ -f "$pidf" ]; then
    kill "$(cat "$pidf")" 2>/dev/null || true
    for _ in $(seq 1 20); do kill -0 "$(cat "$pidf")" 2>/dev/null || break; sleep 0.5; done
    kill -9 "$(cat "$pidf")" 2>/dev/null || true
    rm -f "$pidf"
  fi
  # keep the console log of crashed runs
  [ -f "$RUN_DIR/vm$1.console.log" ] && mv "$RUN_DIR/vm$1.console.log" "$RUN_DIR/vm$1.console.$(date +%s).log" || true
}

case "${1:-}" in
  start) start "$2" ;;
  stop) stop "$2" ;;
  restart) stop "$2"; start "$2" ;;
  start-all) for i in $(seq 0 $((N_VMS - 1))); do start "$i"; done ;;
  stop-all) for i in $(seq 0 $((N_VMS - 1))); do stop "$i"; done ;;
  *) echo "usage: $0 start|stop|restart <i> | start-all | stop-all"; exit 1 ;;
esac
