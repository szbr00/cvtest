# 容器报告对齐 full-chain：需要测试侧补的证据字段

Handoff request to the test side. 对照物：`2026-10-05-full-chain` 报告的 **LTP** 与
**Performance** 两节（列结构已逐字段核对）。当前容器 lane 产出：每个 run 目录一条
suite 记录 + `suites/<tool>_<name>/result.json`。

链路侧已完成的配套：suite id 放通下划线（`schemas/run.schema.json`、
`lanes/main_lane.py`、`tools/render_public_report.py` 三层统一为小写
`[a-z0-9._-]`），一晚多 run 的聚合与 Profile summary，schema 放通
`performance` / `counts.real_failed` / `counts.report_errors` / `suites_expected`，
renderer 已能输出 LTP 每套件表与两张性能表（基线差值与单行状态在链路侧计算），
两端表头校验已放通 `Speed GiB/s` 这类带单位的表头。测试侧只需按下面的形状落盘。

## A. LTP 每 suite 明细

legacy 表格列：`Suite | Status | Passed | Real failed | Skipped | Report errors |
Return code`，上方另有 `Suites completed / Suites remaining / Stats`。

| 目标列 | 现在有没有 | 来源字段 | 需要测试侧做 |
| --- | --- | --- | --- |
| Suite | 有 | `run.json.suites[].suite` | 一个 run 内跑多个 LTP 套件时，每套件一条 `suites[]`，目录 `suites/ltp_<name>/`；或用多 profile，链路侧已能聚合 |
| Status | 有 | `result.json.status`（`completed` / `completed_with_failures`） | 无 |
| Passed / Skipped | 有 | `result.json.passed_count` / `test_cases[].status == SKIPPED` | 保持与 `lanes/profiles/ltp_runner.py` 同一套 LTP stat 码判定（`PASS_STAT` / `SKIP_STATS`），避免容器内外口径不同 |
| **Real failed** | 缺 | 目前只有 `failed_count`（含被排除用例） | 新增 `counts.real_failed`：`failed_count` 减去命中 `suites/ltp/exclusions/*.txt` 与已知基线的用例数 |
| **Report errors** | 缺 | 无 | 新增 `counts.report_errors`：日志与 result 不一致的用例条数（legacy 的 report-consistency errors） |
| Return code | 有 | `result.json.return_code` | 无（链路侧从 result.json 读，不必写进 run.json） |
| Suites remaining | 缺 | 无 | 二选一，链路侧都已支持：① 未执行的套件也写一条 `suites[]`，`status: "skipped"`、`counts` 全 0；② 在 run.json 顶层写 `suites_expected: ["ltp:fsx", …]`（本轮计划清单）。两者都不给时，报告只写 Suites completed，不臆造 remaining |

## B. Performance（本轮值 + 基线对比）

legacy 两张表：metadata
（`ITEM | VALUE | AVG COST | P50 | P95 | P99 | MAX | SAMPLES | ERRORS |
Baseline VALUE | VALUE delta | Baseline P99 | P99 delta | Status`）与 FIO
（VALUE 换成 `SPEED GiB/s`，另加 `IOPS`）。`lanes/profiles/perf_runner.py` 已产出
行结构，缺的是**落进 run.json** 与**基线口径**。

1. 新增 run.json 顶层 `performance` 块（schema 已由链路侧放通，见
   `schemas/run.schema.json`）：

```json
"performance": {
  "status": "passed | degraded | failed",
  "gate_mode": "report_only",
  "context": {"threads": 16, "small_file_count": 200000, "mount": "fuse", "fs_type": "curvine"},
  "metadata": [
    {"item": "Create file", "value": 9706.21, "value_unit": "ops/s",
     "avg_cost_ms": 4.12, "p50_ms": 8.19, "p95_ms": 8.19, "p99_ms": 8.19,
     "max_ms": 26.10, "samples": 200000, "errors": 0}
  ],
  "fio": [
    {"item": "Sequential write 64KB", "speed_gib_s": 1.71, "iops": 28093.88,
     "avg_cost_ms": 8.90, "p50_ms": 8.85, "p95_ms": 10.29, "p99_ms": 11.21,
     "max_ms": 20.23, "samples": 262144, "errors": 0}
  ],
  "evidence": {"metadata_json": "perf/metadata.json", "fio_json": "perf/fio.json"}
}
```

2. **只写本轮实测值。** baseline 值、delta、单行 status 一律由链路侧从
   `config/full-chain-perf-baseline.json` 计算，阈值沿用 perf_runner 的
   `-20% / -10%`（吞吐）与 `+50% / +15%`（P99）。两边各算一份必然漂移，因此
   baseline 不写进 run.json。
3. **`item` 字面量必须与 baseline key 完全一致**（大小写、单空格敏感）：metadata
   5 项 `Create file / Stat file / Open file / Rename file / Delete file`；FIO
   12 项 `<Sequential|Random> <write|read> <64KB|256KB|1MB>`。新增条目要先补
   baseline，否则报告只能显示"无基线"。
4. 取值规范：数值一律 JSON number（`ops/s`、`GiB/s`、`ms` 单位固定，不要写成
   `"9706.21 ops/s"`）；未测得用 `null`，不要用 `0`（0 有真实含义，
   `samples` / `errors` 必须是整数）。
