"""Running syzkaller programs in QEMU VMs over ssh (syz-execprog + optional bpftrace).

One ssh round trip per execution: the program and the bpftrace script are sent
base64-encoded inside a remote bash script whose output is split by markers.
"""

from __future__ import annotations

import atexit
import base64
import hashlib
import os
import queue
import re
import shlex
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field

from .config import VMConfig, VMInstance
from .probes import READY

_CALL_RE = re.compile(r"CALL (\d+): signal (\d+), coverage (\d+) errno (\d+)(.*)")
_WARN_RE = re.compile(r"(BUG:|WARNING:|KASAN:|UBSAN:|KMSAN:|general protection|Kernel panic|Oops|"
                      r"kernel BUG|unreferenced object|INFO: task .* blocked)")
_PARSE_ERR_HINTS = ("failed to parse", "unknown syscall", "parse error", "failed to deserialize",
                    "bad call", "unexpected", "want", "unknown arg", "unknown resource")


@dataclass
class ExecResult:
    vm: str
    ok: bool = False                      # executor ran the program (it may still have call errors)
    parse_error: str = ""
    vm_error: str = ""                    # ssh/VM failure (VM is restarted)
    timeout: bool = False
    returncode: int | None = None
    calls: list[dict] = field(default_factory=list)       # [{idx, errno, cover, flags}]
    cover: dict[str, list[int]] = field(default_factory=dict)  # "0".."n", "extra" -> PCs
    probe_text: str = ""
    probe_error: str = ""
    probe_ready: bool = False
    kernel_warnings: list[str] = field(default_factory=list)
    stdout_tail: str = ""
    stderr_tail: str = ""
    duration: float = 0.0

    def call_summary(self, n_program_calls: int | None = None) -> str:
        if self.parse_error:
            return f"PROGRAM REJECTED BY syz-execprog (not executed):\n{self.parse_error}"
        lines = []
        for c in self.calls:
            st = "ok" if c["errno"] == 0 else f"errno {c['errno']} ({errno_name(c['errno'])})"
            lines.append(f"call #{c['idx']}: {st}, kcov PCs {c['cover']}{c['flags']}")
        if n_program_calls is not None:
            done = {c["idx"] for c in self.calls}
            missing = [i for i in range(n_program_calls) if i not in done]
            if missing:
                lines.append(f"calls not executed / no result: {missing}")
        if self.timeout:
            lines.append("EXECUTION TIMED OUT (program hung or took too long)")
        if self.kernel_warnings:
            lines.append("KERNEL REPORTED: " + " | ".join(self.kernel_warnings[:5]))
        return "\n".join(lines) if lines else "no per-call results were reported"

    def to_json(self) -> dict:
        d = self.__dict__.copy()
        d["cover"] = {k: len(v) for k, v in self.cover.items()}  # PCs are large; keep counts
        return d


_ERRNO = {1: "EPERM", 2: "ENOENT", 3: "ESRCH", 4: "EINTR", 5: "EIO", 6: "ENXIO", 7: "E2BIG", 9: "EBADF",
          11: "EAGAIN", 12: "ENOMEM", 13: "EACCES", 14: "EFAULT", 16: "EBUSY", 17: "EEXIST", 19: "ENODEV",
          20: "ENOTDIR", 21: "EISDIR", 22: "EINVAL", 24: "EMFILE", 25: "ENOTTY", 28: "ENOSPC", 32: "EPIPE",
          34: "ERANGE", 38: "ENOSYS", 61: "ENODATA", 71: "EPROTO", 75: "EOVERFLOW", 88: "ENOTSOCK",
          90: "EMSGSIZE", 92: "ENOPROTOOPT", 93: "EPROTONOSUPPORT", 95: "EOPNOTSUPP", 97: "EAFNOSUPPORT",
          98: "EADDRINUSE", 99: "EADDRNOTAVAIL", 103: "ECONNABORTED", 104: "ECONNRESET", 106: "EISCONN",
          107: "ENOTCONN", 110: "ETIMEDOUT", 111: "ECONNREFUSED", 115: "EINPROGRESS"}


def errno_name(e: int) -> str:
    return _ERRNO.get(e, "?")


def count_program_calls(program: str) -> int:
    n = 0
    for ln in program.splitlines():
        s = ln.strip()
        if s and not s.startswith("#"):
            n += 1
    return n


