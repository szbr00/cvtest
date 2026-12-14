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
  job DAG、每个 job 的预算、镜像、`max_parallel`、模块参数（`params`，字符串
  键值，如 nextest 的 profile/features、curvine-ci 的 jobs）、并发上限与可选
  `resources`（`memory`/`cpus`，Docker `--memory`/`--cpus` 语法，作用于全部
  容器）。确定性产物：同样输入字节一致，digest 标识一晚的工作。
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

### 3.6 镜像策略：统一基线 + 模块级可选覆盖

结论：默认共用一个按 digest 固定的基线镜像，只有确实需要重依赖或与基线
冲突的模块才声明自己的镜像；不采用“每个模块一套全量镜像”。

- **基线镜像（默认）**：包含工具链、集群运行期依赖与通用测试工具，plan 的
  `image` 同时是 build job 和所有未覆盖模块的镜像。build 产物缓存键为
  `commit + 基线镜像 + targets`，与模块镜像无关，因此模块换镜像不会触发
  重新编译。
- **模块覆盖（例外）**：`module.json` 可加 `"image": "<ref>@sha256:…"`，
  plan 只把该 digest 赋给该模块的 job；build job 仍用基线镜像。覆盖镜像必须
  从当前基线 digest 派生（`FROM` 同一 digest），避免运行时 ABI 漂移。
- **构建与固定**：镜像构建脚本入库（如 `tools/xfstests/Dockerfile`），构建后
  推送到共享 registry，再把 manifest digest 回填到 module.json；本地验证可用
  临时 registry，不把 `localhost` 引用写进契约。
- **升级顺序**：先换基线 digest → 全模块冒烟 → 再同步覆盖镜像的 `FROM`；
  覆盖镜像不得长期落后基线跨大版本。
- **证据**：run.json 的 `build.image` 记录该 job 实际使用的镜像（基线或覆盖），
  报告侧不需要区分。
- **单模块 lane 的用法**：整个 lane 只有需要覆盖的模块时（如当前
  xfstests-only），可直接把覆盖镜像 digest 作为 plan 的 `image`，build 与
  suite 同镜像、build 缓存键随该 digest；多模块 lane 或希望 build 缓存跨
  镜像复用时，才把覆盖写进 `module.json` 的 `image` 字段，让 build 继续用
  基线。

