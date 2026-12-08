# Public test report

The container lane produces one sanitized Markdown report per run and can
dispatch it to [`CurvineIO/test-reports`](https://github.com/CurvineIO/test-reports).
The public site publishes results only; the private `run.json`, logs, paths and
host details never leave the Actions artifact.

## Pipeline

```
run.json + suite result files
  -> tools/render_public_report.py
     -> runs/public-report.md      (strict public Markdown)
     -> runs/public-report.json    (date, slug, filename, verdict, bytes)
  -> tools/publish_public_report.py
     -> repository_dispatch to CurvineIO/test-reports
        -> .github/workflows/ingest-report.yml
           -> content/reports/YYYY-MM-DD-container-lane.md
              -> existing pages.yml builds and deploys the site
```

The report is generated on every run, including failures. Publication is
opt-in:

| Gate | Meaning |
| --- | --- |
| `vars.PUBLISH_TEST_REPORTS == 'true'` | Repository variable in the cvtest repo |
| `schedule` event | Scheduled runs publish automatically when the gate is on |
| `workflow_dispatch` + `publish: true` | Manual runs publish only when asked |
| `secrets.TEST_REPORTS_DISPATCH_TOKEN` | Fine-grained token with **Contents: read and write** on `CurvineIO/test-reports`; `repository_dispatch` requires contents write |

A classic PAT would need the `repo` scope. The receiving repository commits with
its own `GITHUB_TOKEN`; cvtest never gets direct write access to the public site.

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
- failure **case names** after a strict character filter
- deploy phase name, status and duration
- `failure_attribution.phase` and `reason` enum values
- cleanup process and mount counts

Forbidden:

- `run_id`, commit, image digest, `package_version`, hostname, OS, kernel, user
- absolute paths, artifact paths, log paths, run directories
- timestamps other than the date-only front matter value
- URLs, IP addresses, secrets, raw error messages
- CJK text, backticks, body H1, raw HTML, tables with mismatched columns

The generator enforces these rules and refuses to write an invalid report. The
receiving workflow validates the payload again before committing.

## Local checks

Render from a real or fixture run directory:

```bash
python3 tools/render_public_report.py /path/to/runs \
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
  --dry-run
```

## Receiving workflow

`CurvineIO/test-reports` owns
`.github/workflows/ingest-report.yml`. It:

1. accepts `repository_dispatch` type `curvine-container-report`;
2. validates `date`, `slug`, size, front matter, tables and redaction rules;
3. writes `content/reports/YYYY-MM-DD-container-lane.md` (overwriting the same
   day on rerun);
4. commits and pushes with its own token, which triggers the existing Pages
   build.

Posts older than 30 days are pruned by the site's existing deploy workflow.

## First rollout

1. Merge the generator and workflow steps with `PUBLISH_TEST_REPORTS` unset.
2. Run one hosted lane and inspect `runs/public-report.md` in the artifact.
3. Add the receiving workflow and run its validator locally against the
   generated file.
4. Set `PUBLISH_TEST_REPORTS=true` and `TEST_REPORTS_DISPATCH_TOKEN` only after
   the Hugo build succeeds.
5. Verify the published URL returns 200 and that the 30-day prune does not
   remove unrelated reports.
