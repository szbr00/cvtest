# Container lane (GitHub Actions)

One nightly run = one privileged container per suite. Each container runs a
scoped `make build ARGS='-p core -p fuse'`, a `build_dir` deploy with FUSE, one
cvtest suite and teardown. The first container then runs `cargo nextest` and the
optional report-only metadata/FIO benchmark. The default plan is the fast gate
(`ltp:posix-cv-smoke`) followed by the historical seven-suite LTP campaign.
The workflow lives at `.github/workflows/container-nightly.yml`; the lane code
is `lanes/main_lane.py` (host half) plus `lanes/main_lane_container.sh`
(container half).

## Trigger

| Event | Behaviour |
| --- | --- |
| `workflow_dispatch` | Manual run; works in any fork |
| `schedule` (`30 18 * * *` = 02:30 Asia/Shanghai) | Only runs when `github.repository == 'CurvineIO/cvtest'`; forks skip it |

Dispatch inputs:

| Input | Default | Meaning |
| --- | --- | --- |
| `ref` | `main` | Branch of `CurvineIO/curvine` to test. Must be a branch; tags and raw SHAs are rejected because the lane records `<branch>-<short-commit>` as the package version |
| `image` | empty | Tests image pinned by digest. Empty uses `DEFAULT_IMAGE` from the workflow env |
| `build_image` | `false` | Build `curvine-tests/Dockerfile` from this checkout with buildx (GHA cache) and use the local image id |
| `run_nextest` | `true` | Run the `cargo nextest` source suite after teardown |
| `run_perf` | `true` | Run the `perf-benchmark` metadata and FIO profile after the suites. Report only; it never changes the lane verdict |
| `suite` | empty | Comma-separated `tool:name` suites; empty uses the full plan (`ltp:posix-cv-smoke` plus the seven-suite LTP campaign) |
| `publish` | `false` | Dispatch the sanitized public report to `CurvineIO/test-reports` |

The schedule repository guard is a literal string; retarget it if the delivery
repo moves.

The workflow has two jobs. `unit-tests` checks out the repo, installs
`jsonschema` and runs `bash tests/run.sh` on the stock runner, so contract
fixtures are schema-validated without touching the privileged lane. `lane`
performs the container run described here. Every third-party action is pinned
to a commit SHA (`actions/checkout` v4.2.2, `actions/cache` v4.2.3,
`actions/upload-artifact` v4.6.2) and both checkouts set
`persist-credentials: false`.

## Image policy

The default is a digest-pinned image:

```
curvine/curvine-tests@sha256:7f756193ea488421699421eaaae451210f20cbb06a6ef6f17d6628f241d7a892
```

`IMAGE` must be `<ref>@sha256:<64 hex>` or a local `sha256:<64 hex>` id; tags
are rejected by `lanes/main_lane.py`. To move to a newer image:

1. Build and publish with `build-tests-image.yml` in the curvine repo.
2. Read the digest: `docker image inspect <ref> --format '{{index .RepoDigests 0}}'`.
3. Replace `DEFAULT_IMAGE` in the workflow.

`build_image: true` skips the pull and builds `curvine-tests/Dockerfile` from
the checked-out curvine ref, loading it into the local daemon and passing its
image id to the lane. The buildx cache scope is `curvine-tests-gha-lane`, so a
fork's cache starts cold; without a cached layer set the build downloads the
Rocky 9 base image and compiles LTP.

## Runner requirements

- `ubuntu-24.04` x86_64 (the lane refuses other architectures), passwordless
  sudo for disk cleanup and `/dev/fuse` setup.
- `/dev/fuse` present; the container runs `--privileged --device /dev/fuse`
  and disables IPv6 inside so `localhost` binds `127.0.0.1`.
- Disk: the UTC coverage build is capped with
  `CARGO_PROFILE_DEV_DEBUG=line-tables-only` (mirroring the curvine daily UT
  workflow) plus `CARGO_INCREMENTAL=0`. The workflow frees ~20 GB before the
  run. Do not cache `target/`: a debug target is ~90 GB and will not fit a
  runner.