REMOTE_SCRIPT = r"""
set -u
D={rdir}/run_{rid}
rm -rf "$D"; mkdir -p "$D"; cd "$D"
echo '{prog_b64}' | base64 -d > prog.syz
BT=0
if [ -n '{bt_b64}' ]; then BT=1; fi
dmesg -c >/dev/null 2>&1 || dmesg -C >/dev/null 2>&1 || true
BTD={rdir}/bt_{bt_hash}
if [ $BT = 1 ]; then
  # One long-lived bpftrace per probe script (attach cost is paid once per task, not per execution).
  if ! {{ [ -f $BTD/pid ] && kill -0 "$(cat $BTD/pid)" 2>/dev/null; }}; then
    for p in {rdir}/bt_*/pid; do [ -f "$p" ] && kill -KILL "$(cat "$p")" 2>/dev/null; rm -f "$p"; done
    mkdir -p $BTD
    echo '{bt_b64}' | base64 -d > $BTD/probe.bt
    : > $BTD/out; : > $BTD/err
    setsid nohup {bpftrace} {bt_args} $BTD/probe.bt > $BTD/out 2> $BTD/err < /dev/null &
    echo $! > $BTD/pid
    for i in $(seq 1 $(({attach_timeout}*5))); do
      grep -q {ready} $BTD/out 2>/dev/null && break
      kill -0 "$(cat $BTD/pid)" 2>/dev/null || break
      sleep 0.2
    done
  fi
  grep -q {ready} $BTD/out 2>/dev/null && kill -0 "$(cat $BTD/pid)" 2>/dev/null && echo "@@IFZ PROBE_READY"
  OFF=$(stat -c %s $BTD/out)
fi
timeout -s KILL {timeout} {execprog} -executor={executor} -coverfile="$D/cov" {args} prog.syz > ep.out 2> ep.err
echo "@@IFZ RC $?"
[ $BT = 1 ] && sleep 0.5
echo "@@IFZ EPOUT"; tail -c 40000 ep.out
echo "@@IFZ EPERR"; tail -c 40000 ep.err
echo "@@IFZ BTOUT"; [ $BT = 1 ] && tail -c +$((OFF+1)) $BTD/out | grep '^IFZ|' | head -n 4000
echo "@@IFZ BTERR"; [ $BT = 1 ] && tail -c 3000 $BTD/err
echo "@@IFZ DMESG"; dmesg 2>/dev/null | grep -E -m 30 'BUG:|WARNING:|KASAN:|UBSAN:|KMSAN:|general protection|Kernel panic|Oops|kernel BUG|INFO: task' || true
for f in cov_prog*; do [ -f "$f" ] && {{ echo "@@IFZ COV $f"; cat "$f"; }}; done
echo "@@IFZ END"
cd /; rm -rf "$D"
"""



def decode_ssh_output(data: bytes | str | None) -> str:
    """Decode a guest/SSH byte stream without aborting on invalid UTF-8.

    Kernel, bpftrace, and syz-execprog output can contain non-UTF-8 bytes
    (for example 0x91). Replacing them keeps the surrounding text, including
    @@IFZ markers, usable.
    """
    if data is None:
        return ""
    if isinstance(data, str):
        return data
    return data.decode("utf-8", errors="replace")


