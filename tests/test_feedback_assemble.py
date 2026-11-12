from implicitfuzz.feedback.assemble import assemble_progs, TEMPLATE_VERSION
from implicitfuzz.feedback.seed_plan import SeedPlan


def _cand(fam, relation=">"):
    return {"candidate_id": "c", "gate_family": fam, "param_align": {"relation": relation}}


def test_fixed_file_real_relation_satisfy_is_valid_index():
    a = assemble_progs({"gate_family": "fixed_file", "param_align": {"relation": "<"}})
    assert a["template_family"] == "fixed_file" and a["template_version"] == TEMPLATE_VERSION
    # claimed-satisfy (pos) = valid index 1 (< 2 registered); claimed-violate (neg) = OOB 5
    assert "@fd_index=0x1" in a["pos"] and "@fd_index=0x5" in a["neg"]
    assert "IORING_REGISTER_FILES" in a["pos"] and "IORING_REGISTER_FILES" in a["neg"]
    assert '&AUTO=""/8192, 0x100' in a["pos"]


def test_fixed_file_uses_foreground_probe_file_for_execution_signal():
    a = assemble_progs({"gate_family": "fixed_file", "param_align": {"relation": "<"}})
    assert "'/dev/null\\x00'" in a["pos"]


def test_fixed_file_mutant_relation_flips_pos_neg():
    # synthetic negative control: claims fd_index >= nr_args -> pos uses OOB index
    a = assemble_progs({"gate_family": "fixed_file", "param_align": {"relation": ">="}})
    assert "@fd_index=0x5" in a["pos"] and "@fd_index=0x1" in a["neg"]


def test_non_family_is_unsupported():
    assert assemble_progs({"gate_family": "io_kiocb_flags_premise", "param_align": {"relation": "<"}}) is None


def _seed_plan(family="fixed_file"):
    field = "io_ring_ctx.nr_user_files" if family == "fixed_file" else "io_ring_ctx.nr_user_bufs"
    token = "sqe->fd" if family == "fixed_file" else "sqe->buf_index"
    return SeedPlan(
        seed_id="seed-1",
        target_field=field,
        template_family=family,
        relation="<",
        target_function="io_file_get_fixed" if family == "fixed_file" else "io_prep_rw",
        signal_function="io_read" if family == "fixed_file" else "io_prep_rw",
        writer_functions=("writer",),
        prefix=("openat", "io_uring_setup", "register", "submit", "enter"),
        probe="syz_io_uring_submit",
        satisfy_values={token: 1} if family == "fixed_file" else {"state": "registered"},
        violate_values={token: 5} if family == "fixed_file" else {"state": "registered_then_unregistered"},
        object_bindings=(),
        evidence_refs={"prior_write": [1], "control_path": ["io_uring_enter:" + token]},
        perturbation={"kind": "single_param_boundary"},
    )


def test_seed_plan_uses_existing_renderer_and_preserves_provenance():
    a = assemble_progs(_seed_plan())
    assert a["template_family"] == "fixed_file"
    assert a["seed_id"] == "seed-1"
    assert a["evidence_refs"]["prior_write"] == [1]
    assert "@fd_index=0x1" in a["pos"]
    assert "@fd_index=0x5" in a["neg"]


def test_seed_plan_fixed_buffer_uses_state_counterfactual():
    a = assemble_progs(_seed_plan("fixed_buffer"))
    assert a["template_family"] == "fixed_buffer"
    assert "IORING_REGISTER_BUFFERS" in a["pos"]
    assert "IORING_UNREGISTER_BUFFERS" not in a["pos"]
    assert "IORING_UNREGISTER_BUFFERS" in a["neg"]
    assert "@IORING_OP_READ_FIXED={AUTO, 0x0, 0x3, @fd=r3," in a["pos"]


def test_seed_plan_parameter_variant_changes_file_registration_boundary():
    plan = _seed_plan()
    plan = SeedPlan(**{**plan.__dict__, "parameter_variant": {"register_count": 4}})
    plan = SeedPlan(**{**plan.__dict__, "satisfy_values": {"sqe->fd": 3},
                       "violate_values": {"sqe->fd": 4}})
    a = assemble_progs(plan)
    assert "&AUTO=[r3, r3, r3, r3], 0x4" in a["pos"]
    assert "@fd_index=0x3" in a["pos"]
    assert "@fd_index=0x4" in a["neg"]


def test_seed_plan_parameter_variant_changes_buffer_registration_count():
    plan = _seed_plan("fixed_buffer")
    plan = SeedPlan(**{**plan.__dict__, "parameter_variant": {"register_count": 4}})
    a = assemble_progs(plan)
    assert "0x4)" in a["pos"]
    assert "0x4)" in a["neg"]
