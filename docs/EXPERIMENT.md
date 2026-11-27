# 多 Agent 交接方式对照实验：实验方案与运行手册

> 目标：在相同预算下比较 **自由文本交接（FT）** 与 **结构化交接（ST）**，以上游 Google SeedGen 为外部对照，
> 量化交接中遗漏了哪些状态约束、遗漏是否导致有效种子生成失败，并用**补回实验**检验因果关系。
> 论文的立论和贡献写法见 [PAPER_PLAN.md](PAPER_PLAN.md)。

## 1. 研究问题

| RQ | 问题 | 证据 |
|---|---|---|
| RQ1 遗漏 | 同一份研究结论用 FT / ST 交接时，各遗漏了哪些约束？哪些类别最容易丢？ | 相对遗漏（对称参考集）+ 少量目标上的**绝对遗漏**（人工金标准）；按类别统计；控制交接长度 |
| RQ2 效果 | 同样预算下，FT、ST、SeedGen 的有效种子率各是多少？PC 可达和状态满足之间差多少？ | 复核后的有效种子率，配对 McNemar 检验；按目标聚类的 bootstrap 置信区间；成功率随 token 的曲线 |
| RQ3 关联 | 交接里缺了的约束，是否更可能在最终种子中被违反？ | 约束级追溯：P(违反 \| 缺失) 和 P(违反 \| 存在)，Fisher 检验 |
| RQ4 因果 | 把丢失的约束补回去，能不能救回失败的种子？ | **补回实验**：FT 失败任务配对重跑，补回组（ftr）对比原样重跑组（ftx） |

## 2. 实验组

| 组 | 交接① Extractor → Generator/Verifier | 交接② Verifier → Generator | 何时跑 |
|---|---|---|---|
| `ft` | 自然语言笔记 | 自然语言报告 | 主实验 24h |
| `st` | JSON 约束表（`constraints.py`） | 按约束 id 逐条给出的 JSON 判定 | 主实验 24h |
| `seedgen` | 上游 syz-aflow `seed-gen-file-line` | 上游 | 主实验 24h（同时） |
| `ftr` | FT 笔记 + 补回参考集里 FT 缺失的约束 | 自然语言 | 主实验之后（约 4h） |
| `ftx` | FT 笔记原样不变（对照"再跑一次碰运气"） | 自然语言 | 和 ftr 配对、交错进行 |

```
Extractor ──(交接①)──> Generator ──run_program──> VM(syz-execprog + KCOV + bpftrace)
    │                      ▲                              │
    └──────(交接①)──────> Verifier <──── 执行记录 ─────────┘
                           │
                           └──(交接②: 验证报告)──> Generator
```

## 3. 控制变量（保证只有"交接"不同）

| 项 | 处理方式 |
|---|---|
| 研究内容 | **分叉交接**：每个 (target, rep) 只跑一次 Extractor 研究对话，在交接这一步分叉成 JSON 和自由文本两份。两组拿到的知识相同。 |
| 内容要求 | 两种格式的提示词里，"要写哪些内容"的清单完全一样（`prompts.CONTENT_CHECKLIST`），只有格式要求不同。 |
| 交接长度 | 两种格式的输出上限一样（`handoff_max_tokens`）。分析时比较"内容字符数"（JSON 只计字段值，不计键名和标点）：报告长度和遗漏率的相关性，并只在"FT 不短于 ST"的配对里重新比较，排除"ST 只是写得更多"的解释。 |
| 模型 | 三组都用同一个 DeepSeek 模型；SeedGen 通过只做 API 转换的适配器接入（见第 5 节）。 |
| 预算 | 每个任务的 token 上限相同（SeedGen 用 `-token-limit`）；研究对话的 token 两组都全额计入。补回组和重跑组的预算和主实验相同。 |
| 工具 / VM | 工具集相同；每组 2 台 VM，每个任务开始前重启（`-snapshot`）；目标顺序在每组内按 rep 随机打乱。 |
| 判定 | 所有组的最终种子按随机顺序、在同一批 VM 上各**复核** 3 次，判定程序不区分组别。 |
| SeedGen 重复 | 每个 rep 独立的 LLM 缓存，否则 aflow 会原样重放第一次的轨迹；内核构建缓存用软链接共享。 |
| 评判 | 遗漏由评判模型判定，可以配置成**另一家的模型**（`llm.judge_*`），避免自评偏差；再抽样人工核验，报告 kappa。 |