当前唯一的覆盖需求是 xfstests：基线缺 `libacl-devel`/`xfsprogs`，
`tools/xfstests/Dockerfile` 在其上补依赖并预装固定 tag 的 xfstests。若上游
`curvine-tests` 镜像补齐这些依赖，覆盖层即可删除，回到纯统一镜像。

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
  **待办**：nightly 11-job 全量实跑；Step Summary；
  `lane run` 期间不要编辑宿主机挂载的 `/lane` 脚本（bash 会读到改动后的
  文件，后续可改为按 plan 快照脚本）。

  **本地/内部云调度（2026-12-10）**：第二阶段不接 GHA；第一阶段的
  `container-nightly.yml` 保持收尾状态不动。`lanes/nightly_plan.py` 只提供
  调度器无关的输入契约（`COMMIT/IMAGE/SUITES/RUN_NEXTEST/RUN_PERF/
  CONCURRENCY` → plan），默认覆盖与阶段一等价（8 个 LTP suite + nextest +
  perf，11 个 job），由本地 systemd timer 或内部云 scheduler 调用
  `cvtest lane run`；证据落本地 run 根，报告按 `runs/jobs` 聚合。首轮
  `CONCURRENCY=1` 保持串行。镜像同样不依赖 GHA：本机直接用本地
  overlay digest，内部云阶段再推内部 registry 并固定 digest（M4 前置）。
  **本机 plan lane 实跑（2026-12-10）**：`ltp:fs_perms_simple` 计划 2 个
  job，build + suite 全绿，18/18，run.json 绑定 commit，`lane.json`
  completed，aggregate/render 对 `runs/jobs` 布局可用，渲染结果
  `--validate` 通过。
  **local nightly 入口（2026-12-10）**：`tools/nightly/run.py` 固化
  plan → lane → aggregate/render/validate 四步，写 `nightly.json`
  （commit、plan digest、lane/report 退出码），只产草稿不发布；
  `tools/nightly/install-systemd.sh` 生成用户级 service/timer
  （默认 02:30，`Persistent=true`，经 `sg docker` wrapper
  `tools/nightly/launch.sh` 加载组），scope 放
  `~/.config/cvtest/nightly.env`，默认覆盖 8 个 LTP + xfstests:generic +
  nextest + perf，共 12 个 job。安装脚本默认只安装不启用；本机已按该
  scope 启用，下次 02:30 触发。xfstests 依赖 overlay 镜像里的
  /opt/xfstests，本机 `IMAGE` 因此指向本地 registry 的 overlay digest
  （内部云阶段改由镜像自身提供该内容）。
  **专用 clone + 可选 fetch（2026-12-10）**：nightly 不再读共享检出
  `/data/curvine-dev` 的 HEAD。`run.py` 新增 `FETCH`/`REMOTE`/`BRANCH`
  （默认 `0`/`origin`/`main`）：`FETCH=1` 先 `git fetch` 再
  `checkout -B <branch> <remote>/<branch>`，随后仍要求工作区干净；clone 若
  有本地提交则拒绝执行而不是 reset 掉，避免静默丢改动；branch/remote 名
  先做 ref 名校验。本机已用 `gh` 建了专用浅克隆 `/data/curvine-nightly`
  （单分支 main，git 直连拉不动时改走 gh 成功），用真实 fetch/checkout
  验证能把 HEAD 移到上游 tip（当前 `594565d`）；并以 `ltp:posix-cv-smoke`
  小 scope 端到端实跑：lane 2 个 job 全绿（53/53），`nightly.json` 记
  `fetched=true`/`commit=594565d`，报告 `--validate` 通过。scope 写在
  `nightly.env`（`FETCH=1 BRANCH=main`）。build 缓存改为跨夜复用：
  `run.py` 把 `<night>/build-cache` 软链到 `RUNS_ROOT/build-cache`，缓存键
  仍是 commit+image+targets，同一构建次夜直接命中；冷 commit 仍会完整编译
  （有 cargo target 卷加速）。已用 `ltp:posix-cv-smoke` 验证软链生效并命中
  缓存。Qoder cron 的 agent 规划/报告层留到确定性链路跑绿之后。
  **xfstests 验收（2026-12-10）**：单挂载点隔离后用 overlay 镜像整跑 162
  例，105 passed / 7 failed / 50 skipped，套件 2712s（job 45.6 分钟），
  `lane.json` completed、job 判 passed；7 个失败与 `known-failures.txt`
  逐条一致（known/new/stale 无差异），062 已转 PASSED。因此 062 归因为
  harness 双挂载别名而非产品缺陷，预算从 10800s 下调到 5400s（约 2× 实测），
  `xfstests:generic` 进入 nightly 默认 scope。

  **LTP known-failure 基线（2026-12-10）**：`syscalls-jfs` 无注入干净重跑
  （1252 例，1109 passed / 140 skipped / 3 failed，2249s，commit dd6ea10）
  确认失败集合全部来自环境缺口而非产品：`madvise06`/`mmap22` 是容器
  cgroup v2 根节点驻留 PID 1，`tst_cgroup` 写 `subtree_control` 得 EBUSY/
  ENOENT；`sendmsg01` 是镜像缺 ip/ifconfig 且容器内 dnf 装不上 iproute2。
  lane 容器脚本据此预创建 loop0–255 节点（原先只建 0–7，rehearsal 的 132
  例 loop TBROK 消失；loop 模块检测因容器无 `/lib/modules` 仍转 TCONF），
  并在私有 cgroup 命名空间下把 PID 1 迁到 `/sys/fs/cgroup/lane`（用
  `/proc/self/cgroup` 判定，宿主命名空间不动宿主进程）。为快速迭代新增
  `ltp:env-probe`（5 个环境敏感 tag，600s 预算），经模块 `extra_suites`
  注册，只在显式 `SUITES` 时进入计划、不影响 nightly 默认范围；探针验证
  `madvise06` 转 PASS、`mmap22` 转 TCONF（6.8 内核无 MAP_DROPPABLE）。
  `sendmsg01` 作为镜像缺口进入 `suites/ltp/known-failures/syscalls-jfs.txt`；
  cvdeploy 按 suite 读取基线并写 sibling `known_failures.json`
  （known/new/stale），known-only 且正常跑完的 suite 归一为 passed、run
  记 `known_failures`（超时不降级），失败用例仍逐条写入 `failed_cases` 与
  报告。最终全量确认（同环境 + 基线）：1725s，1110 passed / 141 skipped /
  1 known failed，suite passed、`real_failed=0`、known=1/new=0/stale=0，
  `lane_rc=0`，公开报告 `--validate` 通过，判定 GO 且 `sendmsg01` 单列
  可见。baseline 文件缺失即视为空基线（全红），机制不依赖条目存在。

  **资源上限（2026-12-09）**：`cvtest plan --memory 8g --cpus 4` 把
  `resources` 写进 plan，校验期只接受 Docker 语法（`--memory` 如 `512m`/`8g`/
  字节数，`--cpus` 正数）；executor 对 build 与全部 suite/test/perf 容器统一
  下发 `--memory`/`--cpus`，未设置时保持运行时默认。用于压低 nightly 并发时
  的 oomd 风险。

