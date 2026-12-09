# 第一阶段状态：容器化自动化测试链路

> 状态日期：2026-12-09。仓库 `/data/cvtest-migrate`，分支
> `feat/gha-container-lane`。开发与交付验证均在 fork `szbr00/cvtest`，
> 暂不向 `CurvineIO/cvtest` 推送。

## 1. 阶段结论

第一阶段目标（容器化自动化测试链路打通）已达成，可以初步交付：

- 一条 nightly workflow 在托管 `ubuntu-24.04` 上为每个 suite 启动一个特权
  容器，完成限定构建、`build_dir` 部署、FUSE 挂载、一个 cvtest suite 和
  teardown；首个容器追加 `cargo nextest` 与 report-only 性能 profile。
- 每个 run 产出 schema v3 的 `run.json`、Step Summary 和 30 天 Actions
  artifact；公开报告在 artifact 内生成，可通过 sanitized
  `repository_dispatch` 发布到 `test-reports`。
- 失败能分成“构建失败 / 部署失败 / suite 失败 / 源码测试新增回归 / known
  基线”五类，退出码与归因一致。
- 单测 411 个通过（1 个跳过），覆盖 cvdeploy 契约、lane、解析、报告和发布。

第一阶段到此收尾：未闭合的 perf 基准、模块级最小重跑等事项不阻塞交付，
统一转入 [第二阶段待执行项](#6-第二阶段待执行项)。

## 2. 交付组成

| 组件 | 位置 | 说明 |
| --- | --- | --- |
| 定时/手动入口 | `.github/workflows/container-nightly.yml` | 8-suite LTP 计划 + nextest + perf；workflow id 445012848 |
| 宿主机半 | `lanes/main_lane.py` | docker run、预算、证据、产物上传、报告调度 |
| 容器半 | `lanes/main_lane_container.sh` | 限定构建、cvdeploy、nextest、perf、teardown |
| 部署契约 | `cvdeploy/` | manifest/cluster v1、run.json v3、证据整形、LTP 解析 |
| lane 模块 | `lanes/nextest_merge.py`、`lanes/perf_merge.py`、`lanes/profiles/` | nextest 分类、性能合并、LTP/perf runner |
| 套件定义 | `suites/ltp/runtest/`、`suites/ltp/exclusions/` | 恢复 LTP 已删除的 `io`/`fsx`；JuiceFS 排除集 + `host-gaps.txt` |
| 契约 schema | `schemas/` | run v3、manifest/cluster v1（链侧维护） |
| 报告工具 | `tools/render_public_report.py`、`tools/publish_public_report.py` | 脱敏渲染与发布（链侧维护，测试侧只消费） |
| 基线 | `config/known-failures.txt` | nextest 已知失败 9 条；另有 2 条 stale 待清 |

## 3. 最近验证

| run | HEAD | 结果 | 要点 |
| --- | --- | --- | --- |
| 48017304397 | 修复前 | 7/8 | syscalls 1097/76/79：kconfig 63、loop/cgroup、iproute2、execvp 都是环境缺口 |
| 48041264076 | `1ea0b0c` | 7/8 | syscalls 1147/5/100；nextest 4020 中 4011 过、9 known、0 new、2 stale；perf 仍为空（`dist/bin/curvine-cli` ENOENT） |
| 48204414956 | `2c54ee7` | 已取消 | 首容器完成（nextest 4020 中 4011 过、9 known、0 new、2 stale，耗时 20m55s，正常）；随后 perf 在 FUSE 上跑 metadata 基准时挂住，被 `PERF_TIMEOUT` 杀成 exit 124、无 `profile.json`；02:47Z 进入第二容器时主动终止，取消前的 `always()` 上传保留了上述证据 |

48204414956 被取消，所以 host-gaps 排除和报告取句修复仍未经过端到端验证；
perf 路径修复已证明能找到 cli，但暴露了新的阻塞点（见第 4 节第 2 条）。

48041264076 的 NO-GO 报告已按 sanitized dispatch 发布并可在 Pages 预览：
`https://szbr00.github.io/test-reports/reports/2026-12-08-container-lane/`。

剩余 5 个 syscalls 失败的性质：

| 用例 | 原因 | 处置 |
| --- | --- | --- |
| `landlock08`、`recvmsg02` | lane 刻意禁用 IPv6（保证 localhost → 127.0.0.1），`::1` 不可用 | 已加入 `suites/ltp/exclusions/host-gaps.txt` |
| `ioctl_pidfd05`、`ioctl_pidfd06` | 运行内核拒绝 LTP 20250930 的 `PIDFD_GET_INFO` 短结构（ENOTTY / EREMOTE） | 同上 |
| `setxattr03` | FUSE 未实现 `FS_IOC_SETFLAGS`（immutable），返回 ENOTTY | **保留可见**，是真实能力缺口，待定性 |

## 4. 已知缺口与风险

1. `setxattr03` 尚未定性：排除（本 lane 不覆盖 chattr）或作为 curvine FUSE
   缺陷进入排期，需要测试侧与产品侧共同决定。
2. perf 在 48204414956 上暴露新阻塞点：`curvine-cli bench` 的 metadata 基准
   （20 万小文件，FUSE 挂载）运行超过 `PERF_TIMEOUT`（2700s）被 kill，exit
   124，`profile.json` 未生成，性能表仍为空；`perf-metadata.log` 因父进程被杀
   为空。下一次重跑前需先缩小 `--small-file-count` 或定位基准挂住的位置，
   确认是环境太慢还是 cli 侧卡死。
3. perf 路径修复、host-gaps 排除和报告取句修复只经过单测；端到端验证的
   48204414956 已取消，下一次重跑优先确认（syscalls 预期只剩 `setxattr03`）。
4. `config/known-failures.txt` 有 2 条 stale（`test_coalesced_add_block...`、
   `test_raft_consensus_and_state_synchronization...`），确认后应清除。
5. Phase 0（冻结基线 tag）与 Phase 6（托管 runner 连续 2–3 个窗口观察）未执行；
   自动发布开关 `PUBLISH_TEST_REPORTS` 未启用。
6. 报告取句修复只影响后续报告，已发布的 2026-12-08 页面仍是旧 key error 文本。
7. 共享工作树风险：本地分支比 fork 多出 `b9a113d feat(lane): attribute from a
   local analysis file`（2026-12-09 09:24，非本人提交，未推送）。推送前先
   `git log`/`git diff fork/...` 检查，避免覆盖他人工作。

## 5. 不变约束

- 只在 fork 开发与验证，不向主仓库推送。
- 不直接向 `test-reports` 写文件，只经 `tools/publish_public_report.py` 的
  sanitized `repository_dispatch`。
- 公开报告仅英文、仅结果、严格脱敏；凭据手工配置，不进入会话或磁盘。
- 自托管 runner 只作为会话前台进程，不做 systemd/持久化。

## 6. 第二阶段待执行项

> 可执行方案（架构、契约、里程碑）见 [phase2-plan.md](phase2-plan.md)；
> 以下保留为收尾时的待办记录。

按优先级排列，均不阻塞第一阶段交付：

1. **模块级最小重跑**：当前验证单个模块也要走 8 容器全量，且首容器默认附带
   nextest（约 21 分钟）和 perf。workflow 已有 `suite`、`run_nextest`、
   `run_perf` 输入，下阶段把它们固化成“只跑目标模块”的一键流程（跳过无关
   容器、按需关闭 nextest/perf），并评估构建与部署复用。
2. **perf metadata 基准超时**：`curvine-cli bench` 在 FUSE 上跑 20 万小文件
   时挂到 `PERF_TIMEOUT`（exit 124、无 `profile.json`）。先定位挂点或把
   `--small-file-count` 改为可配置并给 CI 一个更小的默认值，让性能表落地。
3. **`setxattr03` 定性**：排除（lane 不覆盖 chattr）或作为 curvine FUSE
   能力缺陷排期。
4. **端到端复验**：host-gaps 排除、报告取句修复、perf 路径修复随第一次
   轻量重跑确认；预期 syscalls 只剩 `setxattr03`。
5. **基线维护**：清除 2 条 stale，随后冻结 nextest 基线。
6. **上线观察**：Phase 0 冻结 tag、Phase 6 托管 runner 连续 2–3 个窗口，
   再打开 `PUBLISH_TEST_REPORTS`。
7. **新阶段目标候选**：xfstests/cvbench 接入、container lane 与 full-chain
   收敛、性能基线冻结与回归阈值。

## 7. 常用命令

```bash
cd /data/cvtest-migrate
./tests/run.sh

# 手动触发全量（fork，非默认分支必须走 API）
gh api --method POST \
  repos/szbr00/cvtest/actions/workflows/445012848/dispatches \
  -f ref=feat/gha-container-lane
```