### "有效种子"的定义
复核时**多数次**（≥2/3）满足：目标行被 KCOV 覆盖，**且**目标探针（bpftrace，挂在目标函数上）记录到的字段满足谓词。
同时报告只看 PC 的成功率。SeedGen 只拿到 file:line，所以它"PC 到了、但状态不对"的比例本身就是一个结果。

### 遗漏的定义
- **相对遗漏**（全部目标）：参考集 R = ST 约束 ∪ FT 原子化后的约束，去重得到（对两组对称）。每份交接对 R 逐条判为
  full / partial / absent。论文里要明确写"相对遗漏"，因为 R 不等于真实的完整约束集。
- **绝对遗漏**（3–5 个目标的校准子集）：你在看到结果**之前**，根据源码人工写出这几个目标的真实约束清单
  （`targets/gold/<target>.yaml`），用同样的评判流程比对。这样能回答"相对遗漏会不会低估真实遗漏"。

## 4. 预注册：实验开始前就定下来

把 `targets/PREREGISTRATION.md` 填好再开跑，提交到仓库（带时间戳）。内容包括：目标选取规则、主指标、主要检验、
补回实验的选取规则。这样可以回应审稿人关于"挑目标、挑指标"的质疑。

## 5. 准备工作（ImplicitFuzz-dev 服务器）

### 执行环境：框架自己启动客体（`vm.backend: qemu`）
- 每个客体用**和 syz-manager 相同的 initramfs 客体**（`p1-loop-l0-20261112/guest/initramfs.cpio.gz`，自带 sshd），
  通过 `qemu-kvm-guarded` 启动（每次启动前会跑 `kvm-preflight.sh`）。内核是 6.1 KASAN+KCOV，带 `nokaslr`。
- 客体启动、ssh 连通后，框架把 `syz-execprog`、`syz-executor` 和**静态版 bpftrace** 拷进去（`vm.qemu.provision`）。
  initramfs 只存在内存里，所以每次启动都要拷一遍，大约几秒钟。
- 每个任务开始前重启客体（`restart_between_tasks`），状态干净，作用等同于 `-snapshot`。
- 客体里是 busybox，所以远程脚本按 POSIX sh 写，已经在 dash 上实测过。
- 不再需要 `scripts/vm.sh`（那个脚本只用于 `backend: ssh`，也就是自己事先启动好的 VM）。

**需要你确认的三件事**（`ifz check-env` 都会检查）：
1. `kernel.config` 里开了 `CONFIG_DEBUG_INFO_BTF`、`CONFIG_KPROBES`、`CONFIG_BPF_SYSCALL`、`CONFIG_KCOV`、`CONFIG_DEBUG_INFO`。
   没有 BTF 的话，探针无法把 `arg0` 转换成结构体指针。如果暂时没法重编内核，可以先只用"PC 到达"作为判定
   （目标里不写 `probe`），但论文的"状态目标"会被削弱。
2. `kernel.vmlinux` 必须和客体启动的 bzImage 是**同一次编译**的产物，否则 PC 对不上源码行。
3. 一个**静态链接**的 bpftrace（客体里没有动态库），放到 `vm.qemu.provision` 写的位置。

### 模型：三组都用 DeepSeek
- 自由文本组和结构化组：`llm.base_url: https://api.deepseek.com`，`DEEPSEEK_API_KEY`。
- SeedGen 组：`syz-aflow` 原本只支持 Gemini，`patches/syzkaller-d305-openai-provider.patch` 给它加了一个
  `-provider openai` 后端，只做 API 格式转换，**工作流、提示词和工具都不改**。这个补丁还加了一个可选的环境变量
  `SYZ_AFLOW_SSHKEY`，因为 initramfs 客体只接受 `guest/id_ed25519` 这把密钥。论文里要写明这两处改动。
- 编译（不改动你固定版本的 syzkaller 目录，另开一个 git worktree）：
  ```bash
  SYZ=/home/xujunru/syzkaller-d30566576f/syzkaller bash scripts/build_syz_aflow.sh
  # 输出的 syz-aflow 路径填到 seedgen.syz_aflow
  ```
- DeepSeek 思考模式在多轮工具调用中需要回传 `reasoning_content`，框架和适配器都已经处理。如果接口报错说不接受，
  就给适配器设 `OPENAI_DROP_REASONING=1`（写进 `seedgen.env`）。