- Time: `timeout-minutes: 360`, `LANE_TIMEOUT` 18000 s for the whole night,
  nextest 4800 s and perf 2700 s. The nextest and perf budgets are reserved for
  the first container and added to its outer timeout, so the worst case is
  smaller than the 6-hour job cap with room for checkout and upload.

## Caches

The container binds host directories instead of the image's named volume:

| Env | Bind target | Cache key |
| --- | --- | --- |
| `CARGO_REGISTRY_DIR` | `/root/.cargo/registry` | `cargo-registry-<os>-<Cargo.lock hash>` |
| `RUSTUP_TOOLCHAINS_DIR` | `/root/.rustup/toolchains` | `rustup-toolchains-<os>-<rust-toolchain hash>` |

A bind mount hides the image's seeded registry, so the first run downloads
crates; later runs reuse the cache. `target/` stays on the bind-mounted
checkout and is rebuilt each run.

## What a run produces

Artifacts on the runner (`runs/`, uploaded whole, 30-day retention):

```
runs/<timestamp>-gha-main/
  run.json                  # schema v3 aggregate (v1/v2 still readable)
  work/manifest.json        # build_dir manifest, toolchain recorded
  work/lane.log             # docker run log
  logs/                     # deploy logs, build.log, build-version
  suites/ltp_posix-cv-smoke/{result.json,run.log}
  suites/nextest_ci-no-ufs/{result.json,run.log,junit.xml,test_summary.json,known_failures.json}
  perf/{profile.json,perf-metadata.json,perf-fio.json,perf-metadata.log,perf-fio.log,build.log,deploy.log,run.log}
  cluster.json              # when the deploy ran
runs/public-report.md       # sanitized public report, generated on every run
runs/public-report.json     # date, slug, filename, verdict, bytes
```

The host names the run directory and passes it to the container as
`--run-id`, so a deploy/suite `run.json` identity and the host directory
always agree. A container-side build failure is written to
`runs/<run>/build-failure/run.json` instead, and `find_run_json` prefers it.
The host records `lane {name, host_run_id, workflow_run_id?}` in whichever
`run.json` it reports; the public report never copies that block.

`GITHUB_STEP_SUMMARY` gets the same content in Markdown, rendered by
`tools/render_run_summary.py`: status, commit/version/image/toolchain, per-suite
counts with known/new failures, deploy phases, failure attribution, cleanup and
the artifact list. If the container dies before writing `run.json`, the summary
says `NO RESULT` and shows the lane log tail.

## Public report

`tools/render_public_report.py` projects the private run into a strict,
English-only Markdown post. It drops the run id, commit, image digest,
hostname, paths, timestamps and raw error text, and validates the front matter,
tables and redaction rules before writing. The report is always generated; it is
dispatched to `CurvineIO/test-reports` only when
`vars.PUBLISH_TEST_REPORTS == 'true'` and either the run is scheduled or a
manual dispatch sets `publish: true`. See
[public-report](public-report.md) for the contract and rollout steps.

## Failure semantics

- Source-test failures are merged into `run.json` by `lanes/nextest_merge.py`
  with a per-suite `classification {known, new, stale}`.
- Known-only failures turn the run `known_failures` and the lane exits 0
  (green); the public report renders that as a GO.
- A new or unclassified failure turns the run `failed` with
  `failure_attribution {phase: "tests", reason: "test_failures"}` (exit 1). A
  missing summary or a harness crash without known failures reports
  `reason: "test_harness_failed"`.
- Deploy failures stay `deploy_failed`/`aborted` (exit 1/2) and take precedence
  over the nextest result.
- Known-failure entries are `package::test_file::test_case` lines; blank lines
  and `#` comments are ignored. A missing baseline file is an empty baseline,
  not an error.
- LTP suites carry their own baseline at
  `suites/ltp/known-failures/<suite>.txt` (one runtag per line, `#` comments).
  `cvdeploy` classifies a suite's failures against it, writes the same
  `classification`/`known_failures.json` contract beside the suite result, and
  a known-only suite that finished normally becomes `passed` with the run
  `known_failures`; a timed-out suite is never downgraded by the baseline.

## Performance and planned suites

