"""Templated pos/neg prog assembly for verified gate families (reuses the
execverify READ FIXED_FILE value-granularity template and the fixed-buffer
state template). Non-family -> None (unsupported). pos = candidate's
claimed-satisfy case, neg = claimed-violate; the relation decides which index
goes where so a mutant (wrong direction) yields opposite-direction evidence."""

from __future__ import annotations

from implicitfuzz.feedback.constraints import ConstraintError, solve_counterfactual
from implicitfuzz.feedback.seed_plan import SeedPlan

TEMPLATE_VERSION = "1.0"
FAMILIES = {"fixed_file", "fixed_buffer", "scalar_iovec_len", "registration_count"}

_OPEN_FILE = "r3 = openat(0xffffffffffffff9c, &AUTO='./file0\\x00', 0x42, 0x1a4)\n"
# A regular file makes READ requests fall into io-wq on this kernel, so the
# target-side KCOV PCs are not visible to the executor thread.  /dev/null is
# still a real registered file but keeps the probe on the foreground path.
_FIXED_FILE_PROBE_OPEN = "r3 = openat(0xffffffffffffff9c, &AUTO='/dev/null\\x00', 0x2, 0x0)\n"
_RING_SETUP = (
    "r0 = syz_io_uring_setup(0x100, &AUTO={0x0, 0x0, 0x0, 0x0, 0x0, 0x0, 0x0, "
    "\"000000000000000000000000\", [0x0, 0x0, 0x0, 0x0, 0x0, 0x0, 0x0, 0x0, 0x0, 0x0], "
    "[0x0, 0x0, 0x0, 0x0, 0x0, 0x0, 0x0, 0x0, 0x0, 0x0]}, &AUTO=<r1=>0x0, &AUTO=<r2=>0x0)\n"
)
_SETUP = _OPEN_FILE + _RING_SETUP
_ENTER = "io_uring_enter(r0, 0x1, 0x1, 0x1, 0x0, 0x0)\nr9 = syz_io_uring_complete(r1)\n"


def _fixed_file_prog(nfiles: int, fd_index: int, order: list[str] | None = None) -> str:
    files = ", ".join(["r3"] * nfiles)
    fragments = {
        "file": _OPEN_FILE,
        "ring": _RING_SETUP,
        "register": "io_uring_register$IORING_REGISTER_FILES(r0, 0x2, &AUTO=[%s], 0x%x)\n" % (files, nfiles),
        "probe": "syz_io_uring_submit(r1, r2, &AUTO=@IORING_OP_READ=@pass_buffer="
                 "{0x16, 0x1, 0x0, @fd_index=0x%x, 0x0, &AUTO=\"\"/8192, 0x100})\n" % fd_index,
        "enter": _ENTER,
    }
    program = "".join(fragments[node] for node in (order or list(fragments)))
    return program.replace(_OPEN_FILE, _FIXED_FILE_PROBE_OPEN, 1)


def _fixed_buffer_prog(
    register: bool,
    unregister: bool,
    register_count: int = 1,
    order: list[str] | None = None,
) -> str:
    fragments = {"file": _OPEN_FILE, "ring": _RING_SETUP}
    if register:
        buffers = ", ".join(
            ["{&AUTO=&(0x7f0000002000)=\"\"/8192, 0x5000}"] * register_count
        )
        fragments["register"] = (
            "io_uring_register$IORING_REGISTER_BUFFERS(r0, 0x0, "
            "&AUTO=[%s], 0x%x)\n" % (buffers, register_count)
        )
    if unregister:
        fragments["unregister"] = "io_uring_register$IORING_UNREGISTER_BUFFERS(r0, 0x1, 0x0, 0x0)\n"
    fragments["probe"] = (
        "syz_io_uring_submit(r1, r2, &AUTO=@IORING_OP_READ_FIXED="
        "{AUTO, 0x0, 0x3, @fd=r3, 0x0, 0x7f0000002000})\n"
    )
    fragments["enter"] = _ENTER
    default = ["file", "ring", "register"]
    if unregister:
        default.append("unregister")
    default.extend(["probe", "enter"])
    return "".join(
        fragments[node] for node in (order or default) if node in fragments
    )


