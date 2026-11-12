"""Reusable semantic-to-assembly rules for the supported v1 seed families."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any


@dataclass(frozen=True)
class TemplateSpec:
    family: str
    field_ref: str
    operations: tuple[str, ...]
    target_functions: tuple[str, ...]
    control_token: str
    control_source: str
    writer_functions: tuple[str, ...]
    prefix: tuple[str, ...]
    probe: str
    signal_function: str
    object_bindings: tuple[dict[str, str], ...]


TEMPLATES = (
    TemplateSpec(
        family="fixed_file",
        field_ref="io_ring_ctx.nr_user_files",
        operations=("READ",),
        target_functions=("io_file_get_fixed",),
        control_token="sqe->fd",
        control_source="io_uring_enter",
        writer_functions=("io_sqe_files_register",),
        prefix=(
            "openat",
            "io_uring_setup",
            "io_uring_register$IORING_REGISTER_FILES",
            "syz_io_uring_submit",
            "io_uring_enter",
        ),
        probe="syz_io_uring_submit",
        # READ on a regular file is punted to io-wq on the calibration kernel;
        # io_issue_sqe remains on the foreground KCOV path and exposes the
        # fixed-file boundary after using the /dev/null probe profile.
        signal_function="io_issue_sqe",
        object_bindings=(
            {"name": "ctx", "producer": "io_uring_setup", "handle": "r0"},
            {"name": "file", "producer": "openat", "handle": "r3"},
        ),
    ),
    TemplateSpec(
        family="fixed_buffer",
        field_ref="io_ring_ctx.nr_user_bufs",
        operations=("READ_FIXED",),
        target_functions=("io_prep_rw",),
        control_token="sqe->buf_index",
        control_source="io_uring_enter",
        writer_functions=("io_sqe_buffers_register", "io_register_buffers"),
        prefix=(
            "openat",
            "io_uring_setup",
            "io_uring_register$IORING_REGISTER_BUFFERS",
            "syz_io_uring_submit",
            "io_uring_enter",
        ),
        probe="syz_io_uring_submit",
        signal_function="io_prep_rw",
        object_bindings=(
            {"name": "ctx", "producer": "io_uring_setup", "handle": "r0"},
            {"name": "file", "producer": "openat", "handle": "r3"},
        ),
    ),
    TemplateSpec(
        family="scalar_iovec_len",
        field_ref="iovec.iov_len",
        operations=(),
        target_functions=(),
        control_token="iovec.iov_len",
        control_source="io_uring_register$IORING_REGISTER_BUFFERS",
        writer_functions=("__io_register_rsrc_update", "io_copy_iov"),
        prefix=(
            "openat",
            "io_uring_setup",
            "io_uring_register$IORING_REGISTER_BUFFERS",
            "io_uring_enter",
        ),
        probe="io_uring_register$IORING_REGISTER_BUFFERS",
        signal_function="io_copy_iov",
        object_bindings=(
            {"name": "ctx", "producer": "io_uring_setup", "handle": "r0"},
        ),
    ),
    TemplateSpec(
        family="registration_count",
        field_ref="io_rsrc_data.nr",
        operations=(),
        target_functions=(),
        control_token="nr_args",
        control_source="io_uring_register",
        writer_functions=("io_rsrc_data_alloc",),
        prefix=(
            "openat",
            "io_uring_setup",
            "io_uring_register$IORING_REGISTER_BUFFERS",
            "io_uring_register$IORING_UNREGISTER_BUFFERS",
        ),
        probe="io_uring_register$IORING_UNREGISTER_BUFFERS",
        signal_function="io_rsrc_data_free",
        object_bindings=(
            {"name": "ctx", "producer": "io_uring_setup", "handle": "r0"},
        ),
    ),
)


def candidate_relation(candidate: dict[str, Any]) -> str:
    """Extract the direction while accepting both old and semantic inputs."""
    raw = candidate.get("relation")
    if raw is None:
        raw = (candidate.get("param_align") or {}).get("relation", "<")
    text = str(raw).strip().lower()
    match = re.search(r"(>=|<=|==|!=|<|>)", text)
    if match is None:
        raise ValueError("unsupported_relation")
    operator = match.group(1)
    if candidate.get("gate_family") in {"scalar_iovec_len", "registration_count"}:
        if operator in {"<", "<=", ">", ">=", "==", "!="}:
            return operator
        raise ValueError("unsupported_relation")
    if operator in {"<", ">="}:
        return operator
    raise ValueError("unsupported_relation")


def resolve_template(candidate: dict[str, Any]) -> tuple[TemplateSpec, str]:
    field_ref = candidate.get("field_ref")
    family = candidate.get("gate_family")
    operation = candidate.get("operation")
    target_function = candidate.get("target_function")
    try:
        relation = candidate_relation(candidate)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc

    matches = []
    for spec in TEMPLATES:
        if family and family != spec.family:
            continue
        if field_ref and field_ref != spec.field_ref:
            continue
        if operation and spec.operations and operation not in spec.operations:
            continue
        if target_function and spec.target_functions and target_function not in spec.target_functions:
            continue
        matches.append(spec)
    if len(matches) != 1:
        raise ValueError("unsupported_template_candidate")
    return matches[0], relation
