# cvtest 单容器 lane 重构交接文档

> 状态：2026-12-08 交接稿。仓库 `/data/cvtest-migrate`，分支
> `feat/gha-container-lane`。本文是内部交接文档，不随交付上游。
>
> 分工：Phase 0–4、6 由重构负责人执行；Phase 5（公开测试报告）由 Qoder
> 单独落地。两边通过第 7 节的接口解耦。

> **实现状态（2026-12-08）**：Phase 1–5 的代码已在 `feat/gha-container-lane`
> 工作树完成，尚未提交——run.json v3 写入/读取与真实 fixture、nextest 合并
> 模块、host 命名 run_id、GHA action SHA 固定与 unit-tests job、Lane B 归档到
> `legacy/`、公开报告接入 workflow。Phase 0 的冻结提交/tag 与 Phase 6（托管
> runner 连续窗口观察）待重构负责人执行；Phase 5 的发布开关也待首轮校验后
> 启用。

## 1. 交付目标

用一条 GitHub Actions 定时任务替代原来的 M1 / Lane B 多条本地链路：

1. 在固定 digest 的测试镜像里启动一个特权容器；
2. 容器内完成 `cargo nextest` 源码测试、`make build ARGS='-p core -p fuse'`
   限定构建、`build_dir` 原地部署、FUSE 挂载、一个 cvtest suite、teardown；
3. 汇总成一个 `run.json`，同时产出 Step Summary 与 Actions artifact；
4. 生成一份脱敏的公开 Markdown 报告，发布到
   `CurvineIO/test-reports`（Phase 5）。

**不做**：多节点/HA、CSI、Release 资产验收、Regression Portal 重建、原始
`run.json` 公网发布。

**完成标准**：托管 `ubuntu-24.04` 上连续 2–3 个定时窗口正常；通过、源码测试
失败、构建失败三类 run 都写出 schema 合法的 `run.json`；公开报告通过格式与
脱敏校验；旧链路归档后仓库不再引用。

## 2. 当前事实基线

### 2.1 仓库状态

- 交付仓库是 `/data/cvtest-migrate`，不是
  `/home/myles/桌面/project/curvine-automation`；后者是前身草稿，契约与
  cvdeploy 已分叉，不应再作为交付源。
- 当前分支 `feat/gha-container-lane`，工作树含 Phase 1–5 的未提交改动：
  workflow、lane、cvdeploy、schema、测试、文档和 `legacy/` 归档。交接第一步
  按 Phase 0 分组提交并打 tag，不要把这些改动混成一个提交。
- 本地已有多次真实 run 证据，其中两次作为主要 fixture：
  `/data/curvine-main-lane-runs/20261208_091946-p1-main/run.json`（passed，
  LTP 53/53）和 `/data/curvine-main-lane-runs/20261207_190217-p1-main/run.json`
  （failed，nextest 4020 中 12 失败，11 known + 1 new）。

### 2.2 当前调用链

```
GitHub Actions (schedule / workflow_dispatch)
  -> lanes/main_lane.py                 宿主机：checkout、锁、docker run
     -> lanes/main_lane_container.sh    容器内：build、cvdeploy run、nextest
        -> cvdeploy                     部署/就绪/suite/teardown，写 run.json
        -> nextest + JUnit converter    追加 nextest suite，改 run.json.status
  -> tools/render_run_summary.py        GITHUB_STEP_SUMMARY
  -> actions/upload-artifact            runs/ 整树，30 天
```

### 2.3 已有测试

`./tests/run.sh` 使用 stdlib `unittest` 发现 `tests/test_*.py`，不需要 root。
已有 `test_main_lane.py`、`test_render_run_summary.py`、`test_schemas.py` 等。
`test_schemas.py` 目前只检查 schema 的结构性约束，没有用真实合并后的
`run.json` 做整体校验。

## 3. 目标架构

- **唯一调度**：`.github/workflows/container-nightly.yml`；本地
  `python3 lanes/main_lane.py` 只用于调试，不再保留 systemd timer。