class SSHExecutor:
    def __init__(self, inst: VMInstance, vmcfg: VMConfig, index: int):
        self.inst = inst
        self.cfg = vmcfg
        self.index = index
        self.name = inst.name or f"vm{index}"

    def _ssh(self) -> list[str]:
        cmd = ["ssh", *self.cfg.ssh_options, "-p", str(self.inst.port)]
        if self.inst.key:
            cmd += ["-i", self.inst.key]
        return cmd + [f"{self.inst.user}@{self.inst.host}"]

    def alive(self, timeout: int = 15) -> bool:
        try:
            p = subprocess.run(self._ssh() + ["true"], capture_output=True, timeout=timeout)
            return p.returncode == 0
        except subprocess.TimeoutExpired:
            return False

    def shell(self, command: str, timeout: int = 60) -> subprocess.CompletedProcess:
        p = subprocess.run(self._ssh() + [command], capture_output=True, timeout=timeout)
        return subprocess.CompletedProcess(
            p.args, p.returncode, decode_ssh_output(p.stdout), decode_ssh_output(p.stderr))

    def restart(self) -> bool:
        if self.cfg.restart_cmd:
            cmd = self.cfg.restart_cmd.format(index=self.index, name=self.name, port=self.inst.port)
            subprocess.run(cmd, shell=True, timeout=300)
        deadline = time.time() + self.cfg.boot_wait
        while time.time() < deadline:
            if self.alive():
                return True
            time.sleep(5)
        return False

    def execute(self, program: str, bt_script: str = "") -> ExecResult:
        res = ExecResult(vm=self.name)
        script = REMOTE_SCRIPT.format(
            rdir=self.cfg.remote_dir, rid=uuid.uuid4().hex[:12],
            prog_b64=base64.b64encode(program.encode()).decode(),
            bt_b64=base64.b64encode(bt_script.encode()).decode() if bt_script else "",
            bt_hash=hashlib.sha1(bt_script.encode()).hexdigest()[:10],
            bpftrace=self.cfg.bpftrace, bt_args=" ".join(shlex.quote(a) for a in self.cfg.bpftrace_args),
            attach_timeout=self.cfg.probe_attach_timeout, ready=READY,
            timeout=self.cfg.exec_timeout, execprog=self.cfg.execprog, executor=self.cfg.executor,
            args=" ".join(shlex.quote(a) for a in self.cfg.execprog_args))
        t0 = time.time()
        try:
            p = subprocess.run(self._ssh() + [self.cfg.remote_shell, "-s"], input=script.encode(),
                               capture_output=True,
                               timeout=self.cfg.exec_timeout + self.cfg.probe_attach_timeout + 90)
        except subprocess.TimeoutExpired:
            res.vm_error = "ssh timed out (VM hung?)"
            res.duration = time.time() - t0
            return res
        res.duration = time.time() - t0
        out = decode_ssh_output(p.stdout)
        # stderr may also be non-UTF-8; decode it before interpolating into vm_error.
        err = decode_ssh_output(p.stderr)
        if "@@IFZ END" not in out:
            res.vm_error = f"ssh rc={p.returncode}: {(err or out)[-1500:]}"
        parse_remote_output(out, res)
        finalize_exec_result(res, program)
        return res


def finalize_exec_result(res: ExecResult, program: str = "") -> ExecResult:
    """Decide whether an execution is usable as a method observation.

    Process exit code 0 is not proof the test program ran. A program that
    contains syscall lines (for example getpid()) must produce per-call
    records, otherwise the result is not ok even when syz-execprog exited 0.
    """
    n_calls = count_program_calls(program) if program else 0
    if res.parse_error or res.vm_error:
        res.ok = False
        return res
    if n_calls > 0:
        res.ok = bool(res.calls)
        return res
    res.ok = bool(res.calls) or res.returncode == 0
    return res


def parse_remote_output(out: str, res: ExecResult) -> None:
    sections: dict[str, list[str]] = {}
    cur = None
    for line in out.splitlines():
        if line.startswith("@@IFZ "):
            tag = line[6:].strip()
            if tag.startswith("RC "):
                try:
                    res.returncode = int(tag[3:])
                except ValueError:
                    pass
                continue
            if tag == "PROBE_READY":
                res.probe_ready = True
                continue
            cur = tag
            sections.setdefault(cur, [])
            continue
        if cur is not None:
            sections[cur].append(line)
    ep_out = "\n".join(sections.get("EPOUT", []))
    ep_err = "\n".join(sections.get("EPERR", []))
    res.stdout_tail, res.stderr_tail = ep_out[-4000:], ep_err[-4000:]
    both = ep_out + "\n" + ep_err
    for m in _CALL_RE.finditer(both):
        res.calls.append({"idx": int(m.group(1)), "errno": int(m.group(4)), "cover": int(m.group(3)),
                          "flags": m.group(5).rstrip()})
    # de-duplicate (log may print twice) keeping the first occurrence
    seen, uniq = set(), []
    for c in res.calls:
        if c["idx"] not in seen:
            seen.add(c["idx"])
            uniq.append(c)
    res.calls = sorted(uniq, key=lambda c: c["idx"])
    for tag, lines in sections.items():
        if tag.startswith("COV "):
            name = tag[4:].strip()               # cov_prog1.3 / cov_prog1.extra
            key = name.rsplit(".", 1)[-1]
            pcs = []
            for ln in lines:
                ln = ln.strip()
                if ln.startswith("0x"):
                    try:
                        pcs.append(int(ln, 16))
                    except ValueError:
                        pass
            res.cover[key] = pcs
    res.probe_text = "\n".join(sections.get("BTOUT", []))
    bt_err = "\n".join(sections.get("BTERR", [])).strip()
    if bt_err and not res.probe_ready:
        res.probe_error = bt_err[-1500:]
    res.kernel_warnings = [ln.strip() for ln in sections.get("DMESG", []) if _WARN_RE.search(ln)][:30]
    if res.returncode == 137:
        res.timeout = True
    if res.returncode not in (0, None) and not res.calls and not res.timeout:
        low = both.lower()
        if any(h in low for h in _PARSE_ERR_HINTS):
            res.parse_error = _first_error(both)
    res.ok = not res.parse_error and not res.vm_error and (bool(res.calls) or res.returncode == 0)


