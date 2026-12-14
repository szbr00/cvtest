# Public test report

The container lane produces one sanitized Markdown report per run and can
dispatch it to [`CurvineIO/test-reports`](https://github.com/CurvineIO/test-reports).
The public site publishes results only; the private `run.json`, logs, paths and
host details never leave the Actions artifact.

## Pipeline

```
run.json + suite result files        (one run directory per profile)
  -> tools/aggregate_runs.py         (merge the night into one document)
  -> tools/render_public_report.py
     -> runs/public-report.md      (strict public Markdown)
     -> runs/public-report.json    (date, slug, filename, verdict, bytes)
  -> tools/publish_public_report.py
     -> repository_dispatch to $TEST_REPORTS_REPO
        -> .github/workflows/ingest-report.yml
           -> content/reports/YYYY-MM-DD-container-lane.md      (channel release)
           -> content/_probe/YYYY-MM-DD-container-lane.md       (channel probe)
              -> existing pages.yml builds and deploys the site
```

`render_public_report.py` accepts a single run directory (`runs ...`), which is
how the lane ran before multi-suite support, or a merged document
(`--aggregate runs/aggregate.json`). Aggregation adds a **Profile summary**
table, replaces the Container lane gate with a Profiles gate, drops the
per-run Deploy table, lists every failed case name once, and turns a profile
that never reached `passed` or `known_failures` into a NO-GO even when its
suites report no new case names. A single-profile night renders the same report
with or without aggregation.

The report is generated on every run, including failures. Publication is
opt-in:

| Gate | Meaning |
| --- | --- |
| `vars.PUBLISH_TEST_REPORTS == 'true'` | Repository variable in the cvtest repo |
| `vars.TEST_REPORTS_REPO` | Destination repository; defaults to `CurvineIO/test-reports` |
| `vars.TEST_REPORTS_CHANNEL` | `probe` (default) writes under `content/_probe`, which Hugo never renders; `release` writes the public listing |
| `schedule` event | Scheduled runs publish automatically when the gate is on |
| `workflow_dispatch` + `publish: true` | Manual runs publish only when asked |
| `secrets.TEST_REPORTS_DISPATCH_TOKEN` | Fine-grained token with **Contents: read and write** on the destination repository; `repository_dispatch` requires contents write |

A classic PAT would need the `repo` scope. The receiving repository commits with
its own `GITHUB_TOKEN`; cvtest never gets direct write access to the public site.

## Cloud nightly auto-publish

The cloud nightly stops at a validated draft; publication runs on the
workstation, where the repository credential already lives:

1. `tools/nightly/fetch_night.py` mirrors the newest completed night (default:
   started at most 24 hours ago) — `run.json` evidence and the rendered draft
   only; logs and artifacts stay on the host.
2. The attribution agent writes `analysis.json`, runs
   `lanes/attribute_failures.py` on the mirror, re-aggregates, re-renders and
   validates, then calls `PUBLISH_ALLOW_UPSTREAM=1
   tools/nightly/publish_night.py --run <mirror> --mode agent`.
3. If no marker exists for that night by 08:40 or 10:40 local time, the user
   timer `cvtest-report-fallback` runs `fetch_night.py` and publishes the
   unattributed draft with `--mode fallback`.

`publish_night.py` records one marker per night under
`/var/lib/cvtest/nightly-state`: the fallback never overwrites an attributed
report, while the agent may replace a fallback one and skips its own identical
output. Dispatch still goes through `publish_public_report.py`; tokens stay on
the workstation and are never copied to the nightly host. Stale evidence is
refused instead of being republished. Because the default destination is
upstream, `publish_night.py` refuses to dispatch until `PUBLISH_ALLOW_UPSTREAM=1`
is set in the service environment.

## Rollout and withdrawal

Reports land in `CurvineIO/test-reports`, which is the default destination for
both the workflow and `publish_night.py`. Use the `probe` channel to stage a new
report format or a questionable night, so no informal report reaches the
published listing; `release` writes the public listing.

If a report does land by mistake, `workflow_dispatch` with `withdraw: true` and
`withdraw_date: YYYY-MM-DD` runs the `report-ops` job, which dispatches
`curvine-container-report-withdraw`; the receiving workflow deletes that file and
Pages rebuilds. This removes the post, not the git history, so anything
un-sanitized must be handled as a history rewrite instead — and the lane never
uploads unsanitized content in the first place. The receiving repository prunes
probe posts after 3 days and release posts after 30.

## Report contract

- Path: `content/reports/YYYY-MM-DD-container-lane.md`
- Date: UTC calendar date of `run.json.started_at`, always rendered as
  `YYYY-MM-DDT00:00:00Z`. This keeps Hugo from treating the post as future
  content when the nightly run starts late in the UTC day.
- Front matter: `title`, `linkTitle`, `date`, `weight: -YYYYMMDD`,
  `tags: [container-lane, daily, go|no-go]`.
- Body H2 order: **Quality conclusion**, **Test results**, **Failures and
  attribution** (only when there are failures or a NO-GO), **Follow-up**, then
  the fixed **Publication note** used by the existing reports.
- No body H1; Hextra renders the front matter title as the page heading.
- Status cells are exactly `PASS` / `FAIL` / `SKIPPED`; no backticks around
  them, so Hextra can render status dots.

Verdict mapping:

| Run state | Verdict |
| --- | --- |
| `passed` | GO |
| `known_failures` (lane exit 0) | GO with known failures |
| `failed`, all failures in the known baseline (legacy v2) | GO with known failures |
| `failed`, at least one new failure | NO-GO |
| `failed`, a failed suite has no usable classification | NO-GO (fail closed) |
| `build_failed`, `deploy_failed`, `aborted` | NO-GO |
| leftover processes or mounts | NO-GO |

A NO-GO report is still a successful render; the lane itself owns the CI exit
code.

## Allowed and forbidden

Allowed:

- GO / NO-GO, profile or suite names, PASS/FAIL, counts, durations
- LTP case counts and return code
- benchmark values, units, baseline values, percentage deltas and row status
- failure **case names** after a strict character filter
- short root-cause sentences (key error, root cause, recommendation, risk) after
  the stricter evidence filter described below
- deploy phase name, status and duration
- `failure_attribution.phase` and `reason` enum values
- cleanup process and mount counts

Forbidden:

- `run_id`, commit, image digest, `package_version`, hostname, OS, kernel, user
- absolute paths, artifact paths, log paths, run directories
- timestamps other than the date-only front matter value
- URLs, IP addresses, secrets, raw error messages that fail the evidence filter
- CJK text, backticks, body H1, raw HTML, tables with mismatched columns

The generator enforces these rules and refuses to write an invalid report. The
receiving workflow validates the payload again before committing.

## LTP detail and performance

When the suite entries carry the optional `counts.real_failed` and
`counts.report_errors`, the LTP block becomes a per-suite table with the same
columns the historical full-chain report used:

`Suite | Status | Passed | Real failed | Skipped | Report errors | Return code`

`real_failed` falls back to `failed` and a missing return code prints `-`. A
suite that runs under more than one profile gets a `-2`, `-3` suffix so every
row stays readable. `Suites remaining` only appears when `run.json` carries the
optional `suites_expected` list; without it the report states what ran and says
nothing about what did not.

The performance block is optional too. `run.performance` holds this run's
measurements and nothing else; the baseline, the deltas and the per-row verdict
come from `config/container-perf-baseline.json` (override with `--baseline`).
That file is frozen per container environment and carries its host, image and
workload provenance; `config/full-chain-perf-baseline.json` serves only the
full-chain report:

- `#### Metadata operations` and `#### FIO read and write` print measured values
  next to the frozen baseline, the percentage delta and the row status.
- Row status is `pass`, `degraded` or `fail`, using the same thresholds as
  `lanes/profiles/perf_runner.py`: throughput at most `-10%` is degraded, at most
  `-20%` fails, and P99 15% or 50% worse than the baseline does the same.
- `gate_mode` decides whether the numbers matter for the release. `report_only`
  prints them and leaves the verdict alone; `blocking` turns a failed row into a
  NO-GO. With no frozen baseline every row reads `unknown`.

Both ends keep an explicit allow list for the unit headers — `Speed GiB/s` and
`Baseline Speed GiB/s` are the only names allowed to carry a slash, parentheses
stay banned everywhere, and the receiving `scripts/validate_report.py` re-checks
the same rule. Any other header with a slash, a parenthesis, a backtick or a link
is rejected on both sides.

## Root-cause attribution

The attribution blocks are the last piece of full-chain parity, and every one of
them is driven by evidence the lane writes. With none of it present the report is
byte-for-byte what it was before: no new headings, no extra gate row, and the
reconciliation table keeps its `Case names` column.

What the lane may add to `run.json` (the root-cause groups themselves are
injected by the local agent loop, not by the Actions lane — see
[container-lane.md](container-lane.md), "Failure analysis"):

- `failure_groups[]`: `id` (must start with `g-`), `class`, `layer`, `confidence`,
  `hypothesis`, `recommendation`, `issue` (a bare number such as `1701`, never a
  URL) and `cases[]`.
- `suites[].failed_cases[]`: `case`, optional `suite`, `status`, `error`, `group`.
- `suites[].counts.source_failed`: the log-side failure count, kept apart from the
  harness-reported `failed`.
- `risks[]`: up to eight sentences for the Follow-up section.

With that evidence the report renders `### Failure analysis` (one `#### <group id>`
block per group: class, failure layer, confidence, root cause, recommendation,
issue), `### Failed case summary` (`Case | Suite | Status | Key error | Root
group`), `### Common root-cause groups`, one bullet per group recommendation under
`### Next actions`, `- Related issue: **<n>**` under `### Defects and fixes`, the
`risks[]` bullets, and a `Failure attribution` row in Quality gates. That row
reports attribution quality only; it never turns a GO into a NO-GO. A case that
names a group no `failure_groups` entry declares loses the reference: it reads as
unattributed and the gate row goes FAIL.

Free text is the only place the public report quotes the lane, so it passes a
stricter filter than the rest of the document — 80 characters for a key error or a
group sentence, 160 for a risk, the character whitelist `[A-Za-z0-9 .,:()_/-]`, and
no absolute or home path, URL, IPv4 address, `sha256:` prefix or 7+ character hex
blob that could be a commit. Text that fails is dropped and the cell prints `-`;
nothing is escaped or published half redacted.

When any suite reports `source_failed`, the reconciliation table swaps its
`Case names` column for the legacy `Source failures` column and the delta becomes
reported minus source.

## Local checks

Render from a real or fixture run directory:

```bash
python3 tools/render_public_report.py /path/to/runs \
  --out /tmp/public-report.md \
  --meta /tmp/public-report.json
```

Merge every profile of a multi-suite night and render one report:

```bash
python3 tools/aggregate_runs.py /path/to/runs --out /tmp/aggregate.json
python3 tools/render_public_report.py --aggregate /tmp/aggregate.json \
  --out /tmp/public-report.md \
  --meta /tmp/public-report.json
```

Validate an existing report:

```bash
python3 tools/render_public_report.py --validate /tmp/public-report.md
```

Exercise the dispatch payload without network access:

```bash
python3 tools/publish_public_report.py \
  --report /tmp/public-report.md \
  --meta /tmp/public-report.json \
  --channel probe \
  --dry-run
```

Ask the destination repository to delete a report it already accepted:

```bash
python3 tools/publish_public_report.py \
  --meta /tmp/public-report.json --withdraw \
  --repo CurvineIO/test-reports --channel probe
```

## Full-chain reports

The full-chain nightly uses the same delivery path with a different kind. The
renderer is `tools/render_full_chain_report.py`; pass `--kind full-chain` to the
publisher so it dispatches `curvine-full-chain-report` with slug `full-chain`.
The destination validator accepts that slug with its own title, tags and
section list, and still allows the performance table header `SPEED GiB/s`.
See `docs/full-chain-expansion.md` for the matrix and rollout.

## Receiving workflow

`CurvineIO/test-reports` owns `.github/workflows/ingest-report.yml`. It:

1. accepts `repository_dispatch` types `curvine-container-report`,
   `curvine-container-report-withdraw`, `curvine-full-chain-report` and
   `curvine-full-chain-report-withdraw`;
2. validates `date`, `slug`, `channel`, size, front matter, tables and redaction
   rules;
3. writes `content/reports/YYYY-MM-DD-container-lane.md` for the `release`
   channel, or `content/_probe/YYYY-MM-DD-container-lane.md` for `probe`
   (overwriting the same day on rerun);
4. commits and pushes with its own token; a push made with `GITHUB_TOKEN` does
   not emit a push event, so the workflow then runs `gh workflow run pages.yml`
   (`workflow_dispatch` is exempt from that restriction) to rebuild the site.

Posts older than 30 days are pruned by the site's existing deploy workflow;
probe posts are pruned after 3 days.

## Rollout

1. Merge the generator and workflow steps with `PUBLISH_TEST_REPORTS` unset.
2. Run one hosted lane and inspect `runs/public-report.md` in the artifact.
3. Confirm the receiving workflow exists in `CurvineIO/test-reports` and passes
   its validator locally against the generated file.
4. Set `PUBLISH_TEST_REPORTS=true`, `TEST_REPORTS_CHANNEL=probe` and
   `TEST_REPORTS_DISPATCH_TOKEN`; confirm a probe post is committed but never
   rendered.
5. Switch `TEST_REPORTS_CHANNEL` to `release` only after the Hugo build
   succeeds, then verify the published URL returns 200 and that the prune steps
   remove only their own retention window.
