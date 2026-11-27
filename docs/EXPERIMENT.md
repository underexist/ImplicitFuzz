# 多 Agent 交接方式对照实验：运行手册

> 目标：在相同预算下比较 **自由文本交接（FT）** 与 **结构化交接（ST）**，以上游 Google SeedGen 为外部对照，
> 量化两种交接遗漏了哪些状态约束、遗漏是否影响有效种子的生成成功率。

## 1. 实验设计

### 研究问题
- **RQ1（遗漏）**：同一份研究结论分别用 FT/ST 交接时，各遗漏了哪些约束？按约束类别（config / entry / resource /
  object_state / value / ordering / permission / environment / concurrency）分别统计。SeedGen 的可达性分析器回复是
  自由文本，也和同一参考约束集比对。
- **RQ2（效果）**：在同样的 token / 执行次数 / 墙钟预算下，FT、ST、SeedGen 各自生成"有效种子"的比例。
- **RQ3（因果链）**：交接里遗漏的约束，是否更可能在最终种子的执行中被违反？遗漏条数和成功率之间有没有关系？

### 三个 agent 与三处交接
```
Extractor ──(交接①)──> Generator ──run_program──> VM(syz-execprog + KCOV + bpftrace)
    │                      ▲                              │
    └──────(交接①)──────> Verifier <──── 执行记录 ─────────┘
                           │
                           └──(交接②: 验证报告)──> Generator
```
- FT 组：交接①是自然语言笔记，交接②是自然语言报告。
- ST 组：交接①是按 schema 写的 JSON 约束表（`constraints.py`），交接②是按约束 id 逐条给出的 JSON 判定。

### 控制变量（保证只有"交接格式"不同）
| 项 | 处理方式 |
|---|---|
| 研究内容 | **分叉交接**：每个 (target, rep) 只跑一次 Extractor 研究对话，在交接这一步分叉两次，一次要 JSON、一次要自由文本。两组拿到的知识相同。 |
| 内容要求 | FT 和 ST 的交接提示词里，"要写哪些内容"的清单完全一样（`prompts.CONTENT_CHECKLIST`），只有格式要求不同。 |
| 交接长度 | 两个分叉的输出上限都是 `handoff_max_tokens`。 |
| 模型 | 三组都用同一个 Gemini 模型（syz-aflow 只支持 Gemini，所以 FT/ST 走 Gemini 的 OpenAI 兼容接口）。 |
| 预算 | 每个任务的 token 上限相同：FT/ST 由框架强制执行，SeedGen 用 `-token-limit` 设成同样的值。研究对话的 token 两组都全额计入。 |
| 工具 | FT/ST 的工具集合完全一样（内核源码、.config、syzlang 描述和测试种子）。 |
| VM | 每组 2 台 VM，任务开始前重启（`-snapshot` 保证干净磁盘）。目标顺序在每组内按 rep 随机打乱，避免和时段/VM 相关。 |
| 结果判定 | 最后统一**复核**：所有组的最终种子按随机顺序、在同一批 VM 上各重跑 3 次。判定程序不区分组别。 |

### "有效种子"的定义（oracle）
种子在复核中**多数次**（≥2/3）满足：目标行被 KCOV 覆盖 **且** 目标探针（bpftrace，挂在目标函数上）记录到的字段
满足谓词（例如 `state == 10 and qlen > 0`）。同时报告只看 PC 是否到达的成功率，和 SeedGen 自己报告的 Success 对照。
SeedGen 只拿到 file:line，不知道状态目标，所以"PC 到了、但状态不对"的比例本身就是一个结果。

### SeedGen 的 LLM 缓存问题（已处理）
aflow 按请求哈希把 LLM 回复缓存在 `<workdir>/cache/llm`。3 次重复如果共用一个 workdir，第 2、3 次会**原样重放**
第 1 次的轨迹。`ifz seedgen prepare` 给每个 rep 单独建一个 workdir，`cache/` 下除 `llm` 以外的条目（内核
checkout/build）都软链接到你现有的 workdir，所以不用重新编内核。

## 2. 准备工作

### VM 镜像要求
- 内核以 `nokaslr` 启动（否则 KCOV PC 对不上 vmlinux），开启 `CONFIG_KCOV`、`CONFIG_DEBUG_INFO_BTF`、`CONFIG_KPROBES`、
  `CONFIG_BPF_SYSCALL`、`CONFIG_DEBUG_INFO`（host 端 addr2line 要用）。
- 镜像里要有 `/root/syz-execprog`、`/root/syz-executor`、`bpftrace`（版本需要支持 `-B line`；Debian bullseye 自带的
  bpftrace 太旧，建议换成官方静态版）。VM 用 `-snapshot` 启动，所以要**写进镜像**，或者每次开机后跑
  `scripts/push_vm_tools.sh`。
- `scripts/vm.sh` 给了 4 台 VM 的启动、重启脚本（端口 10021–10024）。如果你已有自己的启动方式，改
  `vm.restart_cmd` 即可。

### 选目标（最花时间的一步，建议 15–25 个）
见 `targets/targets.example.yaml` 顶部的说明。要点：
1. 选当前 corpus 没覆盖到的行；
2. 目标是"某个时刻的对象状态"，最好依赖**之前的调用**设置的字段，这正是隐性依赖；
3. 大约 1/3 的目标"PC 好到、状态难到"，这类目标最能拉开 PC 成功率和状态成功率；
4. 每个目标写好以后，用 `ifz probe-test` 跑一个手写种子，确认探针能挂上、取到的值合理。