def _first_error(text: str) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    for i, ln in enumerate(lines):
        if "parse" in ln.lower() or "unknown" in ln.lower() or "failed" in ln.lower():
            return "\n".join(lines[i:i + 8])[:2000]
    return "\n".join(lines[-8:])[:2000]


class VMPool:
    """Fixed set of executors per arm; a task leases one VM for its whole duration."""

    def __init__(self, executors_by_arm: dict[str, list]):
        self.queues: dict[str, queue.Queue] = {}
        for arm, exes in executors_by_arm.items():
            q: queue.Queue = queue.Queue()
            for e in exes:
                q.put(e)
            self.queues[arm] = q
        self.by_arm = executors_by_arm

    def lease(self, arm: str):
        return self.queues[arm].get()

    def release(self, arm: str, ex) -> None:
        self.queues[arm].put(ex)


def make_executor(cfg, i: int):
    if cfg.vm.backend == "qemu":
        return QemuExecutor(i, cfg.vm)
    if cfg.vm.backend != "ssh":
        raise SystemExit(f"unknown vm.backend '{cfg.vm.backend}' (ssh | qemu)")
    return SSHExecutor(cfg.vm.instances[i], cfg.vm, i)


def vm_indices(cfg) -> list[int]:
    return list(range(cfg.vm.count if cfg.vm.backend == "qemu" else len(cfg.vm.instances)))


def make_pool(cfg, arms: list[str]) -> VMPool:
    by_arm = {}
    for arm in arms:
        idxs = cfg.vm.arm_vms.get(arm)
        if not idxs:
            raise SystemExit(f"vm.arm_vms has no VMs for arm '{arm}'")
        by_arm[arm] = [make_executor(cfg, i) for i in idxs]
    return VMPool(by_arm)


_QEMU_PROCS: list = []


def _kill_all_qemu():
    for ex in list(_QEMU_PROCS):
        ex.stop()


atexit.register(_kill_all_qemu)


