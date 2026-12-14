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
   `config/container-perf-baseline.json` 计算，阈值沿用 perf_runner 的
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
6. **基线可比性**：`config/full-chain-perf-baseline.json` 是从 2026-10-05 报告反推的
   近似值（文件头已注明），且采自物理机，容器结果不能直接与它比。容器 lane 现在使用
   独立的 `config/container-perf-baseline.json`（`schema_version: 2`,
   `environment: "cloud-container"`）：由 cv103 上 2026-12-11/12/13 三晚 nightly
   实测取逐项中位数冻结，文件内保存了 host / image / workload 全部溯源信息以及每项
   的逐晚观测值（`observed`），即使运行目录被保留策略清理也能追溯。三晚样本仍少于
   建议的 5 晚，属临时基线；凑满 5 晚或 host、镜像、workload 变化时需重新冻结。门禁
   维持 `report_only`，确认稳定后再改 `blocking`。

## C. 根因分组与失败用例明细

2026-12-08 逐节比对 legacy `2026-10-05-full-chain` 后确认：LTP 与 Performance 两节
结构已对齐，剩余缺口全部集中在 `## Failures and attribution` 与 `## Follow-up`，
且都依赖同一份数据——**根因分组**。full-chain 侧已有现成结构（`tools/full_chain.py`
的 profile fragment）：

- `groups[]`：`id / profiles / hypothesis / recommendation / unique_failures / class /
  confidence / issue / verification / cases`
- `cases[]`：`case / suite / status / error / group`

容器 lane 的 `run.json` v3 原来没有对应字段，而 schema 是 `additionalProperties:
false`；2026-12-08 链路侧已按 C.2 放通并实现渲染（见下），测试侧只需落盘。

### C.1 需要测试侧写的字段

| legacy 段落 | 未落盘时容器报告的现状 | 建议 run.json 字段 |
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

### C.2 链路侧配套（已完成，2026-12-08）

1. `schemas/run.schema.json`：已放通顶层可选 `failure_groups[]`（`required: [id]`，
   ≤40 组，`id` 必须是 `g-` 前缀的小写 slug，`issue` 只允许 `^[A-Za-z0-9._-]{1,32}$`
   这种纯文本编号，URL 直接被 schema 拒）、`suites[].failed_cases[]`（≤200 条，
   `required: [case]`，`error` ≤200 字符）、`counts.source_failed`、顶层 `risks[]`
   （≤8 条，每条 ≤160 字符）。四处都是可选，缺字段的老 run 照常通过校验。
2. `tools/aggregate_runs.py`：多 run 合并按 `group.id` 去重，`cases` 求并集，
   `class / layer / confidence / hypothesis / recommendation / issue` 取第一个非空值；
   `risks` 并集后截 8 条。
3. `tools/render_public_report.py`：Failure analysis、Failed case summary、
   Common root-cause groups 三节已加，`### Next actions` 追加逐组 recommendation，
   `### Defects and fixes` 追加 `- Related issue: **N**`，Quality gates 加
   Failure attribution 行（只评归因完整度，不参与 GO/NO-GO 判定），
   reconciliation 在任一套件给出 `source_failed` 时把 `Case names` 列换成
   `Source failures`、delta 改为 reported − source。summary 表头是
   `Case | Suite | Status | Key error | Root group`：case 自带 `suite` 就用它，
   否则回落到该条所属的 suite id；case 引用了未在 `failure_groups` 里声明的
   group id 时，引用会被丢掉并按"未归因"计入门禁。
4. 脱敏：`error`、`hypothesis`、`recommendation`、`risks` 走 E 节的白名单，先截断
   再校验；不合格的值一律丢弃（单元格显示 `-`），不做转义、不半脱敏发布。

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
- 链路侧（已完成，见 `docs/public-report.md` 的 Root-cause attribution 一节）：
  C.2 列出的四处配套；测试侧一旦落盘即可直接出图，无需链路侧再改

## E. 白名单口径（链路侧已定稿）