## 3. 运行步骤

```bash
git clone -b mas-handoff https://github.com/underexist/ImplicitFuzz && cd ImplicitFuzz
python3 -m venv venv && . venv/bin/activate && pip install -r requirements.txt && pip install -e .
ifz dry-run                                   # 离线自检：不需要 API key，也不需要 VM

cp configs/experiment.example.yaml configs/experiment.yaml      # 填路径
cp configs/seedgen_base.example.json configs/seedgen_base.json  # 用你现在跑 syz-aflow 的输入
cp targets/targets.example.yaml targets/targets.yaml            # 写目标
export GEMINI_API_KEY=...  GOOGLE_API_KEY=$GEMINI_API_KEY       # 后者给 syz-aflow 用

bash scripts/vm.sh start-all
ifz check-env -c configs/experiment.yaml       # 必须全部 [ok]；会在 vm0 上把每个目标的探针都挂一次
ifz probe-test -c configs/experiment.yaml --target <id> --program my_seed.syz

# 冒烟测试（约 1 小时）：2 个目标、reps 改成 1、out_dir 改成 runs/smoke，确认整条链路没问题
ifz run -c configs/smoke.yaml --hours 1

# 正式实验：两个 tmux 窗口同时开始
ifz seedgen prepare -c configs/experiment.yaml
tmux new -s ifz  'ifz run     -c configs/experiment.yaml --hours 24 2>&1 | tee run.log'
tmux new -s sg   'ifz seedgen run -c configs/experiment.yaml --hours 24 2>&1 | tee sg.log'
ifz status -c configs/experiment.yaml          # 随时看进度；Ctrl-C 后会等正在跑的任务做完，重跑会续上

# 24h 后
ifz seedgen collect -c configs/experiment.yaml
ifz reverify -c configs/experiment.yaml        # 所有组的最终种子 x3，随机顺序
ifz analyze  -c configs/experiment.yaml --audit
```

`--hours 24` 的意思是 24 小时后不再启动新任务。任务按 rep 顺序推进：先把所有目标的 rep0 跑完，再跑 rep1、rep2。
所以即使中途停下，每组已完成的重复次数也是对齐的。三次重复都在**同一个 24 小时窗口**里完成，不需要跑 3 个 24 小时。

### 回传给我分析
```bash
tar czf results.tgz runs/cscwd27/{results,extraction,reverify,analysis,events,status.jsonl,config_snapshot.json} \
    runs/cscwd27/seedgen/results.json targets/targets.yaml configs/experiment.yaml
# transcripts/ 和 programs/ 体积大，可以单独打包；案例分析需要它们
```

## 4. 输出目录
| 路径 | 内容 |
|---|---|
| `extraction/<target>__rep<k>.json` | 研究对话、ST 交接（JSON）、FT 交接（文本）、各自的 token 数 |
| `results/<arm>__<target>__rep<k>.json` | 每个任务的结果：最终种子、预算使用、每次执行的 oracle 和验证器判定 |
| `programs/*.jsonl`, `transcripts/*.json` | 每次执行的程序、执行记录、验证报告；完整对话 |
| `reverify/*.json` | 复核结果（arm 无关），包含给评判模型用的执行记录 |
| `analysis/REPORT.md`, `summary.json`, `*.csv`, `fig_*.pdf` | 表 1–3、图 |

## 5. 指标与统计
- 有效种子率：按 (target, rep) 配对做精确 McNemar 检验，95% CI 用"按目标聚类"的 bootstrap（同一目标的几次重复之间相关）。
- 遗漏：参考集 R = ST 约束与 FT 原子化约束的去重并集（对两组对称），每份交接对 R 逐条判 full / partial / absent；
  结果按类别分别统计，并做逐条约束的配对 McNemar。SeedGen 的分析器回复也对同一个 R 做判定。
- 因果链：P(最终种子违反该约束 | 交接里缺了它) vs P(违反 | 交接里有)，用 Fisher 检验；再看缺 0 / 1–2 / ≥3 条时的有效率。
- 评判模型的可靠性：`--audit` 每组抽 40 条判定导出 CSV，人工填 `human` 列后报告一致率，论文里要写。

## 6. 有效性威胁（论文要写）
- 验证器能看到目标探针的原始值（两组相同，`expose_goal_probe_to_verifier`）。这会抬高两组的绝对成功率，但不影响两组之间的比较。
- 参考约束集来自同一个 Extractor，不等于真实的完整约束集。缓解办法：人工审一部分；另外报告执行层面违反了哪些约束。
- SeedGen 的工具链（code-fixer、语料检索）和本框架不同，所以它只作为外部参照，主要结论来自 FT 和 ST 之间的对比。
- 评判模型和被评对象用同一个模型，可能有自我偏好。可以把 `judge_model` 换成另一家的模型。

## 7. 成本估算
单个任务上限 1M token × 60 个任务 × 3 组，最坏情况约 180M token；实际通常只用掉上限的 30–60%。
请按你所用 Gemini 模型的价格事先估算；预算紧张就把 `tokens_per_task` 降到 50–60 万。
