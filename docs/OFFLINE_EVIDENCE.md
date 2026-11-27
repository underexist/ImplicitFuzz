# 交接与状态证据的离线复算

在已归档的运行目录上执行。第一遍列出复核轮次、分叉前材料的指纹及缺证结果。第二遍带入人工核验记录。两遍均写入配置所指运行目录的 `analysis/evidence_summary.json`。原有 `analysis/REPORT.md` 采用整次执行口径。

```bash
ifz analyze -c configs/experiment.yaml --evidence-only
ifz analyze -c configs/experiment.yaml --evidence-reviews review.json
```

以下是填写格式，示例字符串需换成真实位置、引文和第一遍输出的指纹。索引从 0 起算。来自同一次调用、同一对象的判断须能回查到原始记录；调用名字相同或同一执行内出现过两个信号都不足以填写确认命中。评审时可由资料管理员分配盲号，锁定判断后再回填组别。

```json
{
  "constraints": [{
    "target": "example", "rep": 0, "constraint": "所核对的完整约束文本",
    "correct": true, "source": "documented", "message": 3,
    "quote": "该消息中的原文", "ft": "absent", "st": "full",
    "input_hash": "inputs 表中的指纹"
  }],
  "replays": [{
    "arm": "ft", "target": "example", "rep": 0, "index": 0,
    "run_hash": "replays 表中的指纹", "label": "hit",
    "evidence": "记录名及两处可复查的位置",
    "pc": {"call_instance": "调用实例标识", "object": "对象标识"},
    "state": {"call_instance": "调用实例标识", "object": "对象标识"},
    "at_registered_time": true
  }]
}
```

- `documented` 要求共同对话指定消息含有引文。引文是否蕴含完整约束、约束是否正确，由复核者判定。`not_located` 要求已核对完整共同记录并填 `complete_review: true`，其他情形记 `unknown`。两份交接各填 full、partial、absent 或 unknown。人工金标准中两组都没提到的条目也可以录入。计数只代表录入的约束。
- 单轮 `miss` 需填写证据位置及 `all_candidates_excluded: true`。无法确认则留空整行或填 unknown。旧日志往往缺少把调用、对象和时刻连起来的证据。每个种子按原定三次复核投票。
- 表中按启动记录或已落盘产物去重。仅已启动但无结果的任务列 incomplete。SeedGen 无逐任务启动清单时，其分母仅为能从现有档案识别的任务数。超时且没有最终程序记 timeout，有最终程序时按程序复核。未知、无产出、可观测的未完成任务都在分母内。
- 补回表审核已归档的配对。原 FT 种子须为确认无效；计划中的每条补回文本须与人工核实的正确、有分叉前出处、FT 完全缺失的约束一致。文本匹配采用完整文本，语义相同但写法不同的条目须在审核材料中对齐原文。无合格完整配对时净增益为 null。四格里“均未确认成功”可包含未知，逐任务状态可回查。该复算不修改运行器的选样和反馈。