公开报告禁止出现原始错误文本、路径、IP、commit、digest：拒绝规则在两处且必须同形，
写盘端 `cvdeploy/evidence.py` 的 `FORBIDDEN` 与接收端 `tools/render_public_report.py`
的 `FORBIDDEN` + `HEX_BLOB_RE`（后者把 7 位以上、含字母的十六进制串当 commit/digest）。
legacy 的 `Key error` 列和 root-cause 分组描述要保留，因此单独定了一个更严的证据白名单，
测试侧写盘前按它自查即可：

- 长度：`error`、`hypothesis`、`recommendation` ≤80 字符，`risks` 每条 ≤160 字符；
  超出部分链路侧会截断，截出来像半句话，所以请测试侧自己写好再落盘。
- 字符集：只允许 `[A-Za-z0-9 .,:()_/-]`。等号、`#`、引号、方括号、反引号、中文、
  百分号都会被整条丢弃——`errno=5` 请写成 `errno 5`，`#1701` 请写成 `1701`。
- 内容：绝对路径、`~/`、UNC、URL、IPv4、`sha256:`、7 位以上的十六进制串（疑似
  commit）一律丢弃。
- 结论：一条写不好的文本不会让报告失败，它只会变成 `-`。宁可留空，也不要指望链路侧
  帮你脱敏。

## F. 落盘验收（2026-12-08，链路侧）

写盘侧 `489c1fc` 的产出已用真实 run 目录灌过整条链路：schema 通过、容器报告六节齐全
（Failure analysis / Failed case summary / reconciliation 的 Source failures 列 /
Related issue / Risks / Failure attribution 门禁行 PASS）、发送端与接收端校验器都接收。
下面四条是链路侧看不到、只有写盘侧能修的，按影响排序；四条均已落盘——前三条由链路侧
代做（见 G），第四条由测试侧落盘（见 H）。

1. **LTP 的 `error` 恒为空**（已修，见 G.1）。`parse_ltp_cases` 把汇总行整条存成 error，而汇总行里有
   `stime=1796695120`——E 节的 hex 规则把 7 位以上纯数字也当可疑 commit，整条被丢。
   legacy 的 `Key error` 列取的是失败原因短句，在 runltp 日志里位于 `<<<test_output>>>`
   块内的 `TFAIL :` / `TBROK :` 行，不在汇总行。建议按 tag 关联那段输出、只取 marker
   之后的短句再白名单；否则这一列永远是 `-`。
2. **写盘白名单漏了括号后的路径**（已修，见 G.2）。E 节示例 `(?:^|\s)/(?!/)` 只在斜杠前是空白时判定
   绝对路径，`chown(/mnt/curvine/acl01XYZ) failed` 原样通过并被当作"按 E 节写好即可
   发布"落盘；链路侧已兜住（整条丢弃），但结果是信息丢失而不是发布风险。把规则改成
   与 `tools/render_public_report.py` 的 `FORBIDDEN` 一致：
   `(?:^|[\s(\[])/(?!/)[A-Za-z0-9._-]+(?:/|\b)`。
3. **nextest 只写了 `risks`，没有 `failed_cases` / `source_failed`**（已修，见 G.3）。Failed case
   summary 与归因门禁目前只覆盖 LTP，legacy 里 nextest 用例的 Key error 与分组没有对应
   行。用例名已经在 `known_failures.json` 里，链路侧已能读它出 New/Known 列表；差的是
   把每个失败用例的短句和 group 落到 `suites[].failed_cases[]`。
4. **容器 lane 的 run.json 没有 `performance` 生产者**。`perf_runner.py` 写的是
   full-chain 的 `profile.json` fragment，容器链路的 `aggregate_runs.py` 只读 run.json，
   所以容器报告的性能表目前只能靠手工注入验证。要么让容器 lane 也跑 perf profile 并把
   fragment 的 `performance` 复制进 run.json，要么明确性能表只属于 full-chain 报告。
   `suites_expected` 同理：不写就没有 Suites remaining，报告不会臆造。

链路侧本轮配套修复（无需测试侧改动）：full-chain 渲染器跟上了字段改名
（`avg_cost_ms`）并按基线阈值自行计算单行状态；绝对路径判定不再依赖根目录清单。

