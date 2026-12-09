# 第二阶段方案：工具模块化、并行容器与 Agent 链路

> 状态日期：2026-12-09。承接 [phase1-status.md](phase1-status.md) 第 6 节。
> 分支 `feat/gha-container-lane`，在 fork `szbr00/cvtest` 开发，暂不向主仓库推送。

## 1. 目标与已确认前提

第二阶段四个目标：

1. 测试模块解耦：单模块可独立测试，避免单一模块错误拖累全量；支持并行容器。
2. 扩展容器化测试内容：故障注入、Curvine CI、xfstests、CVbench 及后续测试集。
3. 容器调度迁移到内部云资源，GitHub Actions 保留为社区版入口。
4. Agent 调度链路：测试相关 skill 迁入 cvtest，agent 自主规划测试路径、并行拉起
   容器、聚合结果并产出报告。

已确认的边界：

- **模块粒度 = 测试工具**（`ltp`、`nextest`、`perf`、`xfstests`、`cvbench`、
  `chaos`…），而不是产品组件。plan 里按工具选择，工具内部再选 suite。
- **推进顺序**：先本地打通 1、2、4；3（迁云）等其他链路稳定后再做，本阶段只
  冻结后端接口、不做实现。
- **Agent 运行时**：Qoder agent 定时任务触发；实现上保持“skill 文本 + 确定性
  CLI”两层，CLI 是唯一契约，未来换运行时不需要改 skill 语义。
- 内部云形态未定，后端适配层同时为 Docker 主机与 K8s Pod 预留。

## 2. 现状与差距