- **唯一交付仓库**：cvtest。M1、Lane B、systemd unit 归档到
  `docs/legacy/` 或独立分支，主树不再引用。
- **镜像**：digest 固定；`build_image: true` 只用于临时验证，不作为定时默认。
- **run 根目录**：宿主机 `RUNS_DIR/<run_id>-<instance>/`，容器内 `/runs`；
  `run.json` 是该目录的唯一聚合入口。
- **契约**：manifest/cluster 保持 `schema_version` 1 冻结；`run.json` 允许
  additive v3（见第 5 节）。
- **报告**：`run.json` 只留在私有 artifact；公开站点只接收脱敏 Markdown
  （见第 7 节）。

## 4. 已确认缺陷

| ID | 级别 | 证据 | 必须的修复 | 验收 |
| --- | --- | --- | --- | --- |
| D1 | 高 | nextest 失败时 `lanes/main_lane_container.sh:198-199` 把 suite 标为 failed，`:251` 只改顶层 status，不写 `failure_attribution`；`schemas/run.schema.json:154-157` 要求 failed 必须有对象。真实失败 run 的 `status=failed`、`failure_attribution=null`，schema 非法。 | 明确“源码测试失败”的归因语义；schema v3 放宽或写入 `phase=tests` 归因；合并逻辑同步。 | 用真实失败 run 校验 schema 通过。 |
| D2 | 高 | `lanes/main_lane_container.sh:199` 在 `test_rc != 0` 时一律 failed；`:261-262` 再把 lane 退出码设为 1。这与 `docs/container-lane.md` 中“known failures 保持 passed”的约定相反。 | 仅 known 失败时顶层 status 用 `known_failures`（v3）或 passed，退出码 0；new>0 才 failed。 | 构造 known-only fixture，断言 status/exit code。 |
| D3 | 高 | `build_image: true` 时 `IMAGE` 是本地 `sha256:<id>`（`lanes/main_lane.py:19` 允许），但 `schemas/run.schema.json:40` 只接受 `ref@sha256:<digest>`。 | v3 允许 `sha256:<64>` 本地 id，并加 `build.image_kind` 或 `build.local_image`。 | build_image 模式生成的 run.json 通过校验。 |
| D4 | 中 | `tools/render_run_summary.py:92-103` 读顶层 `artifact` / `instance`，但 run.json 没有这两个键；版本和实例信息永远显示 `-`。 | 改读 `build.package_version` 和 `lane`/`host`；不要在公开报告里复用 hostname。 | Step Summary 单元测试断言 version 非 `-`。 |
| D5 | 高 | `lanes/main_lane.py:590-620` 在“容器没写 run.json”时一律调用 `record-build-failure`，把 docker 崩溃、OOM、超时也写成 `build_failed`。 | 区分“构建失败”和“harness 崩溃”：只有 build log/dist 缺失且构建阶段确实失败才写 build_failed；其余返回 exit 2 并留下日志。 | 模拟 docker 退出无 run.json，断言状态不是 build_failed。 |
| D6 | 中 | 目录名 `20261208_091946-p1-main` 与 run.json 的 `run_id=20261208_012057-p1-main` 不一致，证据关联靠目录扫描。 | 由宿主机生成 `run_id` 并传给 cvdeploy，或记录 `lane.host_run_id`。 | 目录名与 run.json 的 run_id 可互相对应。 |
| D7 | 中 | `NEXTEST_CONFIG`、端口、instance、run 目录发现、退出码映射在 host/container 两边重复；`find_run_json` 与 `result_exit_code` 各有一份逻辑。 | 抽出 `lanes/lane/` 包：配置、run 定位、状态/退出码、artifact 归档单点实现。 | 单元测试只保留一份映射；容器脚本不再内嵌大段 Python。 |
| D8 | 中 | workflow 用 `actions/checkout@v4` 等 tag（`:78,81,122,130,180`），checkout 默认持久化凭据；定时仓库守卫硬编码 `szbr00/cvtest`（`:53`）；没有单测 CI。 | 固定到 commit SHA；`persist-credentials: false`；守卫改为 `vars.DELIVERY_REPO` 或 `github.repository == 'CurvineIO/cvtest'`；新增 `tests/run.sh` job。 | workflow lint + 一次托管 run。 |
| D9 | 中 | 前身仓库 `curvine-automation/docs/main-lane-contract.md` 声称有 `build_dir` 实现，但该仓库 cvdeploy 没有；`docs/p1-handoff.md:233` 仍说报告由 curvine 侧消费。 | 以 cvtest 文档为唯一事实源；前身仓库归档；修正 p1-handoff 或移入 legacy。 | 全仓 grep 不再出现矛盾表述。 |
| D10 | 中 | README 仍描述 Lane B/systemd；M1/Lane B 文件仍在主树。 | 归档旧入口，README 只保留单容器 lane 与发布验收。 | 主树无定时 M1/Lane B 引用。 |
| D11 | 高 | 容器 lane 没有公开报告发布；`run.json` 含 run_id、hostname、镜像 digest、绝对路径，不能直接上传。 | 由 Phase 5 实现生成器、校验器、dispatch 与 test-reports ingest。 | 真实 run 生成报告并通过 Hugo + 脱敏校验。 |
| D12 | 中 | `tests/test_schemas.py` 只做结构断言；没有“合并后 run.json”的 schema 校验；没有 workflow 级测试。 | 增加真实 fixture 校验；CI 跑 `tests/run.sh`；可选加 `check-jsonschema`。 | 三类 run fixture 全部通过。 |

