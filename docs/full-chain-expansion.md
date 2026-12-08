# Full-chain profile matrix

The full-chain nightly restores the scope of the historical Curvine daily
reports and extends it with newer regression suites. One workflow run plans a
profile matrix, executes every profile in its own job, aggregates one verdict,
and renders one sanitized public report. The definition lives in
`manifests/full-chain-profiles.json`; the workflow is
`.github/workflows/full-chain-nightly.yml`.

## Why a matrix

The single-container lane is one privileged container with one `run.json`. The
full-chain scope is seven profiles with different build, privilege and runner
needs, so each profile runs as an independent job:

- a failure in one profile does not cancel the others (`fail-fast: false`);
- hosted and self-hosted runners are chosen per profile;
- each job uploads a normalized `profile.json` fragment;
- aggregation decides the GO/NO-GO verdict from all fragments.

## Profiles

| Profile | Runner | Timeout | Purpose |
| --- | --- | --- | --- |
| fast | hosted ubuntu-24.04 | 60m | Source-level Rust suite plus the focused POSIX smoke gate |
| integration | hosted ubuntu-24.04 | 60m | Multi-process server paths: follower reads, journal rebuild, replication |
| daily | self-hosted | 90m | unit tests, coverage, FIO, FUSE through the regression portal scripts |
| fuse | self-hosted | 45m | FUSE functional suite plus concurrent mixed I/O |
| ltp | self-hosted | 120m | Seven-suite LTP campaign |
| csi | hosted ubuntu-24.04 | 30m | CSI driver gofmt check and `go test ./pkg/csi/...` |
| perf-benchmark | self-hosted | 60m | Metadata and FIO performance, report only |

`fast` is the existing single-container lane; it writes `run.json`, which
`lanes/profiles/fast_summary.py` converts into a profile fragment. The other
profiles run `lanes/profile_runner.py`, which executes
`lanes/profiles/<profile>.sh` inside the pinned tests image and normalizes the
result. A profile script owns the test command; the runner owns failure
semantics: a non-zero exit always forces `status=failed`.

## Commands

```bash
# Coverage check (blocking gaps exit non-zero with --strict)
CURVINE_DIR=/path/to/curvine python3 tools/full_chain.py check --json

# Build the CI matrix and split hosted vs self-hosted jobs
python3 tools/full_chain.py plan --self-hosted-runner my-runner --out runs/matrix.json

# Aggregate fragments into one verdict (exit 1 = NO-GO, 2 = invalid input)
python3 tools/full_chain.py aggregate --profiles-dir runs/profiles --out runs/full-chain.json

# Render and validate the public report
python3 tools/render_full_chain_report.py runs/full-chain.json \
  --baseline config/full-chain-perf-baseline.json \
  --out runs/full-chain-report.md --meta runs/full-chain-report-meta.json

# Dispatch to test-reports (release channel writes the public listing)
python3 tools/publish_public_report.py --kind full-chain \
  --report runs/full-chain-report.md --meta runs/full-chain-report-meta.json
```

`aggregate` blocks on any missing required profile, any failed profile that is
not `report_only`, failed suites or cases, preflight/cleanup failures, blocking
coverage gaps, and unmapped or missing sources. Performance is report only.

## Manifest contract

`manifests/full-chain-profiles.json` is the only source of truth. Each profile
declares its runner kind, timeout, executor entrypoint, content list and the
source paths it covers. `check` compares the manifest against the checked-out
cvtest and curvine trees:

- every `sources` glob must match at least one file;
- every file under a `coverage_roots` path must be mapped by some profile;
- every listed LTP suite must be a curated file, a builtin suite, or an
  explicit external suite;
- `known_gaps` records accepted gaps with an owner and a next action.

Unmapped sources and missing sources are reported; blocking gaps make
`check --strict` fail.

## LTP suite provenance