def _scalar_iovec_len_prog(length: int, order: list[str] | None = None) -> str:
    fragments = {
        "file": _OPEN_FILE,
        "ring": _RING_SETUP,
        "register": (
            "io_uring_register$IORING_REGISTER_BUFFERS(r0, 0x0, "
            "&AUTO=[{&AUTO=&(0x7f0000002000)=\"\"/8192, 0x%x}], 0x1)\n" % length
        ),
        "enter": _ENTER,
    }
    return "".join(fragments[node] for node in (order or list(fragments)))


def _registration_count_prog(
    count: int,
    registration_kind: str = "buffers",
    order: list[str] | None = None,
) -> str:
    if registration_kind not in {"files", "buffers"}:
        raise ValueError("unsupported_registration_kind")
    register_name = "FILES" if registration_kind == "files" else "BUFFERS"
    unregister_name = "FILES" if registration_kind == "files" else "BUFFERS"
    fragments = {"file": _OPEN_FILE, "ring": _RING_SETUP}
    if count:
        if registration_kind == "files":
            values = ", ".join(["r3"] * count)
            payload = "&AUTO=[%s]" % values
        else:
            values = ", ".join(
                ["{&AUTO=&(0x7f0000002000)=\"\"/8192, 0x5000}"] * count
            )
            payload = "&AUTO=[%s]" % values
        fragments["register"] = (
            "io_uring_register$IORING_REGISTER_%s(r0, %s, %s, 0x%x)\n"
            % (register_name, "0x2" if registration_kind == "files" else "0x0", payload, count)
        )
    fragments["unregister"] = (
        "io_uring_register$IORING_UNREGISTER_%s(r0, 0x1, 0x0, 0x0)\n"
        % unregister_name
    )
    default = ["file", "ring"]
    if count:
        default.append("register")
    default.append("unregister")
    return "".join(fragments[node] for node in (order or default) if node in fragments)


def _graph_render_orders(candidate: dict, family: str) -> dict[str, list[str]] | None:
    graph = candidate.get("_action_graph") or {}
    top_k = graph.get("top_k_orders") or []
    if not top_k:
        return None
    order = list(top_k[0])
    required = {
        "fixed_file": {"file", "ring", "register", "probe", "enter"},
        "fixed_buffer": {"file", "ring", "register", "probe", "enter", "unregister"},
        "scalar_iovec_len": {"file", "ring", "register", "enter"},
        "registration_count": {"file", "ring", "register", "unregister"},
    }.get(family)
    if required is None or not required <= set(order):
        return None
    positive = [node for node in order if node in required and node != "unregister"]
    negative = [node for node in order if node in required]
    if family != "fixed_buffer":
        negative = positive
    return {"pos": positive, "neg": negative}