### 选目标：从事实库生成草稿（建议保留 15–25 个）
```bash
DEV=/path/to/ImplicitFuzz-dev
ifz facts-targets --facts $DEV/data/facts/io_uring.yaml $DEV/data/facts/file.yaml \
    --states $DEV/data/facts/states.yaml --kernel-src /home/xujunru/linux-6.1 \
    --out targets/targets.draft.yaml --gold-dir targets/gold
```
- 每个有状态事实的操作会生成一个**禁用状态**的草稿（当前事实库共 57 个），按已重放验证的事实数排序，并从
  `states.yaml` 拿到状态含义和字段。对每个要保留的目标：
  1. 把 `line` 从守卫行移到守卫之后**成功路径**的第一行；
  2. 核对 `function`，写探针（`attach`、`record`、`predicate`；字段提示已经写在草稿里）；
  3. 删掉 `disabled: true`，复制到 `targets/targets.yaml`，再用 `ifz probe-test` 跑一个手写种子确认。
- 只依赖 `fd.open` 的操作（close、dup 这类）太简单，建议去掉。io_uring 里依赖注册表、ring 状态或模式参数的操作
  （注册/注销文件和缓冲区、ENABLE_RINGS、READ_FIXED/WRITE_FIXED、enter）最适合当"状态目标"。

### 金标准：草稿也自动生成了
`targets/gold/<id>.yaml` 列出该操作的 requires/forbids 事实，以及能建立每个所需状态的操作，并用 `verified` 标出
已重放验证的那些。**只保留你在源码里确认过的条目**，未验证又没核对的删掉。保留 3–5 个目标的金标准即可。
注意：金标准来自你的事实库，所以论文里要写明它的来源和验证状态。

## 6. 运行步骤

```bash
git clone -b mas-handoff https://github.com/underexist/ImplicitFuzz && cd ImplicitFuzz
/path/to/python3.13 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt && pip install -e .
ifz dry-run                                    # 离线自检：不需要 API key 和 VM

cp configs/experiment.example.yaml configs/experiment.yaml      # 核对所有标了 CHECK 的路径
cp configs/seedgen_base.example.json configs/seedgen_base.json  # 填 KernelCommit
export DEEPSEEK_API_KEY=...
SYZ=/home/xujunru/syzkaller-d30566576f/syzkaller bash scripts/build_syz_aflow.sh

ifz facts-targets ...                          # 见上一节；整理出 targets/targets.yaml 和 targets/gold/
ifz check-env -c configs/experiment.yaml       # 会逐个启动 4 个客体并在第一个上挂一遍所有探针；必须全部 [ok]
ifz probe-test -c configs/experiment.yaml --target <id> --program my_seed.syz

# 冒烟测试（约 1 小时）：复制一份配置为 configs/smoke.yaml，只留 2 个目标、reps: 1、out_dir: runs/smoke；
# SeedGen 也用这 2 个目标单独跑一次，确认适配器和 ssh 密钥都没问题
ifz run -c configs/smoke.yaml --hours 1
ifz seedgen prepare -c configs/smoke.yaml && ifz seedgen run -c configs/smoke.yaml --hours 1 --reps 0

# ① 主实验：两个 tmux 窗口同时开始
ifz seedgen prepare -c configs/experiment.yaml
tmux new -s ifz 'ifz run         -c configs/experiment.yaml --hours 24 2>&1 | tee run.log'
tmux new -s sg  'ifz seedgen run -c configs/experiment.yaml --hours 24 2>&1 | tee sg.log'
ifz status -c configs/experiment.yaml

# ② 收集、复核、遗漏分析（约 2–3 小时）
ifz seedgen collect -c configs/experiment.yaml
ifz reverify -c configs/experiment.yaml
ifz analyze  -c configs/experiment.yaml --audit      # 同时导出 analysis/audit_sample.csv

# ③ 补回实验（约 4 小时，4 个客体）：从失败的 FT 任务里选 12 个，ftr/ftx 配对交错进行
ifz repair select -c configs/experiment.yaml --max 12
ifz repair run    -c configs/experiment.yaml --vms 0,1,2,3
ifz reverify      -c configs/experiment.yaml          # 只会复核新增的 ftr/ftx 种子

# ④ 人工核验：在等待 ③ 的时候填写 audit_sample.csv 的 human 列（full/partial/absent），然后
ifz analyze -c configs/experiment.yaml --audit-score runs/cscwd27/analysis/audit_sample.csv
# 评判结果有缓存，重复运行不会重复花钱
```