| 能力 | 现状 | 第二阶段目标 |
| --- | --- | --- |
| 执行单元 | `lanes/main_lane.py` 顺序跑 8 个 suite，每次都是整晚计划（[main_lane.py:770](file:///data/cvtest-migrate/lanes/main_lane.py#L770)） | 工具模块可单独执行：`run --module ltp --suite …` |
| nextest/perf | 硬绑第一个容器（[main_lane.py:776](file:///data/cvtest-migrate/lanes/main_lane.py#L776)），单模块验证也付 21 分钟 nextest | 独立 job，按需启用 |
| 构建 | 每个容器都重跑增量构建，共享 `build/dist` 靠全局锁串行化（[main_lane.py:763](file:///data/cvtest-migrate/lanes/main_lane.py#L763)） | 每个 lane 构建一次并按 commit 缓存，每容器取可写副本 |
| 并发 | 无；容器命令直接拼在 host 脚本里（[main_lane.py:420](file:///data/cvtest-migrate/lanes/main_lane.py#L420)） | DAG 调度 + `--concurrency` |
| 工具面 | 只有 ltp；xfstests/CVbench 为 README 中的 roadmap | 每个工具一个模块目录 + runner |
| 中间契约 | 只有 per-suite `run.json` v3 | 新增 `plan.json`（输入）与 `lane.json`（聚合输出） |
| Agent | 测试 skill 在 curvine 仓库，归因靠本机 agent 手工补 | skill 迁入 cvtest，链路可被定时任务全自动驱动 |
| 调度后端 | 只有 GitHub Actions + 本机 docker | 后端接口冻结，Docker 先实现，K8s 后补 |

## 3. 目标架构

```text
   Qoder 定时任务 ──加载──> .agents/skills/cv-test-*  (plan / run / report)
                               │ 只调用 CLI，不解析日志
                               v
                    cvtest plan | run | report   (确定性 CLI)
                               │
                    orchestrator（本仓库新目录）
              plan.json ──> DAG 调度 ──> 并发容器 ──> run.json × N ──> lane.json
                               │
                    backend 接口（JobSpec）
                    ├─ docker_local（本阶段实现，GHA/工作站共用）
                    └─ k8s（延后，内部云）

   模块目录：modules/<tool>/module.json + container.sh + suites/
```

### 3.1 模块注册（`modules/<tool>/module.json`）

每个工具声明自己需要什么，orchestrator 不再内置工具知识。已注册 `ltp`、
`nextest`、`perf`；工具模块示例：

```json
{
  "schema_version": 1,
  "module": "nextest",
  "kind": "test",
  "runner": "cargo-nextest",
  "deploy": false,
  "build": ["core"],
  "budget": 7200,
  "max_parallel": 1
}
```

suite 类模块额外声明 `"suites"` 与 `"suite_budgets"`（见
`modules/ltp/module.json`，与第一阶段 8 个 suite 及其预算一致）。

### 3.2 三个契约

- **`plan.json`（输入）**：revision（public repo + commit）、模块与 suite 选择、
  job DAG、每个 job 的预算、镜像、`max_parallel` 与并发上限。确定性产物：
  同样输入字节一致，digest 标识一晚的工作。
- **`run.json` v3（不变）**：每个 suite 一个，容器内由 cvdeploy 写，保持现契约。
- **`lane.json`（新增，聚合）**：
  `{"schema_version": 1, "status": "completed|known_failures|failed|empty",
  "jobs": [{"name", "tool", "suite", "status", …}]}`。报告链路继续消费
  per-suite `run.json`，`lane.json` 供 Step Summary 与 agent 决策使用。

> `schemas/` 由链侧维护。`plan.json` schema 默认落 `schemas/plan-v1.json`，
> 需与链侧确认后再定稿；确认前校验逻辑放 `orchestrator/plan.py`，不占共享目录。

### 3.3 环境与编译产物的分层复用

分三层，只有第二层需要新建：

**第一层：环境（已在用，保持）**

- 镜像按 digest 固定，镜像层本身可复用。
- cargo registry、rustup 主目录挂主机缓存（[main_lane.py:466](file:///data/cvtest-migrate/lanes/main_lane.py#L466)）。
- `/workspace/target` 随 repo 挂载，增量编译缓存跨容器、跨 lane 保留。

**第二层：编译产物（lane 级一次）**

- 新增 `build` job：完成限定构建，产物落 `runs/<lane>/artifact/dist`，写
  `build.json`（commit、image digest、dirty、构建参数）。
- 按 `commit + image digest + 构建参数` 做内容寻址缓存
  （`runs/build-cache/<key>/`）：同一 commit 再次测试任意模块时直接命中，
  build job 退化为校验，这是“复用之前容器编译产物”的主要收益。
- suite job 不再执行 `make build`，只做 deploy + suite + teardown。
- `cargo target` 只允许 build job 与 nextest job 写；DAG 里让 nextest 依赖
  build，避免两个 job 并发抢 cargo 的 target 锁。若 `cargo nextest` 支持
  `--no-run`（需验证），可由 build job 预编译测试二进制，nextest job 只执行。

**第三层：部署（不可跨容器复用）**

- `build_dir` 是原地使用，deploy 会写 `dist/conf/curvine-cluster.toml`
  （[lifecycle.py:455](file:///data/cvtest-migrate/cvdeploy/lifecycle.py#L455)），
  所以 artifact 不能直接只读挂载。
- 每个 suite job 从 artifact 生成私有可写副本（`cp -a --reflink=auto`，
  同文件系统下近似零拷贝；否则普通复制，dist 仅含二进制与 conf），容器挂载
  自己的副本，deploy 写入互不影响。
- 集群进程、端口、`/dev/fuse` 状态都绑定容器生命周期，deploy/teardown 必须
  每容器一次；这不是浪费，而是失败隔离的代价。

并发受主机 CPU/内存/磁盘约束，默认 `--concurrency 2`，可环境变量覆盖（本机
有 oomd 击杀风险，见第 6 节）。磁盘预算按 `artifact × 并发数` 计算，reflink
不可用时需预留普通副本空间。

### 3.4 失败隔离

- nextest、perf、各工具都是独立 job：一个失败只把该 job 标红，lane 状态为
  “部分失败”，其余 job 继续跑完并出报告。
- 状态分类沿用第一阶段五类（构建/部署/suite/源码测试新增回归/known 基线），
  扩展为 per-job 归因。

### 3.5 M0 冻结契约（已落地 2026-12-09）

```bash
./cvtest plan --module ltp --suite ltp:posix-cv-smoke --commit <40-hex> [--out plan.json]
./cvtest plan --check plan.json
./cvtest lane run --plan plan.json --dry-run
./cvtest lane report --runs runs/ --out lane.json
```

单 suite 的 `plan.json` 示例：

```json
{
  "schema_version": 1,
  "revision": {"commit": "<40-hex>"},
  "image": null,
  "concurrency": 2,
  "modules": ["ltp"],
  "jobs": [
    {"id": "build", "kind": "build", "module": null, "deploy": false,
     "depends_on": [], "budget": 3600, "max_parallel": 1, "image": null,
     "targets": ["core", "fuse"]},
    {"id": "ltp:posix-cv-smoke", "kind": "suite", "module": "ltp",
     "deploy": true, "depends_on": ["build"], "budget": 1800,
     "max_parallel": 2, "image": null}
  ]
}
```

规则：

- 恰好一个 `build` job（id 固定为 `build`，无依赖），其他 job 显式依赖它；
- suite job 的 id 就是 `tool:name`，必须由所选模块声明；nextest/perf 各一个 job；
- `concurrency` 取 1..32；同一模块同批容器数受该 job 的 `max_parallel` 限制；
- `revision.commit` 必须是 40 位小写十六进制；plan 字节稳定，digest 可复算；
- `image` 可缺省（只生成/检查 plan），但真正拉起容器时必须是 digest：
  `<ref>@sha256:<64 hex>` 或 `sha256:<64 hex>`；tag 在校验期即被拒绝
  （cvdeploy 的 manifest 契约）；
- `lane run --dry-run` 只输出启动波次，真正拉起容器在 M1；
- 校验与调度在 `orchestrator/`，单测 `tests/test_orchestrator.py`；旧
  `cvtest run`、`main_lane.py` 与 workflow 均未改动。

## 4. 里程碑

### M0 契约与骨架

- `orchestrator/`：`plan`（生成/校验）、`lane run`（DAG + 波次）、
  `lane report`（聚合）。
- `modules/` 目录与 ltp/nextest/perf 三个现有能力的模块声明。
- 单测覆盖 plan 校验、DAG 拓扑、并发上限、lane.json 聚合。
- **验收**：`cvtest plan --module ltp --suite ltp:posix-cv-smoke --commit X`
  输出可复现的 plan.json；旧 `main_lane.py` 保持可用，workflow 不变。
- **状态（2026-12-09）**：已落地，单测全绿；契约见 3.5。

### M1 解耦与并行（本地 docker）

- build-once + artifact 挂载；suite 容器并行；nextest/perf 改为独立 job。
- `--concurrency`、资源上限（可选 `--memory`/`--cpus`）、`lane.json` 聚合与
  Step Summary。
- **验收**：
  - 只跑 `ltp:fs_perms_simple` 时不再触发 nextest/perf，墙钟显著低于当前整晚；
  - 两个 suite 并发执行，各自 `run.json` v3 不变、证据目录互不干扰；
  - 默认 nightly plan 的覆盖与现状等价（8 个 LTP suite + nextest + perf）。
- **状态（2026-12-09）**：执行器已落地（`orchestrator/executor.py`、
  `artifact.py`、`backends/docker.py`，`lane run` 不再要求 `--dry-run`）。
  build job 产出按 `commit+image+targets` 内容寻址的 dist，每个 job 拿独立可写
  副本并以 `SKIP_BUILD=1` 起容器；wave 并发受 `concurrency` 与模块
  `max_parallel` 约束；单 job 失败不终止其他 job；`run.json` 的 `passed`
  归一为 `completed` 写入 `lane.json`。未接 runner 的模块（nextest/perf）在
  M2 runner 到位前显式失败，不会伪装成跳过/通过。
  **本机真实验收（2026-12-09，`curvine/curvine-tests` 本地镜像 +
  `/data/curvine-smoke@dec55ca3`）**：单 suite `ltp:fs_perms_simple`
  18/18 通过（部署 57ms、readiness 33.6s、suite 0.3s）；双 suite 并发
  `fs_perms_simple` 18/18 + `fs_bind` 95/95 同时段完成，二者 `run.json`
  独立、缓存副本未被改写；第二次运行 `build` 缓存命中、不起容器。
  **这一轮暴露并修复的契约缺口**：job 目录含 `:` 导致 `docker -v` 解析失败；
  容器 Python 缓冲导致失败日志为空；镜像缺 `ip` 时 `dnf` 无上限挂起
  （现每包管理器 30s）；build 容器以 root 跑 `make build` 未设
  `safe.directory`，产物 `commit=unknown`（并在缓存命中时校验
  `package_version`/commit）；重跑复用上一轮 `run.json` 造成假绿
  （现每次先清证据）；`SKIP_BUILD` 下仍探测 `rustc -Vv` 导致每容器重装
  rustup（现记 `prebuilt`）；cvdeploy 要求 digest，plan 校验已提前拦截 tag。
  **待办**：nightly 11-job 全量实跑；`--memory`/`--cpus` 与 Step Summary；
  `lane run` 期间不要编辑宿主机挂载的 `/lane` 脚本（bash 会读到改动后的
  文件，后续可改为按 plan 快照脚本）。

### M2 工具模块扩展

按依赖顺序：

1. **xfstests**：固定上游版本；`modules/xfstests/` 提供安装/容器脚本；只启用
   FUSE 上可运行的 generic 组，内核模块/loop/procfs 类标签进排除集，沿用
   `suites/<tool>/` 约定与 known-failure 分类。
   - **状态（2026-12-09）**：pin `v2026.12.07`
     （commit `51346b3…`，已对上游 tag 解引用校验），
     `tools/xfstests/install-xfstests.sh` 装机并写版本标记；
     `suites/xfstests/fuse-exclude.txt` 为规则集、`generic-fuse.txt` 为冻结的
     166 条清单，`modules/xfstests/runner.py` 用同一规则复算并逐条对齐；
     解析 `./check` 汇总段输出与 LTP 同形的 per-suite JSON。
     `cvtest run` 已按 `--suite xfstests:*` 分发到该 runner（参数含
     `--xfstests/--scratch/--fuse-subtype/--mount-options`），executor 把
     xfstests 与 LTP 一起路由到同一个 suite 容器入口；容器脚本在
     `SUITE=xfstests:*` 时尝试装依赖/编译 xfstests，并生成
     `/sbin/mount.fuse.curvine`（指向 build/dist 里的 `curvine-fuse`）。
   - **本机实跑（2026-12-09，`curvine/curvine-tests` 固定镜像）**：build 缓存
     命中，xfstests 容器完成部署后停在 runner 的环境检查上：镜像缺
     `libacl-devel`（configure 硬依赖 `sys/acl.h`），dnf 源不可达，payload 以
     `check not executable`/rc=2 收尾，run.json 记 `aborted/suite_aborted`，
     lane 判红——分发、证据与失败归因都按预期落盘。这一轮还修了两个坑：
     dnf 忽略 SIGTERM 导致 `timeout` 不生效（改为 `timeout -k`），
     `--mount-options` 默认值以 `-o` 开头被 argparse 当选项（改用 `=` 形式）。
   - **待办**：镜像补齐 autoconf/automake/libtool/pkg-config/m4、
     libuuid-devel、libacl-devel、xfsprogs-devel、xfsprogs/xfs_io、bc、attr
     （RPM 可从 dl.rockylinux.org 直接取，dnf 源在本机不可用）；当前每个容器
     都要重编 xfstests，镜像补齐后应改为预装；`mount.fuse.curvine` 与
     `/dev/fuse` 的真实挂载仍待验证；10800s 预算需真实计时校准。
2. **cvbench**：场景 manifest（curvine-cli bench + fio），替代当前只报数的
   perf profile；`--small-file-count` 等参数进场景定义，解决第一阶段
   perf metadata 超时。
3. **chaos（故障注入）**：容器内自建集群，场景声明式（kill master/worker、
   tc 网络分区、磁盘满、时钟偏移），断言恢复与一致性；作为独立模块，默认
   不进 nightly，先手动/周级触发。
4. **Curvine CI**：待确认具体范围（curvine 仓库哪些测试与门禁）。初版倾向
   接入 cargo nextest 全量 + fmt/clippy 门禁，作为 `module: curvine-ci`。
   - **状态（2026-12-09）**：现有 `nextest` 模块已独立成 job，不再寄生在
     LTP suite 容器里。executor 用 `lanes/nextest_container.sh` 起一个无集群、
     非 privileged 的容器；`lanes/nextest_run_json.py` 先铺 v3 `run.json`
     骨架，再复用 known-failures 分类与 `nextest_merge.py` 合并。
   - **本机实跑（2026-12-09）**：`core` 构建一次后，nextest job 跑完
     workspace 4020 个用例（4009 通过、11 个已知失败、0 新增），
     `run.json` 通过 schema 校验，状态 `known_failures`，lane 判绿；
     与第一阶段基线一致。构建与测试分属两个容器，验证了模块独立调度。
   - **待办**：`fmt/clippy` 门禁尚未纳入；nextest job 目前用
     `ci-no-ufs`/fault-injection 默认 profile，等 plan 契约能携带模块参数后
     再下沉到 plan；首跑暴露的 `finished_at` 回填缺 `/cvtest` 路径，已改为
     显式 `sys.path` 并加了脚本级测试。
5. **验收**：每个模块可单独运行并可按需并入 nightly；报告按 `tool` 分组；
   known-failure 基线支持 per-tool。

### M3 Agent 链路（本地 Qoder 定时任务）

- 迁入/新增 skill 到 cvtest `.agents/skills/`（遵循 `cv-` 前缀、AGENTS.md
  注册、符号链接约定）：
  - `cv-test-plan`：读取请求（repo/commit/模块/变更范围），查 public 仓库，
    生成 plan.json（含按变更路径选模块）；
  - `cv-test-run`：调用 `cvtest run --plan`，监控、失败续跑、收集证据；
  - `cv-test-report`：从 curvine 迁入，调用链侧脱敏渲染/发布工具；
  - 故障注入流程文档化（可并入 `cv-test-run` 或独立 skill）。
- 链路：public 仓库 + 开放镜像 → plan → 并行容器 → run.json/lane.json →
  known-failure 判定 → 脱敏报告 → 预览/发布。
- 边界：凭据手工预置、不进会话；报告仍只经 sanitized dispatch 发布；归因
  保持本机 agent 的 B 方案，CI 不接外部模型端点。
- **验收**：一次定时任务能从“curvine 某 commit”走到“预览报告”，除预置凭据
  外无人工步骤；dry-run 可重放。

### M4 内部云适配（延后）

- M0 冻结的 backend 接口实现第二个适配器（K8s Pod 或 Docker 主机池，按内部
  云最终形态定）。
- 前置条件：内网镜像同步、特权/FUSE 设备策略、缓存卷方案、去掉 lane 核心对
  `GITHUB_*` 环境的依赖（仅留在 GHA 后端）。
- GitHub Actions 保留为社区版入口：workflow 收敛为“checkout + 调用同一
  `cvtest run`”，不再内含调度逻辑。

## 5. 与现有边界的关系

- **链侧共享文件**：`schemas/`、`tools/render_public_report.py`、
  `tools/publish_public_report.py`、`tools/aggregate_runs.py` 归链侧。方案对
  它们只做消费；plan schema 与多工具报告分组需要链侧确认，单独提交。
- **共用检出**：新代码主要落新目录（`orchestrator/`、`modules/`、
  `.agents/`），对 `lanes/main_lane.py` 的改动最小化，提交前按路径显式 add。
- **第一阶段待办承接**：perf metadata 超时并入 M2 cvbench；2 条 stale 基线
  与 `setxattr03` 定性放在 M1 首个轻量重跑里顺手清掉。

## 6. 风险

1. **并行资源**：本机内存紧张且有 oomd 击杀风险；默认并发 2，压测后再放开。
   磁盘上 artifact + 各容器 target 缓存需要预算。
2. **xfstests 适配面**：大量用例依赖 loop/mount/内核模块，FUSE 上只是 TCONF；
   需按组筛选，避免“跑了很久全是 skip”。
3. **chaos 预算**：集群启停 + 故障恢复场景墙钟长，默认不进 nightly。
4. **Agent 漂移**：skill 文本易与实现脱节，CLI 的 `--json` 输出是唯一契约，
   skill 里只写调用方式与判定标准。
5. **报告多工具化**：Portal/报告按 `tool` 分组是链侧契约，测试侧先保证
   `run.json` 字段不变，避免双端同时改。

## 7. 待确认

1. “Curvine CI”具体指 curvine 仓库 workflow 中的哪些测试与门禁？
2. xfstests 目标版本，以及 FUSE 上允许的组范围（是否只要 generic）。
3. CVbench 的定义：cvtest 自带场景集，还是直接以 `curvine-cli bench` 场景
   为准。
4. 工作站可接受的并发上限与内存/磁盘预算。
5. 开放镜像的来源与 digest 固定策略（社区版用公开镜像，内部版走内网同步）。