def _assemble_candidate(candidate: dict) -> dict | None:
    fam = candidate.get("gate_family")
    if fam not in FAMILIES:
        return None
    relation = candidate.get("param_align", {}).get("relation", "<")
    if fam == "fixed_file":
        register_count = candidate.get("register_count", 2)
        satisfy_idx = candidate.get("satisfy_index")
        violate_idx = candidate.get("violate_index")
        if satisfy_idx is None or violate_idx is None:
            # Preserve the original legacy pair when no parameter variant is
            # supplied; parameterized plans use the exact boundary instead.
            satisfy_idx, violate_idx = (1, 5) if relation == "<" else (5, 1)
        orders = _graph_render_orders(candidate, fam)
        pos = _fixed_file_prog(register_count, satisfy_idx, orders["pos"] if orders else None)
        neg = _fixed_file_prog(register_count, violate_idx, orders["neg"] if orders else None)
    elif fam == "fixed_buffer":  # register (satisfy) vs register+unregister (violate)
        register_count = candidate.get("register_count", 1)
        sat_reg = (True, False) if relation == "<" else (True, True)
        vio_reg = (True, True) if relation == "<" else (True, False)
        orders = _graph_render_orders(candidate, fam)
        pos = _fixed_buffer_prog(
            register=sat_reg[0], unregister=sat_reg[1], register_count=register_count,
            order=orders["pos"] if orders else None,
        )
        neg = _fixed_buffer_prog(
            register=vio_reg[0], unregister=vio_reg[1], register_count=register_count,
            order=orders["neg"] if orders else None,
        )
    elif fam == "scalar_iovec_len":
        relation = candidate.get("relation", candidate.get("param_align", {}).get("relation", "=="))
        satisfy = candidate.get("satisfy_value")
        violate = candidate.get("violate_value")
        if satisfy is None or violate is None:
            try:
                constraint = solve_counterfactual(
                    fam,
                    relation,
                    bound=candidate.get("predicate_literal", candidate.get("bound")),
                )
            except ConstraintError:
                return None
            satisfy = constraint.positive["iovec.iov_len"]
            violate = constraint.negative["iovec.iov_len"]
        orders = _graph_render_orders(candidate, fam)
        pos = _scalar_iovec_len_prog(int(satisfy), orders["pos"] if orders else None)
        neg = _scalar_iovec_len_prog(int(violate), orders["neg"] if orders else None)
    elif fam == "registration_count":
        relation = candidate.get("relation", candidate.get("param_align", {}).get("relation", "=="))
        satisfy = candidate.get("satisfy_value")
        violate = candidate.get("violate_value")
        if satisfy is None or violate is None:
            try:
                constraint = solve_counterfactual(
                    fam,
                    relation,
                    bound=candidate.get("predicate_literal", candidate.get("bound")),
                )
            except ConstraintError:
                return None
            satisfy = constraint.positive["io_rsrc_data.nr"]
            violate = constraint.negative["io_rsrc_data.nr"]
        registration_kind = candidate.get("registration_kind", "buffers")
        orders = _graph_render_orders(candidate, fam)
        pos = _registration_count_prog(
            int(satisfy), registration_kind, orders["pos"] if orders else None
        )
        neg = _registration_count_prog(
            int(violate), registration_kind, orders["neg"] if orders else None
        )
    return {
        "pos": pos,
        "neg": neg,
        "template_family": fam,
        "template_version": TEMPLATE_VERSION,
        "render_order": orders or {},
    }


def assemble_progs(candidate: dict | SeedPlan) -> dict | None:
    """Render a legacy candidate or an evidence-backed ``SeedPlan``.

    The legacy dictionary interface remains unchanged.  A SeedPlan carries
    provenance through the renderer so execution feedback can be joined back
    to the evidence rows that justified the seed.
    """
    if isinstance(candidate, SeedPlan):
        register_count = candidate.parameter_variant.get(
            "register_count", 2 if candidate.template_family == "fixed_file" else 1
        )
        satisfy_index = candidate.satisfy_values.get("sqe->fd")
        violate_index = candidate.violate_values.get("sqe->fd")
        render_candidate = {
            "gate_family": candidate.template_family,
            "param_align": {"relation": candidate.relation},
            "register_count": register_count,
            "satisfy_index": satisfy_index,
            "violate_index": violate_index,
            "_action_graph": candidate.action_graph,
        }
        if candidate.template_family == "scalar_iovec_len":
            render_candidate.update({
                "relation": candidate.relation,
                "satisfy_value": candidate.satisfy_values.get("iovec.iov_len"),
                "violate_value": candidate.violate_values.get("iovec.iov_len"),
            })
        elif candidate.template_family == "registration_count":
            render_candidate.update({
                "relation": candidate.relation,
                "satisfy_value": candidate.satisfy_values.get("io_rsrc_data.nr"),
                "violate_value": candidate.violate_values.get("io_rsrc_data.nr"),
                "registration_kind": candidate.parameter_variant.get("registration_kind", "buffers"),
            })
        rendered = _assemble_candidate(render_candidate)
        if rendered is None:
            return None
        rendered.update({
            "seed_id": candidate.seed_id,
            "target_field": candidate.target_field,
            "target_function": candidate.target_function,
            "signal_function": candidate.signal_function,
            "evidence_refs": candidate.evidence_refs,
            "perturbation": candidate.perturbation,
            "plan_status": candidate.status,
            "action_graph": candidate.action_graph,
            "constraint": candidate.constraint,
            "semantic_signature": candidate.semantic_signature,
            "execution_contract": candidate.execution_contract,
        })
        return rendered
    return _assemble_candidate(candidate)
