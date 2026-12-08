# Container lane (GitHub Actions)

One nightly run = one privileged container. Inside it: `cargo nextest` source
tests, a scoped `make build ARGS='-p core -p fuse'`, a `build_dir` deploy with
FUSE, one cvtest suite (`ltp:posix-cv-smoke` by default), teardown, then one
`run.json` aggregating every part. The workflow lives at
`.github/workflows/container-nightly.yml`; the lane code is
`lanes/main_lane.py` (host half) plus `lanes/main_lane_container.sh`
(container half).

## Trigger

| Event | Behaviour |
| --- | --- |
| `workflow_dispatch` | Manual run; works in any fork |
| `schedule` (`30 18 * * *` = 02:30 Asia/Shanghai) | Only runs when `github.repository == 'szbr00/cvtest'`; forks skip it |

Dispatch inputs:

| Input | Default | Meaning |
| --- | --- | --- |
| `ref` | `main` | Branch of `CurvineIO/curvine` to test. Must be a branch; tags and raw SHAs are rejected because the lane records `<branch>-<short-commit>` as the package version |
| `image` | empty | Tests image pinned by digest. Empty uses `DEFAULT_IMAGE` from the workflow env |
| `build_image` | `false` | Build `curvine-tests/Dockerfile` from this checkout with buildx (GHA cache) and use the local image id |
| `run_nextest` | `true` | Run the `cargo nextest` source suite after teardown |
| `suite` | `ltp:posix-cv-smoke` | One `tool:name` suite passed to `cvtest run` |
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
- Time: `timeout-minutes: 300`, lane timeout 10800 s, nextest timeout 7200 s.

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
`PULL_IMAGE`, `KEEP_CLUSTER`, `SUITES`, `LANE_TIMEOUT`, `CARGO_BUILD_JOBS`,
`PROFILE_DEBUG`, `NEXTEST_PROFILE`, `NEXTEST_FEATURES`, `NEXTEST_TIMEOUT`,
`KNOWN_FAILURES`, `INSTANCE_ID`.

## Several suites in one night

`SUITES` takes comma-separated `tool:name` ids and the lane runs one container
per id, oldest suite first, each with its own host-named run directory:

```bash
export SUITES="ltp:posix-cv-smoke,ltp:posix-cv-write"
python3 lanes/main_lane.py
python3 tools/aggregate_runs.py runs --out runs/aggregate.json
```

The lane exit code is the worst of the suites, so a single failing profile
reddens the job. `LANE_TIMEOUT` bounds the whole night: every container gets an
equal share, reduced by the time already spent, and never less than
`MIN_SUITE_TIMEOUT` (1800s). `NEXTEST_TIMEOUT` is clamped to the running
container's share minus `NEXTEST_MARGIN` (900s) so nextest reports its own
result instead of being killed mid-run. `RUN_NEXTEST=1` is honoured for the
first suite only, because cargo nextest rebuilds the workspace and is not tied
to a suite.

`tools/aggregate_runs.py` turns those run directories into one run-shaped
document with a `profiles` table, which is what
`tools/render_public_report.py --aggregate` publishes as a single report.
