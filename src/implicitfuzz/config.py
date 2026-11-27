"""Experiment configuration (YAML) with defaults.

Every knob that must be identical across arms (model, budgets, tool limits)
lives here so that a single file documents the controlled conditions.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

import yaml

ARMS_OWN = ("ft", "st")          # arms executed by this framework
ARM_SEEDGEN = "seedgen"          # upstream syzkaller seedgen (external baseline)


@dataclass
class LLMConfig:
    # OpenAI-compatible endpoint. Default: DeepSeek (also used for SeedGen via `-provider openai`).
    base_url: str = "https://api.deepseek.com"
    api_key_env: str = "DEEPSEEK_API_KEY"
    model: str = "deepseek-v4-pro"
    temperature: float | None = None       # None = provider default
    max_output_tokens: int = 8192
    request_timeout: int = 600
    max_retries: int = 8
    concurrency: int = 6                   # parallel in-flight LLM requests (all workers)
    extra_body: dict = field(default_factory=dict)  # e.g. {"reasoning_effort": "medium"}
    # Post-hoc analysis judges. Empty -> same endpoint/key/model as above. Using another vendor's model
    # avoids self-preference bias (the judged handoffs were written by `model`).
    judge_model: str = ""
    judge_base_url: str = ""
    judge_api_key_env: str = ""


@dataclass
class BudgetConfig:
    # Per (arm, target, rep) task. The extraction cost is charged to BOTH own arms.
    tokens_per_task: int = 1_000_000
    executions_per_task: int = 60          # VM program executions (parse errors counted separately)
    parse_errors_per_task: int = 80
    wall_seconds_per_task: int = 2700
    handoff_max_tokens: int = 6000         # identical output cap for FT and ST handoff messages
    extractor_max_iterations: int = 60
    generator_max_iterations: int = 150
    tool_output_max_chars: int = 12000
    context_soft_limit_tokens: int = 250_000  # older tool outputs are elided past this


@dataclass
class KernelConfig:
    src: str = ""
    vmlinux: str = ""
    config: str = ""                       # path to .config
    addr2line: str = "addr2line"           # or llvm-addr2line


@dataclass
class SyzkallerConfig:
    dir: str = ""                          # syzkaller checkout (for sys/linux/*.txt and test seeds)


@dataclass
class VMInstance:
    name: str = ""
    host: str = "localhost"
    port: int = 22
    user: str = "root"
    key: str = ""


@dataclass
class QemuConfig:
    """Guests launched by the framework itself (backend: qemu), e.g. the initramfs guest of ImplicitFuzz-dev.

    The guest must run sshd for `ssh_key` (the syz-manager initramfs guest does)."""
    bin: str = "qemu-system-x86_64"        # or the KVM-guarded wrapper used for syz-manager
    env: dict = field(default_factory=dict)  # extra environment for bin (e.g. QEMU_REAL for the wrapper)
    kernel: str = ""                       # bzImage
    initrd: str = ""                       # initramfs.cpio.gz (with sshd)
    image: str = ""                        # optional disk image (instead of / in addition to initrd)
    append: str = "console=ttyS0 nokaslr"
    mem: int = 4096
    smp: int = 2
    accel: str = "kvm"                     # kvm | tcg
    netdev: str = "e1000"
    extra_args: list[str] = field(default_factory=list)
    base_port: int = 10021                 # ssh port of guest i = base_port + i
    ssh_key: str = ""
    preflight: str = ""                    # optional script run before each launch (e.g. kvm-preflight.sh)
    workdir: str = "/tmp/ifz-qemu"         # console logs
    # Host files copied into each freshly booted guest (guest path -> host path), e.g.
    # {"/root/syz-execprog": ".../bin/linux_amd64/syz-execprog", "/root/syz-executor": ..., "/root/bpftrace": ...}
    provision: dict = field(default_factory=dict)


@dataclass
class VMConfig:
    backend: str = "ssh"                   # ssh: pre-started VMs in `instances`; qemu: launched per `qemu`
    count: int = 0                         # qemu backend: number of guests (indices 0..count-1)
    qemu: QemuConfig = field(default_factory=QemuConfig)
    remote_shell: str = "sh"               # shell that runs the per-execution script in the guest
    instances: list[VMInstance] = field(default_factory=list)
    # arm -> list of instance indices reserved for that arm
    arm_vms: dict[str, list[int]] = field(default_factory=dict)
    ssh_options: list[str] = field(default_factory=lambda: [
        "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
        "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=5",
        "-o", "ServerAliveCountMax=3", "-o", "BatchMode=yes",
    ])
    remote_dir: str = "/root/ifz"
    execprog: str = "/root/syz-execprog"
    executor: str = "/root/syz-executor"
    bpftrace: str = "bpftrace"
    # line-buffered output so events are on disk even if bpftrace is killed
    bpftrace_args: list[str] = field(default_factory=lambda: ["-B", "line"])
    execprog_args: list[str] = field(default_factory=lambda: [
        "-sandbox=none", "-procs=1", "-repeat=1", "-threaded=false", "-dedupcover", "-vv=1",
    ])
    exec_timeout: int = 90                 # seconds per program execution
    probe_attach_timeout: int = 30
    restart_cmd: str = ""                  # e.g. "bash scripts/restart_vm.sh {index}"
    restart_between_tasks: bool = True
    boot_wait: int = 180                   # seconds to wait for ssh after restart


@dataclass
class SeedGenConfig:
    syz_aflow: str = ""                    # path to built syz-aflow binary
    syz_env: str = ""                      # optional: path to tools/syz-env wrapper ("" = run directly)
    base_input: str = ""                   # JSON with KernelRepo/KernelCommit/KernelConfig/Image/VM/...
    shared_workdir: str = ""               # existing workdir whose cache already holds the kernel build
    parallel: int = 2
    token_limit: int = 0                   # 0 -> budget.tokens_per_task
    model: str = ""                        # "" -> llm.model
    provider: str = "openai"               # needs patches/syzkaller-d305-openai-provider.patch (DeepSeek)
    env: dict = field(default_factory=dict)  # extra env for syz-aflow, e.g. {"SYZ_AFLOW_SSHKEY": "..."}
    extra_args: list[str] = field(default_factory=list)


@dataclass
class ExperimentConfig:
    name: str = "exp"
    out_dir: str = "runs/exp"
    targets: str = "targets/targets.yaml"
    arms: list[str] = field(default_factory=lambda: list(ARMS_OWN))
    reps: int = 3
    # Whether the verifier sees raw values recorded by the target's goal probe.
    # Same for both arms; see docs/EXPERIMENT.md (threats to validity).
    expose_goal_probe_to_verifier: bool = True
    reverify_runs: int = 3
    extraction_parallel: int = 6


@dataclass
class Config:
    experiment: ExperimentConfig = field(default_factory=ExperimentConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    budget: BudgetConfig = field(default_factory=BudgetConfig)
    kernel: KernelConfig = field(default_factory=KernelConfig)
    syzkaller: SyzkallerConfig = field(default_factory=SyzkallerConfig)
    vm: VMConfig = field(default_factory=VMConfig)
    seedgen: SeedGenConfig = field(default_factory=SeedGenConfig)
    path: str = ""

    @property
    def out(self) -> Path:
        return Path(self.experiment.out_dir)

    def api_key(self) -> str:
        return os.environ.get(self.llm.api_key_env, "")


def _build(cls, data: Any):
    if not is_dataclass(cls):
        return data
    if data is None:
        return cls()
    if not isinstance(data, dict):
        raise ValueError(f"expected mapping for {cls.__name__}, got {type(data).__name__}")
    kwargs = {}
    known = {f.name: f for f in fields(cls)}
    for key, value in data.items():
        if key not in known:
            raise ValueError(f"unknown config key '{key}' in section {cls.__name__}")
        f = known[key]
        if key == "instances":
            kwargs[key] = [_build(VMInstance, v) for v in value]
        elif isinstance(f.type, str) and f.type in _SECTIONS:
            kwargs[key] = _build(_SECTIONS[f.type], value)
        else:
            kwargs[key] = value
    return cls(**kwargs)


_SECTIONS = {
    "ExperimentConfig": ExperimentConfig, "LLMConfig": LLMConfig, "BudgetConfig": BudgetConfig,
    "KernelConfig": KernelConfig, "SyzkallerConfig": SyzkallerConfig, "VMConfig": VMConfig,
    "SeedGenConfig": SeedGenConfig, "QemuConfig": QemuConfig,
}


def load_config(path: str) -> Config:
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    cfg = _build(Config, raw)
    cfg.path = str(path)
    for arm in cfg.experiment.arms:
        if arm not in ARMS_OWN:
            raise ValueError(f"experiment.arms may only contain {ARMS_OWN}; seedgen runs via `ifz seedgen`")
    return cfg