## 5. run.json v3（additive）

原则：v1/v2 仍可读；新增字段可选；不改 manifest/cluster v1。建议变更：

1. `schema_version` 枚举加 `3`。
2. `status` 枚举加 `known_failures`：所有失败都在基线内，lane 退出码 0。
   `failed` 只表示存在 new failure。保留 `deploy_failed`、`build_failed`、
   `aborted`。
3. `failure_attribution` 只在 `deploy_failed` / `build_failed` / `aborted`
   时强制；`failed`（源码测试）允许为 null。若需要归因，加
   `phase: "tests"`、`reason: "test_failures"`，但不要伪造 deploy 阶段。
4. `build.image`：允许 `ref@sha256:<64>` 或本地 `sha256:<64>`；新增
   `build.image_kind: "digest" | "local"`。不要用 `latest` tag。
5. 新增可选 `lane` 块：`{name, host_run_id, workflow_run_id}`。工作流 ID 只
   用于私有证据，公开报告不读取。
6. 新增可选 `suites[].classification`：`{known, new, stale}`，让聚合结果不再
   依赖旁路 `known_failures.json`。
7. `tools/render_run_summary.py` 改读 `build.package_version` 和 `lane`；
   公开报告只依赖 v2 已存在的字段（见第 7 节），避免 v3 迁移阻塞发布。

迁移策略：先写 v3 schema 与 writer，再改 reader；用真实 passed/failed/
build_failed 三份 fixture 做兼容测试。不要一次性删除 v2 字段。

## 6. 工作分解

### Phase 0：冻结基线（0.5 天）

- 把当前未提交文件整理成一次可回滚提交；打 `pre-refactor` tag。
- 记录两次本地 run 的目录与结果，作为 fixture 来源。
- 跑 `./tests/run.sh`，记录基线。

验收：工作树干净；tag 存在；测试全绿。

### Phase 1：契约修复（1–1.5 天）

- 修 D1、D2、D3、D4；schema v3；writer/reader 同步。
- 增加真实 fixture：passed、new failure、known-only、build_failed。
- 修 D12 的 schema 校验缺口。

验收：四类 fixture 全部通过；known-only 退出码 0；build_image run 合法；
`./tests/run.sh` 全绿。

### Phase 2：lane 模块化（1.5–2 天）

- 抽出 `lanes/lane/`：config、run root/ID、find_run_json、status→exit code、
  artifact 归档。
- 容器脚本只保留 shell 生命周期与 cvdeploy 调用；内嵌 Python 合并逻辑移到
  `lanes/lane/nextest.py` 或等价模块。