The performance tables in the historical report came from the
`perf-benchmark` full-chain profile: `lanes/profiles/perf_runner.py` runs
`curvine-cli bench --workload metadata` and `build/dist/tests/fio-bench.py` and
writes a `performance` fragment into `profile.json`. The container lane now
runs the same profile after the suites and `lanes/perf_merge.py` copies that
block into the lane's `run.json` (with evidence paths made relative to the run
directory). `PERF_TIMEOUT` (8700 s with the perf module's 9000 s budget) bounds
it; `RUN_PERF=0` turns it off. The merge never touches `status`, counts, failure
groups or the exit code, and it forces `gate_mode: report_only`, so a failed or
slow benchmark cannot turn a green lane red. `KEEP_CLUSTER=1` skips perf because
both clusters use the same fixed ports.

The perf module runs the original full-chain caliber: 200000 small files per
thread at 16 threads (3.2M metadata samples per operation) and fio-bench's
default 1 GiB per job. `params.fio_timeout` (or `CVTEST_PERF_FIO_TIMEOUT` for a
one-off run) is set to `0` to disable fio-bench's 300 s per-item cap: on the
current random-write path the 256K and 1M items need roughly 354 s and 381 s,
and the bench discards the whole FIO table on its first timeout. The measured
cost is about 3442 s of metadata plus 1061 s of FIO, and the 9000 s budget
(8700 s runner cap) leaves headroom for a slower night. `params.fio_file_size`
(e.g. 256M) still exists for calibration runs; those rows share block size,
threads and queue depth but not the per-job bytes, so they are not comparable
with the 1 GiB-per-job baseline.

`suites_expected` carries the LTP part of the lane's `SUITES` plan, which is
what the report's `Suites remaining` line counted in the historical report. It
is written by the host into every run document, so the aggregate still knows
the whole plan when one suite never produced a run.

## Failure analysis

The lane writes deterministic groups only: `cvdeploy/runner.py` groups by suite
and `lanes/nextest_merge.py` by crate, each with the confidence its template can
actually justify. Anything richer — class, layer, root cause, recommendation,
issue number — comes from an agent session reading the same evidence locally,
because the logs and paths behind it are not something this lane sends to an
inference endpoint.

`lanes/attribute_failures.py` is the contract between those two halves. It reads
`suites[].failed_cases` (and, for older runs, `test_summary.json`,
`known_failures.json` and the per-test logs), validates the candidate groups
against those records — invented cases, path-shaped prose and issue numbers that
were not seen in the repository are dropped or fall back to `needs_human` — and
writes `failure_groups[]` plus each case's `group` link back into `run.json`.
`status`, `counts` and `failure_attribution` are never touched, and unusable
input leaves the file exactly as it was.

```bash
python3 lanes/attribute_failures.py runs --groups-file analysis.json
```

`analysis.json` holds `{"groups": [...]}` in the shape the report's
`### Failure analysis`, `### Failed case summary` and issue columns render. One
file can cover a whole night: groups whose cases are absent from a given run are
filtered out per run, and cases no group claims keep the lane's own group.
Groups follow root cause, not suite: read the suite's `known-failures` notes
first and split cases whose signatures differ. The notes also decide the layer —
an entry they call a product-visible difference is `layer: product`, never
`environment` or `harness`.
Re-render after injecting (`tools/aggregate_runs.py`,
`tools/render_public_report.py`) and publish through the same sanitized
dispatch — that is the loop the nightly agent automation runs. The automation
wraps it with `tools/nightly/fetch_night.py` (mirror the newest completed
night) and `tools/nightly/publish_night.py` (marker-guarded dispatch); the
deadline fallback publishes the unattributed report only when no publication
marker exists for the night.

The script also carries an OpenAI-compatible caller for a deployment that puts a
gateway of its own in front of it. That path is opt-in and holds no default: it
needs `ATTRIBUTION_BASE_URL`, `ATTRIBUTION_MODEL` and a credential, all absent
from this repository, and the Actions lane does not run it at all.

## Running the same lane outside Actions

The lane only needs docker, git, python3 and the checkout. On a workstation
with `/dev/fuse` and docker access:

```bash
export REPO_DIR=/path/to/curvine
export CVTEST_DIR=$PWD
export RUNS_DIR=$PWD/runs
export IMAGE=curvine/curvine-tests@sha256:<digest>
export MAIN_BRANCH=main
export RUN_NEXTEST=1
python3 lanes/main_lane.py            # --dry-run prints the docker command
```

`CARGO_CACHE_VOLUME` (default `curvine-main-lane-cargo`) is used instead of
`CARGO_REGISTRY_DIR`; the named volume is seeded from the image's registry, so a
workstation benefits without a cache action. Other knobs: `FETCH`, `UPDATE`,
`PULL_IMAGE`, `KEEP_CLUSTER`, `SUITES`, `SUITE_TIMEOUTS`, `LANE_TIMEOUT`,
`CARGO_BUILD_JOBS`, `PROFILE_DEBUG`, `NEXTEST_PROFILE`, `NEXTEST_FEATURES`,
`NEXTEST_TIMEOUT`, `RUN_PERF`, `PERF_TIMEOUT`, `KNOWN_FAILURES`, `INSTANCE_ID`.

## Several suites in one night

`SUITES` takes comma-separated `tool:name` ids and the lane runs one container
per id, in the given order, each with its own host-named run directory. With
`SUITES` unset the plan is:

`ltp:posix-cv-smoke`, `ltp:fs_perms_simple`, `ltp:fsx`, `ltp:fs_bind`,
`ltp:smoketest`, `ltp:io`, `ltp:fs-jfs`, `ltp:syscalls-jfs`

`fsx` and `io` are curated files under `suites/ltp/runtest/`: LTP removed both
runtest files after 20230929, but the tests image still ships the testcases. The
repo restores the legacy two-case `io` (aio01/aio02) and a one-case `fsx` on the
`fsx-linux` definition the image carries in `runtest/ltp-aiodio.part3`; cvtest
installs curated files into `/opt/ltp/runtest` before each run.

```bash
export SUITES="ltp:posix-cv-smoke,ltp:posix-cv-write"
python3 lanes/main_lane.py
python3 tools/aggregate_runs.py runs --out runs/aggregate.json
```

The lane exit code is the worst of the suites, so a single failing profile
reddens the job. `LANE_TIMEOUT` bounds the whole night, and each suite gets the
cap in `SUITE_TIMEOUTS` (for example 4200 s for the 1252-case `syscalls-jfs`,
1800 s for an unlisted id), trimmed by the wall clock already spent and never
below `MIN_SUITE_TIMEOUT` (1800 s). `SUITE_TIMEOUTS=ltp:syscalls-jfs=5400`
overrides individual entries. The first container additionally reserves
`NEXTEST_TIMEOUT` and, unless `KEEP_CLUSTER=1`, `PERF_TIMEOUT`; both are added
to its outer timeout. `RUN_NEXTEST=1` is honoured for the first suite only,
because cargo nextest rebuilds the workspace and is not tied to a suite.
`RUN_PERF=1` is also honoured for the first suite only: the performance
campaign is a night-level measurement, and its report-only block is copied into
that first run document. A suite that hangs is killed by its own container
timeout and the rest of the plan still runs.

The outer container timeout alone would kill a hanging suite before it could
write any evidence. The host therefore passes the suite's own budget as
`SUITE_BUDGET` (extras excluded) and the whole window as `CONTAINER_BUDGET`.
The container hands `cvdeploy --suite-deadline` the earlier of
`now + SUITE_BUDGET` (clock starts at cvdeploy, so a cold build does not eat
the suite cap) and `container start + CONTAINER_BUDGET`, minus a 120 s reserve.
cvdeploy converts that to `cvtest --timeout`, which stops runltp's whole
process group at the deadline, writes `result.json` with `status: "timed_out"`
and the cases seen so far, and exits 1. The run is then attributed as
`suite_failed` with a `cvtest timed out after Ns` message instead of vanishing
without a `run.json`.

`tools/aggregate_runs.py` turns those run directories into one run-shaped
document with a `profiles` table, which is what
`tools/render_public_report.py --aggregate` publishes as a single report.