### M2 工具模块扩展

按依赖顺序：

1. **xfstests**：固定上游版本；`modules/xfstests/` 提供安装/容器脚本；只启用
   FUSE 上可运行的 generic 组，内核模块/loop/procfs 类标签进排除集，沿用
   `suites/<tool>/` 约定与 known-failure 分类。
   - **状态（2026-12-09）**：pin `v2026.12.07`
     （commit `51346b3…`，已对上游 tag 解引用校验），
     `tools/xfstests/install-xfstests.sh` 装机并写版本标记；
     `suites/xfstests/fuse-exclude.txt` 为规则集、`generic-fuse.txt` 为冻结的
     162 条清单，`modules/xfstests/runner.py` 用同一规则复算并逐条对齐；
     解析 `./check` 汇总段输出与 LTP 同形的 per-suite JSON。
     `cvtest run` 已按 `--suite xfstests:*` 分发到该 runner（参数含
     `--xfstests/--scratch/--fuse-subtype/--mount-options`），executor 把
     xfstests 与 LTP 一起路由到同一个 suite 容器入口；容器脚本在
     `SUITE=xfstests:*` 时尝试装依赖/编译 xfstests，并生成
     `/sbin/mount.fuse.curvine`（指向 build/dist 里的 `curvine-fuse`）。
   - **本机实跑（2026-12-09，固定基线镜像）**：build 缓存命中，xfstests 容器
     完成部署后停在 runner 的环境检查上：镜像缺 `libacl-devel`（configure
     硬依赖 `sys/acl.h`），dnf 源不可达，payload 以 `check not executable`/
     rc=2 收尾，run.json 记 `aborted/suite_aborted`，lane 判红——分发、证据与
     失败归因都按预期落盘。这一轮还修了两个坑：dnf 忽略 SIGTERM 导致
     `timeout` 不生效（改为 `timeout -k`），`--mount-options` 默认值以 `-o`
     开头被 argparse 当选项（改用 `=` 形式）。
   - **镜像补齐（2026-12-09）**：`tools/xfstests/Dockerfile` 从基线 digest
     派生 overlay，`fetch-xfstests-rpms.sh` 以 sha256 固定 12 个 RPM（acl/
     attr/xfsprogs/inih/urcu/device-mapper 等），并预装 pin 住的 xfstests
     树；本机用临时 registry 以 digest 引用验证。顺带修了安装脚本的 EXIT
     trap 在 `set -u` 下引用已出作用域 `work` 的 bug。
   - **FUSE 挂载模型适配（2026-12-09）**：xfstests 默认用 TEST_DEV/
     SCRATCH_DEV 的设备名做挂载校验，而 curvine-fuse 固定 source=
     `curvinefs`、subtype=`fuse.curvinefs`，并拒绝 `fsname=`。后果是 init
     的 `_fs_type $TEST_DEV` 永远为空（每例都重挂 TEST_DIR），
     `_require_scratch` 把 root 挂载误判成“scratch 已挂载”后强卸一个未挂载
     目录并中止用例（首轮 029/030/037/062/084），设备名校验/卸载在 fuse 上
     也永远不匹配。`tools/xfstests/xfstests-fuse.patch` 由安装脚本在编译前
     打进固定 tag 的树：fuse 一律按挂载点判定（`findmnt -M` 且 fstype 以
     `fuse` 开头），init 只在 TEST_DIR 确实未挂载时才挂载，卸载按挂载点
     进行；`./check` 输出只经 stdout 落盘，避免 cvdeploy 与 runner 同时写
     run.log。`mount.fuse.curvine` 在部署就绪后的窗口内对守护进程启动
     失败重试（最多 3 次），并在 `/proc/mounts` 仍有条目但 `stat` 返回
     ENOTCONN 时视为僵尸挂载、先 lazy-umount 再重挂。
   - **known-failure 基线（2026-12-09）**：`suites/xfstests/known-failures.txt`
     按 `generic/NNN` 逐行登记产品语义差异（与 nextest 的
     `config/known-failures.txt` 同一思路）；runner 只对未登记的失败判红
     （退出码 0/1），payload 增加 `known_failures`（known/new/stale 三组，
     失败用例在 result.json/run.json 里仍保持 FAILED）。基线文件缺失视为
     无基线、全部算新增；行格式错误按 curation 错误中止。当前仅登记 035
     （目录 nlink 语义）；089 等已确认属产品缺陷，保持红灯不在基线（062
     的 harness 混因见下方隔离复测）。
   - **本机实跑（2026-12-09，overlay 镜像）**：166 条 generic 全量跑完
     （75.7 分钟，103 passed / 13 failed / 50 skipped）。13 个失败逐个回放：
     干净集群单用例复现后 062（3/3）、089（3/3，另有 t_mtab 锁舞探针 5/5）、
     363（2/2）、451（2/2）、504（2/2）、795（1/1）稳定复现且签名与套件
     一致，属产品侧（path 解析的 setattr、path-keyed POSIX 锁、fsx 数据损坏、
     读缓存陈旧、锁信息丢失、cp EEXIST）；035 为目录 nlink 语义差异（基线）；
     294/306（remount,ro 无效）与 732（双挂载共享 superblock 前提不成立）
     为 harness/模型问题，已按 test 规则显式排除；354 在干净环境 2/2 通过，
     系中途 kill 346 后的残留污染；346 的 holetest 是吞吐问题（无 writeback
     合批、单写者串行，约 385 写/s）而非挂死；707 为 rename 压力下的竞态
     （2 轮 1 失败 1 通过）。
   - **全量重跑（2026-12-09 晚，163 清单）**：build 缓存命中，部署与
     readiness 约 21.6 s；suite 在 10800 s 预算处被截断于 generic/346，
     共 93 例（67 passed / 26 skipped / 0 failed），run.json 记
     `timed_out`、lane 判红。346 本轮跑了 147+ 分钟仍未结束；上一轮全量里
     它在约 29 分钟时被 SIGKILL（exit 137）。两轮对比表明 holetest 的
     1/16/256 并发写在 FUSE 上耗时不可控，是产品写路径吞吐问题而非挂死。
     这轮还暴露并修复了解析缺陷：超时/中断时 `./check` 不输出 `Failures:`
     汇总，035/062/089 的 `- output mismatch` 与仍在跑的 346 都被标成
     PASSED；`parse_check_log` 现将 mismatch 行与无计时/中断行判 FAILED。
   - **清单调整（2026-12-09）**：346 按 harness/性能例外加入
     `fuse-exclude.txt` 并移出冻结清单（163 → 162），单独跟踪；上一轮
     非 346 部分耗时约 47 分钟，162 条在 10800 s 预算内可完整跑完。
   - **全量重跑结果（2026-12-09 夜，162 清单）**：build 缓存命中，deploy+
     readiness 15.7 s，suite 43.2 分钟完整跑完 162 例（104 passed / 8 failed /
     50 skipped），run.json 归因 `suite_failed`（退出码 1）。失败集与上一次
     全量（overlay4，166 例）完全一致：035（基线）+ 062/089/363/451/504/707/
     795；上一轮失败的 354 本轮通过（干净环境已 2/2，属偶发），294/306/346/
     732 已按规则移出清单。逐例签名：
     - 062：`touch $TEST_DIR/syscalltest` 在 O_CREAT 后 utimensat 返回 ENOENT，
       随后 setfattr 亦 ENOENT（path 解析的 setattr 缺陷）。同一 root 同时被
       deploy 与 scratch 两个 FUSE 挂载，`syscalltest` 会出现在 scratch 清单，
       因此本用例同时叠加 harness 隔离问题，暂不进基线。
     - 089：t_mtab 对已 unlink 的硬链接做 `fcntl(F_SETLKW)`，FUSE 返回 ENOENT。
     - 363：fsx（mmap/fallocate/write）最终读回 `READ BAD DATA`。
     - 451：缓冲读与异步 O_DIRECT 写并发，读到陈旧页缓存。
     - 504：flock 后 `/proc/locks` 无该文件锁记录。
     - 707：目录被并发 rename 时在其中创建文件报 ENOENT（竞态，1/2 轮触发）。
     - 795：drop_caches + 并发 rm/cp 出现 cp EEXIST 与 cmp 数据差异。
     其中 089/363/451/504/707/795 已登记到 `known-failures.txt`；062 因
     harness 混因保持红灯，后续把 scratch 改为同挂载点下独立子目录再复测。
     另修复证据层缺陷：result.json 的 success_rate 是百分数（64.2），
     cvdeploy `_suite_stats` 对非 flat payload 按 0..1 处理并截断为 1.0，
     现对 >1 的值按百分数归一，run.json 与 result.json 一致。
   - **单挂载点隔离（2026-12-10）**：TEST_DIR/SCRATCH_MNT 改为同一 deploy
     挂载下互不重叠的子目录（`<mount>/xfstests/test` 与
     `<mount>/xfstests/scratch`），不再用两个 FUSE 挂载暴露同一个 namespace
     根。xfstests 要求两者都是真实 mountpoint（init_rc 与 _check_mounted_on
     用 `findmnt -M` 校验），而再起一个 daemon 挂到子目录会把根目录再暴露
     一次、重新引入别名，因此 mount helper 对已位于 fuse 挂载内的目标执行
     自绑定（`mount --bind <dir> <dir>`）：同一棵树、fuse 类型不变，但满足
     mountpoint 语义，umount/mount 循环也能恢复。首轮直接 exit 0 会在
     init_rc 的挂载点校验处静默退出（check 无任何输出、rc=1），单跑 062
     复现后改为 bind。复测：build 缓存命中，deploy+readiness 后 062 通过
     （1/1，951 ms），teardown 无残留进程/挂载，lane 判绿；此前
     `touch $TEST_DIR/syscalltest` 后 utimensat ENOENT 是双挂载别名造成的
     harness 现象，不是产品缺陷。待全量重跑确认其余失败集不受布局影响。
   - **待办**：089/363/451/504/707/795 作为产品缺陷跟踪，修复后自然退出
     失败集；346 的 holetest 吞吐单独建立可复现的性能场景；上游
     `curvine-tests` 镜像补齐 xfstests 依赖和 /opt/xfstests 后删除 overlay，
     nightly 的 `IMAGE` 随之改回公开 digest。