- 统一 `NEXTEST_CONFIG`、端口、instance 来源，消除 host/container 双份。
- 修 D5、D6。

验收：`--dry-run` 输出不变；一次本地完整 run 通过；单测覆盖状态映射与
run 定位。

### Phase 3：GHA 加固（1 天）

- 固定 action SHA；`persist-credentials: false`；schedule 守卫参数化。
- 新增 `unit-tests` job（`./tests/run.sh`），与 lane job 分离。
- 检查 `permissions`、`concurrency`、`timeout-minutes`、artifact 保留期。
- 增加 workflow 语法检查（actionlint 可选，非阻塞）。

验收：PR 上单测 job 绿；`workflow_dispatch` 干跑通过；托管 runner 一次真实
run 产出合法 run.json。

### Phase 4：旧链路归档（0.5 天）

- M1 `run-lane.sh`、Lane B、systemd unit、config 模板移入 `legacy/` 或独立
  分支；README、docs 删除主路径描述。
- 修正 D9 的文档矛盾。

验收：主树 grep 不到定时 M1/Lane B 路径；README 只描述单容器 lane。

### Phase 5：公开测试报告（Qoder，可与 1–4 并行）

状态：已落地，等待开关启用。生成器 `tools/render_public_report.py`、发布器
`tools/publish_public_report.py`、单测 `tests/test_public_report.py` 和
ingest 工作流 `CurvineIO/test-reports/.github/workflows/ingest-report.yml`
均已实现；`container-nightly.yml` 已接入生成与受控发布步骤。

见第 7 节。重构负责人只需保证接口字段不被无意改名；若必须改，同一 PR 更新
`tools/render_public_report.py` 并跑其单测。

### Phase 6：上线与观察（1 天 + 2–3 晚）

- 先 `workflow_dispatch` 跑通过 run；再构造一次 new-failure 或 deploy 失败，
  验证 NO-GO 路径。
- 开启定时；观察 2–3 个窗口；记录 artifact 大小、耗时、磁盘余量。
- 回滚：关闭 schedule，回到上一个 tag；不删除历史 runs。

验收：定时窗口连续正常；报告发布开关可控；失败时 Step Summary 能定位阶段。

## 7. 公开报告接口（Phase 5）

### 7.1 生成

- 输入：一次 run 目录（含 `run.json` 与 `suites/*/result.json`、
  `known_failures.json`）。
- 输出：
  - `runs/public-report.md`：完整 Markdown（front matter + 正文）；
  - `runs/public-report.json`：`{date, slug, filename, verdict, bytes}`，
    不含 run 路径、run_id、commit、镜像、hostname。
- 文件路径：`content/reports/YYYY-MM-DD-container-lane.md`；同一天重跑覆盖。
- 日期：取 `started_at` 的 UTC 日历日，避免 Hugo 把 `00:00Z` 当成未来文章；
  不发布起止时间。`weight: -YYYYMMDD`。
- 判定：deploy/build/aborted、存在 new failure、失败 suite 缺少有效分类、cleanup
  非零 → NO-GO；passed 或仅 known 失败 → GO。报告不因 NO-GO 退出非零，由 lane
  决定 CI 结果。

### 7.2 脱敏

只允许：日期、GO/NO-GO、suite 名、状态、数量、耗时、LTP 统计、失败用例名、
deploy 阶段名/状态/耗时、cleanup 计数、`failure_attribution` 的 phase/reason。

禁止：`run_id`、commit、镜像 digest、package_version、hostname、OS/kernel/
user、绝对路径、artifact 路径、日志路径、时间戳、URL、IP、CJK、反引号、正文
H1、原始错误文本。失败用例名用白名单字符过滤。

### 7.3 发布

- cvtest 生成报告后，通过 `repository_dispatch` 发到
  `CurvineIO/test-reports`：
  - event：`curvine-container-report`
  - payload：`{date, slug: "container-lane", content}`
- `test-reports` 新增 `ingest-report.yml`：校验 date/slug/内容规则，写
  `content/reports/<date>-container-lane.md`，用本仓库 `GITHUB_TOKEN` 提交；
  现有 `pages.yml` 负责构建、部署和 30 天清理。