注意事项：
- `--hours 24` 表示 24 小时后不再启动新任务。任务按 rep 顺序推进，中途停下时各组完成的重复次数仍然对齐。
- `reverify` 和 `repair run` 要占用客体，不要和 `ifz run` 同时跑。
- 内存：同时运行 4 个框架客体加 2 个 SeedGen 客体，每个 4 GB，一共约 24 GB。
- SeedGen 的第 1 次重复会自己编一次内核；第 2、3 次重复开始前，会自动共享第 1 次的内核构建缓存（不共享 LLM 缓存）。
- 客体的串口日志在 `/tmp/ifz-qemu/vm<i>/console.log`，内核崩溃时保留最近 3 次启动的日志。

### 回传给我分析
```bash
tar czf results.tgz runs/cscwd27/{results,extraction,reverify,analysis,events,repair,status.jsonl,config_snapshot.json} \
    runs/cscwd27/seedgen/results.json targets/ configs/experiment.yaml
# transcripts/ 和 programs/ 体积大，单独打包；写案例分析时需要它们
```

## 7. 输出与论文中的图表

| 输出 | 论文中的位置 |
|---|---|
| `analysis/REPORT.md` 表 1：有效种子率、PC 成功率、置信区间、McNemar 检验 | 表 1（RQ2） |
| 表 2：按类别的遗漏率、配对检验、长度控制、金标准校准 | 表 2（RQ1） |
| 表 3：P(违反 \| 缺失) 和 P(违反 \| 存在)；按缺失条数分组的有效率 | 表 3（RQ3） |
| 表 4：补回组和重跑组的救回率 | 表 4（RQ4） |
| `fig_success_vs_tokens.pdf`, `fig_omission_by_category.pdf` | 图 2、图 3 |
| 评判可靠性（kappa）、验证器误判率 | 正文里写一句即可 |
| `extraction/`、`programs/` 里的具体交接和执行记录 | 动机例子、交接损耗分类的实例 |

## 8. 时间线（太平洋时间；截稿 11/30 AoE = 太平洋时间 12/1 凌晨 3:59）

| 时间 | 事项 |
|---|---|
| 11/27（周五）下午–晚上 | 选目标、写探针、`probe-test`；写 3–5 个金标准；填预注册；`check-env` 全部通过；1 小时冒烟测试 |
| 11/28（周六）早 → 11/29（周日）早 | 主实验 24h（同时写引言、相关工作和方法） |
| 11/29（周日）白天 | 收集、复核、遗漏分析；补回实验约 4h（同时做人工核验） |
| 11/29（周日）晚 | 回传结果；我出统计和结果初稿，你挑案例 |
| 11/30（周一） | 写结果和讨论、定稿；建议晚上 9 点前提交，留出缓冲 |

## 9. 有效性威胁（论文里要写）
1. **三处交接同时切换**：无法区分交接①和交接②各自的贡献。部分缓解：交接①的遗漏直接测量；交接②的作用用验证器误判率间接反映。
2. **相对遗漏**：参考集来自同一个 Extractor。缓解：少量目标上的金标准校准；执行层面的约束违反分析。
3. **评判模型偏差**：用另一家的模型做评判，并人工核验、报告 kappa。
4. **验证器能看到探针原始值**：两组相同，会抬高绝对成功率，但不影响组间比较。
5. **SeedGen 不对等**：工具链不同，也拿不到状态目标，而且它的提示词是针对 Gemini 调过的，换成 DeepSeek 可能表现变差。只作为"只追求 PC 可达的现有工作流"的外部参照；有条件的话，用 Gemini 跑几个目标的 SeedGen 作为参照。
6. **规模**：目标数量少，只有一个模型和一个内核版本，所以使用精确检验并报告效应量，外推要谨慎。
7. **补回实验的选择**：只选了失败的 FT 任务，存在向均值回归的可能，所以用原样重跑组（ftx）作对照。

## 10. 成本估算
主实验：单任务上限 1M token × 60 任务 × 3 组，最坏约 180M token；补回实验约 24 个任务。实际通常只用掉上限的
30–60%。预算紧就把 `tokens_per_task` 降到 50–60 万（三组同时降）。