class QemuExecutor(SSHExecutor):
    """Boots its own guest (fresh RAM-only initramfs per boot), provisions tools over ssh, then behaves
    like SSHExecutor. restart() = kill + fresh boot, i.e. a clean guest per task."""

    def __init__(self, index: int, vmcfg: VMConfig):
        q = vmcfg.qemu
        inst = VMInstance(name=f"qvm{index}", host="127.0.0.1", port=q.base_port + index, user="root", key=q.ssh_key)
        super().__init__(inst, vmcfg, index)
        self.q = q
        self.proc: subprocess.Popen | None = None
        self.logdir = os.path.join(q.workdir, f"vm{index}")
        self.boots = 0
        _QEMU_PROCS.append(self)

    def command(self) -> list[str]:
        q = self.q
        accel = ["-enable-kvm", "-cpu", "host"] if q.accel == "kvm" else ["-accel", "tcg", "-cpu", "max"]
        cmd = [q.bin, "-machine", "q35", *accel, "-m", str(q.mem), "-smp", str(q.smp), "-kernel", q.kernel]
        if q.initrd:
            cmd += ["-initrd", q.initrd]
        if q.image:
            cmd += ["-drive", f"file={q.image},format=raw,if=virtio,snapshot=on"]
        cmd += ["-append", q.append, "-display", "none", "-no-reboot",
                "-serial", f"file:{os.path.join(self.logdir, 'console.log')}",
                "-device", f"{q.netdev},netdev=net0",
                "-netdev", f"user,id=net0,restrict=on,hostfwd=tcp:127.0.0.1:{self.inst.port}-:22",
                *q.extra_args]
        return cmd

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                self.proc.kill()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        self.proc = None

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def alive(self, timeout: int = 15) -> bool:
        return self.running() and super().alive(timeout)

    def restart(self) -> bool:
        self.stop()
        os.makedirs(self.logdir, exist_ok=True)
        console = os.path.join(self.logdir, "console.log")
        if os.path.exists(console):
            os.replace(console, os.path.join(self.logdir, f"console.prev{self.boots % 3}.log"))
        if self.q.preflight:
            subprocess.run(["bash", self.q.preflight, os.path.join(self.logdir, "preflight.log")], timeout=60)
        env = {**os.environ, **{k: str(v) for k, v in self.q.env.items()}}
        self.boots += 1
        with open(os.path.join(self.logdir, "qemu.log"), "a") as log:
            self.proc = subprocess.Popen(self.command(), stdout=log, stderr=subprocess.STDOUT, env=env,
                                         start_new_session=True)
        deadline = time.time() + self.cfg.boot_wait
        while time.time() < deadline:
            if not self.running():
                return False
            if SSHExecutor.alive(self, timeout=10):
                return self.provision()
            time.sleep(3)
        self.stop()
        return False

    def provision(self) -> bool:
        for guest_path, host_path in self.q.provision.items():
            try:
                with open(host_path, "rb") as f:
                    p = subprocess.run(self._ssh() + [f"mkdir -p $(dirname {shlex.quote(guest_path)}) && "
                                                      f"cat > {shlex.quote(guest_path)} && chmod +x {shlex.quote(guest_path)}"],
                                       stdin=f, capture_output=True, timeout=300)
            except (OSError, subprocess.TimeoutExpired) as e:
                print(f"[{self.name}] provisioning {guest_path} failed: {e}")
                return False
            if p.returncode != 0:
                print(f"[{self.name}] provisioning {guest_path} failed: {p.stderr.decode(errors='replace')[-300:]}")
                return False
        return True

    def console_tail(self, n: int = 3000) -> str:
        try:
            with open(os.path.join(self.logdir, "console.log"), errors="replace") as f:
                return f.read()[-n:]
        except OSError:
            return ""

    def execute(self, program: str, bt_script: str = "") -> ExecResult:
        if not self.running() and not self.restart():
            return ExecResult(vm=self.name, vm_error="guest failed to boot: " + self.console_tail(800))
        res = super().execute(program, bt_script)
        if res.vm_error and not self.running():
            res.vm_error += "\n[guest died] console tail:\n" + self.console_tail(1500)
        return res


class FakeExecutor:
    """Deterministic stand-in for dry runs: 'reaches' the target if the program contains `magic`."""

    def __init__(self, name: str, target_pc: int = 0xffffffff81000123, magic: str = "listen("):
        self.name = name
        self.index = 0
        self.target_pc = target_pc
        self.magic = magic
        self._lock = threading.Lock()

    def alive(self) -> bool:
        return True

    def restart(self) -> bool:
        return True

    def execute(self, program: str, bt_script: str = "") -> ExecResult:
        res = ExecResult(vm=self.name, ok=True, returncode=0, duration=0.01)
        if "BAD" in program:
            res.ok, res.returncode = False, 1
            res.parse_error = "failed to parse program: unknown syscall BAD"
            return res
        n = count_program_calls(program)
        hit = self.magic in program
        for i in range(n):
            res.calls.append({"idx": i, "errno": 0, "cover": 10, "flags": ""})
            res.cover[str(i)] = [0xffffffff81000001 + i] + ([self.target_pc] if hit and i == n - 1 else [])
        if bt_script and hit:
            res.probe_ready = True
            res.probe_text = "IFZ|goal|10\n" if "backlog" in program else "IFZ|goal|7\n"
        elif bt_script:
            res.probe_ready = True
        return res