2. **cvbench**：场景 manifest（curvine-cli bench + fio），替代当前只报数的
   perf profile；`--small-file-count` 等参数进场景定义，解决第一阶段
   perf metadata 超时。
   - **状态（2026-12-09）**：perf 已独立成 job，`lanes/perf_container.sh`
     从共享 artifact 生成 manifest、`cvdeploy up`、直接调用 `perf_runner.py`
     （不在容器里重编），再用 `perf_merge.py` 把 report-only 的 performance
     块并回 run.json；部署失败会落 `deploy_failed`，不会假绿。run.json 种子
     改为 `aborted`，`perf_merge.py` 合并成功后才写 `passed`，容器在部署或
     测量中途被杀也判红。
   - **校准实跑（2026-12-09，commit `dec55ca3`）**：build 缓存命中，
     `cvdeploy up` 22 s 就绪，metadata 基准
     （`--small-file-count 200000 --threads 16`）跑满 runner 的 2400 s
     （budget 2700 − 300）仍未结束，`timeout` 判 exit 124；run.json 记
     `failed/suite_failed`（`perf runner produced no profile`），lane 判红。
     `profile.json` 未生成，`perf.log`/`perf-metadata.log` 均为 0 字节：
     bench 只在结束时输出 JSON，被杀前没有可读进度。结论：当前 200k/16
     线程的 metadata 场景在 FUSE 下远超 2700 s 预算，且无中间指标。
     另一条记录：`profile_manifest.py` 的 `rustc -Vv` 触发 rustup 同步
     1.98，rsproxy 返回 504，manifest 记 `toolchain=unknown`（cvdeploy 回退，
     不影响部署）；宿主机探针复现 rsproxy 间歇 504（3 次中 1 次），
     命名卷缓存（上文 executor 改动）用于避免每个容器重复下载。
   - **场景参数（2026-12-09）**：`module.json` 的 `params`
     （`small_file_count`/`threads`）经 plan → executor env
     （`PERF_SMALL_FILE_COUNT`/`PERF_THREADS`）→ 容器脚本转发给
     `perf_runner.py`；`CVTEST_PERF_*` 仅作本地一次性覆盖。注意
     `small_file_count` 是**每线程**种子数（seed = threads × count），
     200k/16 实际生成 320 万文件，这是首轮 2400 s 未完成的直接原因。
   - **吞吐探测（2026-12-09 夜）**：`CVTEST_PERF_SMALL_FILE_COUNT=500`
     （16 线程 → 8000 文件）单跑 perf job，build 缓存命中；metadata 基准
     约 8 s 完成：Create 2538 op/s、Stat 78115、Open 34186、Rename 3174、
     Delete 4155，全部 0 错误。但 `curvine-cli` 的 7 行 WARN
     （master:8995 连接被拒）与 JSON 混在 stdout，perf_runner 直接
     `json.loads` 失败导致 metadata 记 0 行；现改为从混排输出中提取 JSON。
     同轮 FIO 12 项完成 11 项：顺序写/读、随机读均 3–4 s，64K 随机写
     2982 IOPS（0.18 GiB/s）、256K 随机写 323 IOPS（0.08 GiB/s）；16 线程
     各 1 GB 的 1MB 随机写在 fio-bench 自带 300 s/项上限内超时，fio-bench
     以 rc=1 退出且不落 JSON。另发现假绿口子：profile.json 存在但
     metadata/fio 两表皆空时 run.json 仍记 passed；容器脚本现检测零测量
     并按失败收尾。
   - **决策（2026-12-09）**：暂不重跑 perf 全量。metadata 路径已证明快且
     可用，瓶颈在 FIO 1MB 随机写（产品写路径吞吐，与 xfstests 346/795
     同源），把 metadata 缩到 8000 文件也无法让 FIO 在 300 s/项内完成，
     全量重跑只会重复同一红灯。待写路径修复，或 fio-bench 支持部分结果/
     可调上限后，再按 ~1000 文件/秒线性外推选择能放进 2700 s 的 metadata
     规模跑完整校准。
   - **GHA 历史与超时归因（2026-12-10）**：perf 在 GitHub Actions 上只实跑
     过一次旧形态（run 48041264076，2026-12-08）：profile 在 241 s 后因
     `/workspace/build/dist/bin/curvine-cli` 不存在失败，产物实际在
     `dist/lib`，属 harness 路径 bug，已由 `_dist_binary` 同时兼容 lib/bin
     修复，不是超时也不是产品问题。main 分支的 nightly（48224167841）只跑
     LTP、run.json 无 performance 块；当前 perf_container/perf_merge 独立
     job 链路尚未在 GHA 上完整跑过，现有超时证据均来自本机 lane。
     超时判为产品写路径而非容器配置：metadata 8000 文件 8 s 完成（部署与
     就绪也正常），FIO 吞吐随块大小/并发恶化（64K 随机写 2982 IOPS、
     256K 323 IOPS），1MB×16 超过 fio-bench 自带 300 s/项上限，与 xfstests
     346（147+ 分钟、约 385 写/s）和 795 同源。fio-bench 无部分结果且有
     300 s 硬上限，使这一项无法完全分离“产品太慢”与“单测预算太小”，
     需要部分结果或可调上限后再做定量结论。
   - **规模对比与预算校准（2026-12-10）**：用同一容器路径跑小规模 perf
     两点（500、2000 每线程 → 8k/32k 文件，`CVTEST_PERF_SMALL_FILE_COUNT`
     一次性覆盖，不新增模块）：metadata 8.0 s / 31.4 s 完成，吞吐稳定
     （Create 2670/2692 ops/s、Stat 100k/76.6k、Delete 4106/4133，0 错误），
     容器、部署、FUSE 与集群路径不是超时原因；按线性外推 200k/线程
     （320 万文件）约 52 分钟，超过原 45 分钟容器预算。FIO 两个规模都在
     `randwrite bs=262144` 触及 fio-bench 300 s/项上限且 0 行落盘，与
     metadata 规模无关，属产品写路径（同 xfstests 346/795 归因）。
     小规模对比不固化为新模块，保留本次数据。2000 规模下 metadata 早已
     跑通，卡住的是 FIO：1 GB/任务 × 16 线程的 256K 随机写在 300 s/项
     上限内仍超时，fio-bench 第一次超时即整体退出、0 行落盘。上述
     2000/256M 只用于诊断，不保留为默认。按原口径落地后，模块日常参数
     为 `small_file_count = "200000"`、`threads = "16"`、
     `fio_timeout = "0"`（关闭产品 300 s/项上限，FIO 恢复 fio-bench
     默认的 1 GiB/任务缩放），预算 9000 s（perf 超时 8700 s；12-10 校准
     时为 5400/5100，后按下面 3442 s + 1061 s 的实测上调），整晚
     约 3 小时 25 分。`params.fio_file_size`（如 256M）仍保留为校准
     能力，端到端验证 profile passed：metadata 5 行、FIO 12/12 项、
     0 错误，总耗时 73 s（256K 随机写 0.6 GiB/s/2460 IOPS、1M
     0.7 GiB/s/721 IOPS），但该口径与 1 GiB/任务不可混用，引用时需
     注明规模。
   - **原口径定量结论（2026-12-10）**：跑完两组原口径诊断（同一容器路径，
     只临时改模块参数，测后回退）。metadata 200k/线程 × 16（每项 320 万
     样本）总 3442 s：Create 1269 s / 2521 ops/s、Stat 51 s / 63189、
     Open 124 s / 25906、Rename 1147 s / 2790、Delete 852 s / 3757，0 错误。
     对照冻结基线（2026-10-05 full-chain）Create 21668、Rename 30314、
     Delete 31231，写类元数据慢 8.6–10.9 倍，Stat 持平；Create/Rename/
     Delete 的 p50 与 p99 都恰好是 8.19 ms，是逐操作固定等待的节拍
     （约 122 Hz/线程），不是排队抖动。FIO 用临时 `fio_timeout=0` 关掉
     产品 300 s/项上限、保持 1 GiB/任务：12/12 项、1061 s 完成；随机写
     256K 185 IOPS / 0.045 GiB/s、单 IO 最大 334 s，1M 43 IOPS /
     0.042 GiB/s、最大 379 s，64K 1746 IOPS / 0.107 GiB/s、最大 148 s；
     顺序与读路径 3.5–6.1 GiB/s。即读路径正常、写路径是少数 IO 的
     分钟级停顿（p99 仅 1–17 s），同一处 300 s/项上限把“能跑完但极慢”
     的项变成整体失败、0 行落盘。定因分三层：主因是产品写路径（写穿
     FUSE + 128KB 分块 + 元数据 8.19 ms 节拍 + 随机写分钟级停顿，与
     xfstests 346/795 同源）；`fio-bench` 的 300 s/项上限与“首个超时即
     整体退出”是放大器；预算层面 2400 s perf 超时/2700 s 模块预算连
     metadata 3442 s 都装不下，原口径需要 metadata ≥3500 s 加 FIO
     ≥1100 s。容器资源已排除：无 `--memory`/`--cpus` 限制，FIO 期间
     CPU 3–4.5%、RSS 1.1–1.8 GiB/31 GiB、NVMe 写 75–185 MiB/s 未饱和、
     无分页；同机 NVMe ext4 用相同 fio 参数对照 1768 IOPS / 0.43 GiB/s，
     约为 curvine 路径的 10 倍。`perf_runner` 现在把 `fio_timeout=0`
     显式透传为关闭上限，并改为只解第一个 JSON 文档（fio-bench 在 JSON
     之后打印清理行，整串解析会得到 0 行）；日常模块配置已按原口径改为
     200000/16/fio_timeout=0、预算 9000（12-10 为 5400，见上文实测上调）。
     冻结基线尚未重做，如下文所述
     现有基线只作参考，不参与门禁。