- 开关：仓库变量 `PUBLISH_TEST_REPORTS=true`；定时任务自动发布，手动
  `workflow_dispatch` 仅在 `publish=true` 时发布。
- 凭据：cvtest 只持有 test-reports 的细粒度 token（secret
  `TEST_REPORTS_DISPATCH_TOKEN`，Contents 读写）；test-reports 不接收 cvtest
  的直接写权限。
- 首轮只生成 artifact、不发布；校验器和 Hugo 构建通过后再打开开关。

### 7.4 重构约束

报告生成器依赖以下 v2 字段，重构时不要改名：
`started_at`、`status`、`suites[].tool/suite/status/counts/success_rate/
duration_ms/json_path`、`failure_attribution.phase/reason`、`cleanup`。
新增字段可以，删除或改名必须同步更新生成器与测试。

## 8. 验收命令

```bash
cd /data/cvtest-migrate
./tests/run.sh
python3 -m compileall -q lanes tools cvdeploy

# 本地 dry-run
IMAGE=curvine/curvine-tests@sha256:<digest> \
REPO_DIR=$HOME/curvine CVTEST_DIR=$PWD RUNS_DIR=$PWD/runs \
python3 lanes/main_lane.py --dry-run

# 报告 dry-run（不联网）
python3 tools/render_public_report.py runs \
  --out runs/public-report.md --meta runs/public-report.json
python3 tools/publish_public_report.py \
  --report runs/public-report.md --meta runs/public-report.json --dry-run
```

真实托管 run 后检查：

- `run.json` 通过 schema v3；
- Step Summary 的 version/instance 不再是 `-`；
- artifact 含 `run.json`、suite 证据、`public-report.md`；
- 公开报告无 run_id/hostname/路径/digest/commit；
- test-reports Pages 返回 200，30 天清理未误删。

## 9. 风险

| 风险 | 影响 | 缓解 |
| --- | --- | --- |
| 托管 runner 磁盘/时间不足 | 构建或 nextest 被 OOM/超时 | 保留 `CARGO_PROFILE_DEV_DEBUG=line-tables-only`、`CARGO_INCREMENTAL=0`、4 jobs；观察首次真实 run 后再调 |
| 镜像 digest 漂移 | 结果不可复现 | 只用 digest；`build_image` 仅手动验证，并在 run.json 标 `local` |
| known baseline 漂移 | 误把 new 当 known | 每次变更基线走 review；报告列出 stale entries |
| dispatch token 权限过大 | 公开仓库被写入非报告内容 | 细粒度 token 只授予 test-reports 的 Contents 读写；ingest 侧再做内容校验 |
| 报告日期时区 | Hugo 跳过未来文章 | 用 UTC 日期；生成后校验 `date <= today` |
| schema v3 reader 不兼容 | 旧消费者读不了 | 新字段可选；保留 v1/v2；先写后读 |
| 同一天多次 run | 报告覆盖 | 约定覆盖最新；文件名固定；不追加重复文章 |

## 10. 明确不做

- 不把原始 `run.json`、日志、artifact 上传到公网。
- 不在仓库里保存 token、kubeconfig、密码。
- 不改 cvdeploy manifest/cluster v1 契约。
- 不在没有明确授权时 push 到任何远端。
- 不把 test-reports 的站点源码放进 cvtest 主树。

## 11. 参考

- `docs/container-lane.md`：触发、镜像、缓存、artifact、失败语义
- `docs/deploy-contract.md`：cvdeploy 生命周期与退出码
- `docs/compatibility.md`：build_dir 与 V2 决议
- `schemas/run.schema.json`：run.json v3（v1/v2 仍可读）
- `.github/workflows/container-nightly.yml`：当前唯一 GHA 入口
- `lanes/main_lane.py` / `lanes/main_lane_container.sh`：host/container 两半
- `tools/render_run_summary.py`：Step Summary 渲染
- `/data/curvine-dev/.agents/skills/cv-test-report/SKILL.md`：公开报告格式与
  脱敏规则的来源