## G. F.1–F.3 的修复落盘（2026-12-08，链路侧代做）

前三条已由链路侧改在写盘文件里，测试侧不需要再动 `cvdeploy/evidence.py`、
`lanes/nextest_merge.py`、`lanes/profiles/ltp_runner.py`。

1. **LTP 的 `error`**：`parse_ltp_cases` 现在返回 `{tag: (status, detail)}`，detail 取该
   tag 自己的 `<<<test_output>>>` 块（跳过 `cmdline=` / `contacts=` / `analysis=` 这些带
   二进制绝对路径的头行），没有块才退回汇总行。写盘处改用新的 `evidence.key_error()`：
   先剥掉 `file.c:120:` 前缀、`thread '…' (pid) panicked at <路径>:` 前缀和 `stat=` 这类
   计数对，再逐行取第一条含 `TFAIL/TERR/panick/assert/fail/error/…` 的短句；括号被剥空
   时整段回退，截断结尾的虚词（`the`、`of` 等）一并去掉，避免报告里出现半句话。
   调用点：`cvdeploy/runner.py`、`lanes/profiles/ltp_runner.py`、
   `lanes/profiles/daily_summary.py`、`lanes/profiles/fuse_summary.py`。
2. **写盘白名单**：`cvdeploy/evidence.py` 的路径规则换成接收端同形的
   `(?:^|[\s(\[])/(?!/)[A-Za-z0-9._-]+(?:/|\b)`，不再依赖根目录清单；
   `chown(/nvme1/acl01XYZ) failed` 现在两端都判为路径。单位里的斜杠（`GiB/s`、
   `ops/s`）不受影响，已有用例守住。
3. **nextest 的用例明细**：`lanes/nextest_merge.py` 解析 `junit.xml`（自闭合的
   `<testcase/>` 不当开标签，避免把下一个用例的失败体算到通过用例头上），按
   `package::test_file::test_case` → 逐级回退匹配失败正文，写
   `suites[].failed_cases[]`（`case` / `suite` / `status` / `error` / `group`）、
   `counts.source_failed` 与按 crate 归并的 `failure_groups[]`（全在基线内 =
   `pre_existing_failure`/`high`，出现 `new_cases` = `unknown_failure`/`low`）。
   用例名与组 id 都按 schema 的 `caseName` / `groupId` 形状截断，超过 200 字符的用例名
   直接不进明细。
4. 渲染端补一处：`### New failures` 只在**没有** `known_failures.json` 时才退回原始失败
   列表，否则 known-only 的 run 会把自己的基线用例发布成新回归。

验证：真实 run 目录重跑 `lanes/nextest_merge.py` 后 schema 通过，报告拿到 11 条用例、
3 个分组、`source_failed: 11`，`Failed case summary` 的 Key error 列不再是 `-`
（`assertion left right failed`、`Error: NotLeaderMaster`），发送端 `validate_document`
与接收端 `validate_report.py` 都接收；runltp 侧用同格式日志验证
`fetch01 → fetch01 1 TFAIL : fetch01.c:151: fetch() failed, errno 5 (Input/output error)`。
`bash tests/run.sh` 全绿。

F.4 复核（2026-12-08，链路侧）：`7158b2a` 确实把两块都落盘了。拿 `perf_runner.py` 自己
的行构造器生成 fragment，灌进真实 run 目录的副本，`lanes/perf_merge.py` 写出的
`performance` 带齐 status/context/metadata/fio/evidence 且 `gate_mode` 恒为
`report_only`，`artifacts` 登记了 `perf/` 下的证据；`main_lane.annotate_expected_suites()`
写的 `suites_expected` 只留 `ltp:` 项。合并后 `schemas/run.schema.json` 通过，聚合渲染出
两张性能表、基线差值与逐行判定，发送端与接收端校验器都接收。复核时修掉渲染端一处口径
错误：`Suites remaining` 原先按"计划数减去 LTP 行数"计算，同一套件在两个 profile 下各跑
一次就会把剩余量算成 0，现在只统计没有任何产出的计划项。仍未验证的是容器内 perf 的端口
冲突与实际耗时，要等 nightly 首次运行。