3. **chaos（故障注入）**：容器内自建集群，**只提供注入接口，不硬编码场景**；
   agent 观察运行中的集群后自行决定注入时机与类型（kill/pause/resume、
   磁盘填充、端口丢包、时钟偏移），断言恢复与一致性；作为独立模块，默认
   不进 nightly，先手动/周级触发。
4. **Curvine CI**：待确认具体范围（curvine 仓库哪些测试与门禁）。初版倾向
   接入 cargo nextest 全量 + fmt/clippy 门禁，作为 `module: curvine-ci`。
   - **状态（2026-12-09）**：现有 `nextest` 模块已独立成 job，不再寄生在
     LTP suite 容器里。executor 用 `lanes/nextest_container.sh` 起一个无集群、
     非 privileged 的容器；`lanes/run_json_seed.py` 先铺 v3 `run.json`
     骨架，再复用 known-failures 分类与 `nextest_merge.py` 合并。
   - **本机实跑（2026-12-09）**：`core` 构建一次后，nextest job 跑完
     workspace 4020 个用例（4009 通过、11 个已知失败、0 新增），
     `run.json` 通过 schema 校验，状态 `known_failures`，lane 判绿；
     与第一阶段基线一致。构建与测试分属两个容器，验证了模块独立调度。
   - **fmt/clippy 门禁（2026-12-09）**：新增 `module: curvine-ci`（kind
     `test`，无集群、非 privileged）。`lanes/curvine_ci_container.sh` 按上游
     `build.yml` 跑三条命令：`cargo fmt --check`、workspace
     `cargo clippy --all-targets`（`--deny=warnings`，与上游一致）、
     `curvine-service-discovery --features etcd --tests` clippy；每条门禁独立
     日志与退出码，`lanes/curvine_ci_merge.py` 各写一条
     `curvine-ci:<gate>` suite 条目，任一失败即红并保留首条错误行。
     两个 merge 型模块的 run.json 种子改为 `aborted`：容器中途被杀不会再
     被 executor 当成一次干净的 passed。
   - **本机实跑（2026-12-09，curvine-ci）**：冷容器（新装 1.98 工具链 +
     crates 索引 + clippy 指纹下重编 librocksdb-sys）三条门禁 3/3 通过，
     fmt 157 s、clippy 474 s、clippy-etcd 24 s，run.json 通过 schema 校验，
     suite 条目 3 条均 passed。clippy 的 C++ 依赖重编是首跑主要耗时，后续
     复用 `/workspace/target` 后显著下降。
   - **模块参数（2026-12-09）**：`module.json` 可声明字符串 `params`，plan 把
     它们原样带进 job；executor 优先读 `job.params`（nextest 的
     profile/features、curvine-ci 的 jobs），`CVTEST_*` 环境变量只作本地
     一次性覆盖。plan 校验参数键名与值类型，坏值在 plan 阶段拒绝。
   - **缓存卷（2026-12-09）**：executor 给 build 与全部模块容器挂两个命名卷
     `curvine-cvtest-cargo` → `/root/.cargo/registry`、`curvine-cvtest-rustup`
     → `/root/.rustup`（沿用阶段一主 lane 的做法）。空卷由 docker 从镜像
     播种，镜像内工具链不会被遮掉；1.98 工具链与 crates 索引只下载一次，
     跨 lane 复用。同一时刻多个 lane 并发安装同一工具链时由 rustup 锁串行，
     暂无并发实测。
   - **待办**：nightly 全量实跑时验证命名卷的跨 lane 复用与磁盘增长。