The historical `fs-jfs` and `syscalls-jfs` suites are the JuiceFS POSIX
compatibility suites, not LTP upstream suites (LTP has never shipped a runtest
file with either name). JuiceFS derives them from the stock `fs` and `syscalls`
runtest files by deleting pressure tests, non-filesystem cases, and cases that
cannot run on a user-space filesystem. The exclusion lists are published in
`juicedata/juicefs` under `.github/workflows/bash/rm_fs` and `rm_syscalls` and
are still maintained upstream.

This repository vendors those lists at `suites/ltp/exclusions/` (pinned to
JuiceFS commit `ef45207`) and regenerates the suites against the LTP version in
the tests image:

```bash
python3 tools/derive_ltp_suite.py \
  --source /opt/ltp/runtest/fs \
  --exclude suites/ltp/exclusions/jfs-fs.txt \
  --name fs-jfs --ltp-version 20250930 \
  --description "JuiceFS-compatible filesystem suite" \
  --out suites/ltp/runtest/fs-jfs
```

The generated `fs-jfs` has 29 entries, matching the historical report size.
`syscalls-jfs` has 1252 entries against LTP 20250930; the difference from the
historical 1206 executed cases comes from the LTP version and environment
skips. One upstream exclusion, `file_attr05`, does not exist in LTP 20250930
and is reported when regenerating.

Note: the current JuiceFS list also excludes `fs_fill`, which the 2026-10-02
report still ran (and failed with `Failed to acquire device`). The generated
suite follows the current upstream list.

The LTP runner still records a missing suite as a failed suite with a
`missing suite definition` case and an attribution group, so a future
regression in the vendored files stays visible instead of being skipped.

## Known gaps

| Id | Blocking | Why |
| --- | --- | --- |
| perf-baseline-provenance | no | Baseline values were reconstructed from the 2026-10-05 public report |

## Runner requirements

Hosted jobs need nothing beyond the workflow: Docker is used to run the pinned
tests image with `--privileged --device /dev/fuse`.

Self-hosted jobs need:

- a runner registered with the label in `FULL_CHAIN_SELF_HOSTED_RUNNER`;
- Docker with permission to run `--privileged` containers;
- `/dev/fuse` available on the host;
- enough disk for the scoped build and one deploy per job.

All container jobs run the pinned tests image with `--privileged
--device /dev/fuse` and IPv6 disabled, mount the cvtest checkout read-only at
`/cvtest`, mount the curvine checkout at `/workspace`, and mount the job run
directory at `/runs`.

## Public report

`render_full_chain_report.py` produces the same section skeleton as the
historical reports: quality conclusion and gates, profile summary, LTP table,
performance tables, failure attribution and root-cause groups, follow-up and a
publication note. The report is English only and results only; paths, hosts,
commits, image digests, run ids and artifact URLs are never rendered.

`publish_public_report.py --kind full-chain` dispatches the
`curvine-full-chain-report` event to the test-reports repository. The receiver
(`scripts/validate_report.py`) accepts the `full-chain` slug with its own
front matter, tags and section list, and still lands probe-channel reports
under `content/_probe`, which Hugo never renders.

## Rollout

1. Review the regenerated `fs-jfs` and `syscalls-jfs` suites and their pinned
   JuiceFS exclusion lists.
2. Merge the receiver changes in `test-reports` (validator and ingest
   workflow) before enabling `publish`.
3. Register a self-hosted runner and set `FULL_CHAIN_SELF_HOSTED_RUNNER`.
4. Run the workflow with `publish: false` and review the uploaded report.
5. Set `PUBLISH_TEST_REPORTS` and `TEST_REPORTS_DISPATCH_TOKEN`, then publish
   to the probe channel first and compare against the historical listing.
6. Freeze a raw performance baseline and replace the reconstructed values.

## Migration note

The historical full-chain reports remain in `test-reports` as published. This
matrix supersedes them: it keeps the same profile names and report shape while
adding concurrent mixed I/O and manifest-driven coverage checks.
