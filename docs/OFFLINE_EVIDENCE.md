# 离线证据、目标分层和配对表

在配置指定的已归档运行目录上复算。无评审输入的命令只写 `analysis/evidence_index.json`。带评审输入的命令写 `analysis/evidence_summary.json`，保存实际使用的 review 和目标登记表的规范 JSON SHA-256。再次生成索引不影响正式结果。`REPORT.md` 使用旧整次执行口径。

```bash
ifz analyze -c configs/experiment.yaml --evidence-only
ifz analyze -c configs/experiment.yaml --evidence-reviews review.json --target-strata targets/strata.json
```

**目标登记。** 在看 FT/ST 结果前冻结目标和源码依据。可直接提交独立 JSON，如下所示。未登记的历史目标单列为 unregistered。登记仅用于离线分析。

```json
{"toy": {"pc_implies_state": "no", "basis": "fixture.c:20 在对象的两种状态下都可执行"}}
```

**交接审阅。** 在 review.json 的 constraints 数组内，每行包含 target、rep、constraint、input_hash、correct，以及以下字段。input_hash 取索引的 inputs 表。先写判断，再解盲回填组名。

| 字段 | 记录要求 |
|---|---|
| source | documented 要给出分叉前消息的零基 message 及逐字 quote。not_located 要确认 complete_review 为 true。无法定位或材料不完整时记 unknown。语义等价和正确性由人判断。 |
| ft、st | 各填 full、partial、absent 或 unknown，允许两组都遗漏。 |
| kind、kind_basis | 必要条件填 necessary，可行做法填 recipe，并给出依据。未定或旧版缺字段按 undetermined。 |

**单次执行复核。** 填 replays 数组，index 从零起算，run_hash 取该轮索引。以下为一条 hit 记录的结构。file 为相对运行目录的原始文本证据，行号从 1 起算，sha256 是文件原始字节的 SHA-256。分别定位支持 PC 与状态归属的原始观测；可引用同一行，只要该行确实包含两项证据。审核者须逐条确认该位置对应同一任务、重放轮次、对象、调用和预定时刻。程序核对摘要、引文及一致性，证据内容的语义由评审者负责。

```json
{"arm":"ft","target":"toy","rep":0,"index":0,"run_hash":"索引指纹","label":"hit",
 "evidence":"两处原始记录指向同一对象与调用","at_registered_time":true,
 "pc":{"call_instance":"call-3","object":"A","ref":{"file":"traces/replay0.txt","line":8,"quote":"原始覆盖观测","sha256":"文件摘要"}},
 "state":{"call_instance":"call-3","object":"A","ref":{"file":"traces/replay0.txt","line":11,"quote":"原始状态观测","sha256":"文件摘要"}}}
```

miss 需要 all_candidates_excluded 为 true，以及同格式的 exclusion_ref，说明如何排除所有候选。缺少有效引用、旧版只有手填标识、错误执行或无法归属时记 unknown。仅读取真实存档中已有的记录；重新执行所得证据只能用于它所在的那次执行。

**主比较。** arms 为各组可观测已启动任务。ft_st 按 (target, rep) 匹配双方均已启动的任务，列双方确认成功、仅 ST、仅 FT、双方均未获确认成功及各组未配对数。主终点为获得确认有效种子，故未知、超时、无产出、已启动但未完成仍计入分母；同时检查单组状态分布。报告 ST−FT 配对差、双侧精确 McNemar 检验及按目标重采样的区间（至少两个配对目标）。零对时不计算差值或检验。SeedGen 无逐任务启动记录时单列可恢复分母。pc_reached_replays_by_state 的单位是重放轮次，与任务分母分开。

**反馈前诊断。** 可在 first_candidates 数组审阅每次 FT/ST 任务的首次留档执行，复制索引给出的 program_id 和 run_hash；其余判据及证据字段与单次复核相同。first_vs_final_single_observation 每项为“首次留档执行标签/最终种子首次重放标签”的计数。二者各用一次观测，缺证记 unknown。解析失败或没有进入 Verifier 的尝试不在首次留档执行中。三轮多数票仅用于最终任务主终点。

**补回前冻结。** 从复核后的 FT 失败、约束出处和必要性记录中人工批准最多 12 对。approved.json 是一个数组，每项包含 target、rep、restored，restored 是形如 `[{"text":"经复核的约束原文"}]` 的列表。旧 select 的 candidates.json 仅是参考草案，不能作为审核依据。冻结会核查所选 FT 的新标签和所补每条文本的复核资格，原子发布 repair/frozen.json 并绑定输入指纹。已开始补回的历史记录只做回顾性分析。运行前重新核对归档研究记录和 FT 复核输入。

```bash
ifz repair freeze -c configs/experiment.yaml --plan approved.json --evidence-reviews pre-repair.json
```

补回后复算时将先前人工评审和新增重放评审合在一份 review.json 中。必要条件配对进主表，做法和混合干预分列辅助表。net_gain 是“仅补回成功减仅原样成功”占合格完整配对的比例。incomplete、未获确认成功及事后审核出现分歧分别报告。旧 plan.json 的计算带 historical_unfrozen 标识，不能作为前瞻冻结的证据。