## H. F.4 的修复落盘（2026-12-08，测试侧）

性能数据的旧来源是 full-chain 的 `perf-benchmark` profile：`perf.sh` 在独立集群上
跑 `curvine-cli bench --workload metadata` 和 `build/dist/tests/fio-bench.py`，由
`perf_runner.py` 写进 `profile.json` 的 `performance`。容器 lane 现在在首个 suite
容器里、nextest 之后跑同一个 profile：

1. `lanes/main_lane_container.sh` 用 `profile_runner.py --profile perf-benchmark
   --report-only` 把 fragment 写到 `runs/<run>/perf/`；`RUN_PERF` 默认关闭，workflow
   的 `run_perf` 默认打开，`PERF_TIMEOUT` 默认 3600 秒，外层容器预算相应加上它。
2. 新增 `lanes/perf_merge.py` 只把 fragment 的 `performance`（status、context、
   metadata、fio、evidence）复制进 `run.json`，并登记 `perf/` 下的证据路径；不改
   `status`、counts、`failure_groups`、`failure_attribution` 或退出码，并强制
   `gate_mode: report_only`，所以 benchmark 变慢或失败不会把绿色 lane 判红。
3. `suites_expected` 由 host 的 `main_lane.annotate_expected_suites()` 写入：取本轮
   `SUITES` 里的 `ltp:` 项，和旧报告 `Suites remaining` 的口径一致；每个 run 都写全
   计划，某个 suite 中途没产出 run 时聚合仍知道剩余量。
4. `KEEP_CLUSTER=1` 时跳过 perf，因为两个集群使用同一组固定端口。

验证：`tests/test_perf_merge.py` 覆盖 fragment 复制、无效行丢弃、report-only 强制、
路径越界拒绝与 schema 校验；用 v3 fixture 合并后 `schemas/run.schema.json` 通过，
`tools/render_public_report.py` 正常输出 Performance 两表与 `Suites remaining`。
`bash tests/run.sh` 全绿。真实容器内的 perf 端口与耗时仍需在 nightly 首次运行确认。


## I. 失败候选日志（2026-12-14）

公开报告的 `failed_cases[].error` 只有一句；规则挑错时 agent 无从复核。现在每个套件在
`result.json` 旁写一份 `error_candidates.json`，只给归因环节看，不进入公开报告：

```json
{"suite": "nextest:nightly", "cases": {
  "curvine-server::serving_gate_failover_test::abrupt_failover_during_writes_keeps_inode_ids_unique": {
    "error": "the failover never rejected a write",
    "context": ["the failover never rejected a write"]}}}
```

- 生成：`cvdeploy/evidence.py` 的 `failure_context()` 与 `key_error()` 共用同一套剥离规则
  和 E 节白名单；带 panic/assert/TFAIL/refused/timeout 等提示的行排前，其余按日志顺序，
  去重后最多 5 条；遇到 `daemon N log tail:` 或 nextest 的控制台回显
  （`<system-out>` / `test ... FAILED` / `failures:` / `test result:`）立即停止，
  其后的行既不发布也不入候选。
- 主句仍是 `error`（与 `key_error()` 相同），`run.json` 只发布这一句；`context` 只作为
  归因输入。规则仍是发布口径：agent 可以借助候选行判断根因和分组，但写回报告的仍是
  白名单内的短句。
- 生产者：`lanes/nextest_merge.py`（junit 失败体，`rerunFailure` 为准）、
  `cvdeploy/runner.py`（LTP 的 `<<<test_output>>>` 块、xfstests 的 diff 块，新增行优先）。
  文件路径登记进 `run.json.artifacts`。
- 消费：`tools/nightly/fetch_night.py` 的 `JOB_FILES` 已包含它，mirror 里可直接读；
  `lanes/attribute_failures.py` 把 `context` 附到每条归因记录（字段 `context`），
  本地 agent 与 endpoint prompt 都能看到。老 run 没有该文件时记录形状不变。