5. 证据文件：`evidence.*` 用 run 目录内相对路径，原始 payload 留在 artifact，
   不进公开报告。
6. **基线可比性（最需要测试侧决策的一条）**：现有
   `config/full-chain-perf-baseline.json` 是从 2026-10-05 报告反推的近似值（文件头
   已注明），且采自物理机；GitHub runner 容器与之不可直接比。建议第一版 gate 固定
   `report_only`，同时按容器环境连续 ≥5 晚冻结中位数，产出 `schema_version: 2` +
   `environment: "container-gha"` 的新基线，之后再纳入阻塞门禁。

## C. 根因分组与失败用例明细

2026-12-08 逐节比对 legacy `2026-10-05-full-chain` 后确认：LTP 与 Performance 两节
结构已对齐，剩余缺口全部集中在 `## Failures and attribution` 与 `## Follow-up`，
且都依赖同一份数据——**根因分组**。full-chain 侧已有现成结构（`tools/full_chain.py`
的 profile fragment）：

- `groups[]`：`id / profiles / hypothesis / recommendation / unique_failures / class /
  confidence / issue / verification / cases`
- `cases[]`：`case / suite / status / error / group`

容器 lane 的 `run.json` v3 没有对应字段，而 schema 是 `additionalProperties: false`，
所以这一段必须测试侧先落盘，链路侧才渲染得出来。

### C.1 需要测试侧写的字段

| legacy 段落 | 容器报告现状 | 建议 run.json 字段 |
| --- | --- | --- |
| `### Failure analysis`（每组 Class / Failure layer / Root-cause confidence / Root cause / Recommendation） | 整节缺失 | 顶层可选 `failure_groups[]`：`{id, class, layer, confidence, hypothesis, recommendation, cases[], issue}` |
| `### Failed case summary`（Case / Suite / Package / Status / Key error / Root group） | 只有 case 名平铺列表 | `suites[].failed_cases[]`：`{case, suite, status, error, group}`；`error` 受 E 节白名单约束 |
| `### Common root-cause groups` | 缺失 | 与 `failure_groups[]` 同源，链路侧压缩输出 |
| `### Failed case reconciliation` 的 `Source failures` 列 | 现在是"有名字的 case 数" | `counts.source_failed`：日志侧失败计数，与 `failed` 区分后才算真对账 |
| `### Quality gates` 的 "Failure attribution / N root-cause groups" 行 | 缺失 | 由 `failure_groups[]` 推导，无需新字段 |
| `### Defects and fixes` 的 issue 引用 | 只有一句泛化提示 | `failure_groups[].issue`：写 `1701` 这类纯文本编号，不要写 URL |
| `### Risks` 的具体风险句 | 只有已知失败计数 | 可选 `risks[]`（≤160 字符/条，同样走 E 节白名单） |

取值沿用 full-chain 口径：`class` 取 `pre_existing_failure / harness_failure /
unknown_failure / product_failure`；`confidence` 取 `low / medium / high`；`layer` 取
`build / product / config / environment / harness`。一个 case 只归一个 group；未归因的
case 留空 `group`，链路侧计入"未分类"并把归因门禁判为 FAIL。

### C.2 链路侧配套（等 C.1 有数据后由我做）

1. `schemas/run.schema.json`：放通 `failure_groups[]`、`suites[].failed_cases[]`、
   `counts.source_failed`、`risks[]`。
2. `tools/aggregate_runs.py`：多 run 合并时按 `group.id` 去重并合并 `cases`。
3. `tools/render_public_report.py`：新增 Failure analysis、Failed case summary、
   Common root-cause groups 三节；`### Next actions` 改为逐组 recommendation 列表；
   Quality gates 加 Failure attribution 行；reconciliation 补 Source failures 列。
4. 脱敏：`error`、`hypothesis`、`recommendation`、`risks` 全部走 E 节的白名单正则，
   先截断再校验；URL、路径、IP、commit 一律拒。

## D. 交付顺序

- 测试侧 P0：`counts.real_failed`、`counts.report_errors`、run.json 顶层
  `performance`
- 测试侧 P1：`failure_groups[]` 与 `suites[].failed_cases[]`（含 `error`、`group`、
  `issue`）、`counts.source_failed`、未执行套件以 `status: "skipped"` 落盘（或
  `suites_expected`）、`performance.context`
- 测试侧 P2：`risks[]`、容器环境基线冻结流程
- 链路侧（已完成，见 `docs/public-report.md` 的 LTP detail and performance
  一节）：schema 放通 `performance`、两个新 count 与 `suites_expected`，renderer
  增 LTP 每套件表与两张性能表并在 `tools/aggregate_runs.py` 合并多 run 的
  `performance`，接收端 `validate_report.py` 放通带单位的表头；probe 通道复测通过
- 链路侧（待 C.1 落盘后开工）：C.2 列出的四处配套

## E. 一条约束提醒

公开报告目前禁止出现原始错误文本、路径、IP、commit、digest
（`FORBIDDEN` 规则在 `tools/render_public_report.py`）。legacy 的 `Key error` 列和
root-cause 分组描述与此冲突——若测试侧希望保留，需要单独定一个白名单形态（建议：
≤80 字符、只允许 `[A-Za-z0-9 .,:()_/-]`、由测试侧在写入前完成脱敏）。该决策在测试侧，
定稿后链路侧再放通校验。
