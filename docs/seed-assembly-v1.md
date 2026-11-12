# Fact-Driven Seed Assembly v1

第一版种子装配将事实库作为准入条件和审计来源，不让大模型直接决定完整 syscall 序列。

## Pipeline

```text
candidate
  -> template registry (field + operation + relation)
  -> gate_prior_write_candidate
  -> source access_fact write re-check
  -> derived control path
  -> SeedPlan
  -> positive/negative renderer
  -> preflight
  -> syz-executor/KCOV
```

## SeedPlan

`SeedPlan` 位于 `src/implicitfuzz/feedback/seed_plan.py`，记录：

- 目标字段和模板族；
- prior-write 函数；
- 固定 syscall 前缀和 probe；
- 满足/违反谓词的参数或状态；
- `prior_write`、`control_path` 等 evidence refs；
- 声明的单一反事实扰动。

## CLI

服务器上已有合并事实库时，可以运行：

```bash
python3 scripts/build_seed_plan.py \
  --db /tmp/reverse_lookup_smoke.db \
  --candidate src/implicitfuzz/feedback/candidates/ff_fact_real.json
```

候选只需要提供目标字段、关系、操作和目标函数，例如：

```json
{
  "field_ref": "io_ring_ctx.nr_user_files",
  "relation": "fd < nr_user_files",
  "operation": "READ",
  "target_function": "io_file_get_fixed"
}
```

`TemplateRegistry` 自动派生模板族、writer、控制 token、syscall 前缀、正负参数和 evidence refs。成功时输出包含 `plan`、`plan_preflight`、`assembly_preflight` 和 `assembly` 四个部分；缺少写入证据或无法匹配模板时返回非零状态，并不会执行程序。

## v1 范围和限制

- 支持 `fixed_file` 和 `fixed_buffer`；
- `fixed_file` 使用固定文件注册前缀，正负例只改变 `sqe->fd`；
- `fixed_buffer` 使用 register 与 register+unregister 反事实；
- 用户控制路径在 v1 中由可复用模板规则派生，不再由每个候选手工填写；
- 模板规则目前覆盖 `fixed_file` 和 `fixed_buffer` 两个动作族，后续新增动作族时扩展注册表；
- 事实库中的 prior-write 目前按字段 key 和可选 writer 函数筛选，尚未实现通用的带资源绑定的 A* 搜索；
- syzlang 不可渲染的计划保持为不可执行状态，不强行生成程序。