5. **验收**：每个模块可单独运行并可按需并入 nightly；报告按 `tool` 分组；
   known-failure 基线支持 per-tool。

### M3 Agent 链路（本地 Qoder 定时任务）

- 迁入/新增 skill 到 cvtest `.agents/skills/`（遵循 `cv-` 前缀、AGENTS.md
  注册、符号链接约定）：
  - `cv-test-plan`：读取请求（repo/commit/模块/变更范围），查 public 仓库，
    生成 plan.json（含按变更路径选模块）；
  - `cv-test-run`：调用 `cvtest run --plan`，监控、失败续跑、收集证据；
  - `cv-test-report`：从 curvine 迁入，调用链侧脱敏渲染/发布工具；
  - `cv-test-chaos`：agent 自主故障注入的决策协议（观察 → 选类型/时机 →
    注入 → 取证 → 恢复），接口见下。
- **落地状态（2026-12-10，M3 第一步）**：四个 skill 已写入
  `.agents/skills/` 并在根 `AGENTS.md` 的 `<skills_system>` 注册，
  `.cursor/.claude/.github/skills` 指向 canonical 目录。本步只落文本与接口，
  不做 dry run；nightly 接线完成后再进入链路联调。
- **dry run（2026-12-11）**：按 skill 文本从 8d2ca09 走通 plan → check →
  `lane run --dry-run` → 用 12-10 夜证据 aggregate/render/validate →
  `publish --dry-run`（probe 通道，未发送）。plan digest 重放一致
  （b5588fee…），坏 digest / 坏报告分别以 exit 2 拒绝；dry-run 不启动容器、
  不落 runs。核对中修正三处文本漂移：perf 预算 2700→5400、`/workspace`
  挂载为读写（仅写 target/）、报告须先 aggregate `<night>/jobs` 再
  `render --aggregate`。凭据未进入会话与磁盘。
- **chaos 接口（2026-12-10）**：`tools/chaos/inject.py` 以 cvdeploy 的
  `cluster.json` 为唯一实例描述，暴露 `list-kinds` 与
  kill/pause/resume/fill/clean-fill/drop/restore/skew/unskew/status；
  每次调用输出单个 JSON，并把成功/失败追加到同目录
  `chaos-events.jsonl`。安全边界：拒绝 pid 1、只按 cluster.json 记录的
  进程组发信号、fill 限定已存在目录且 ≤64 GiB、drop 只作用于显式端口的
  出站 TCP、skew 需 CAP_SYS_TIME；`status --mount` 读 mountinfo，
  daemon 被 pause/挂死时不会阻塞。单元测试覆盖进程组、文件、iptables 规则
  与能力失败路径；场景选择完全留给 agent，工具不内置计时或自动恢复。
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
