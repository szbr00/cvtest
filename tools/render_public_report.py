#!/usr/bin/env python3
"""Render a public, sanitized container-lane report from run.json.

The output is the Markdown consumed by CurvineIO/test-reports. It must not
contain run ids, paths, hostnames, commits, image digests, timestamps, URLs,
CJK text, backticks, or a body H1. Only results that the public report policy
allows are projected from the private run directory.

Exit status reports whether a valid report was produced; a NO-GO report is a
successful render. Invalid input or a policy violation exits 2.
"""

import argparse
import datetime
import json
import os
import re
import sys

SLUG = "container-lane"
EVENT_TYPE = "curvine-container-report"
MAX_BYTES = 50000
MAX_CASES = 50

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
WEIGHT_RE = re.compile(r"^-?\d{8}$")
SAFE_SUITE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}:[a-z0-9][a-z0-9._-]{0,63}$")
SAFE_TOOL_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
SAFE_CASE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
SAFE_WORD_RE = re.compile(r"^[a-z][a-z_]{0,63}$")

DEPLOY_PHASES = ("preflight", "build", "artifact", "deploy", "readiness", "suite", "tests", "teardown")
DEPLOY_STATUS = {"passed": "PASS", "failed": "FAIL", "skipped": "SKIPPED"}
SUITE_STATUS = {"passed": "PASS", "failed": "FAIL", "skipped": "SKIPPED"}

CJK_RE = re.compile(r"[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]")
H1_RE = re.compile(r"^# ", re.M)
FORBIDDEN = (
    (re.compile(r"(?:^|[\s(\[])/(?:data|var|home|root|tmp|opt|usr|etc|workspace|cvtest|runs|mnt)(?:/|\b)"), "absolute path"),
    (re.compile(r"~[/\\]"), "home path"),
    (re.compile(r"file://", re.I), "file URL"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "IPv4 address"),
    (re.compile(r"(?<![:A-Za-z0-9])::(?!:)"), "IPv6 address"),
    (re.compile(r"\bsha256:", re.I), "image digest"),
    (re.compile(r"\b[0-9a-f]{40}\b"), "commit hash"),
    (re.compile(r"\b[0-9a-f]{64}\b"), "digest hash"),
    (re.compile(r"\b\d{8}_\d{6}\b"), "run id"),
    (re.compile(r"[a-z][a-z0-9+.-]*://", re.I), "URL"),
    (re.compile(r"<[A-Za-z/!]"), "raw HTML"),
    (re.compile(r"\\\\"), "UNC path"),
)


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _parse_time(value):
    text = str(value or "").strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.astimezone(datetime.timezone.utc)


def report_date(started_at):
    parsed = _parse_time(started_at)
    if parsed is None:
        return None
    return parsed.strftime("%Y-%m-%d")


def find_run_json(root):
    root = os.path.abspath(root)
    if os.path.isfile(root):
        return root if os.path.basename(root) == "run.json" else None
    direct = os.path.join(root, "run.json")
    if os.path.isfile(direct):
        return direct
    candidates = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if name not in ("work", "logs", "suites")]
        if "run.json" in filenames:
            candidates.append(os.path.join(dirpath, "run.json"))
    if not candidates:
        return None
    return max(candidates, key=os.path.getmtime)


def _inside(base, path):
    base = os.path.realpath(base)
    path = os.path.realpath(path)
    return path == base or path.startswith(base + os.sep)


def _int(value, default=0):
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(value, 0)


def _duration(ms):
    if not isinstance(ms, (int, float)) or ms < 0:
        return "-"
    seconds = float(ms) / 1000.0
    if seconds < 60:
        return "%.1fs" % seconds
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return "%dm%02.0fs" % (minutes, seconds)
    hours, minutes = divmod(minutes, 60)
    return "%dh%02.0fm" % (hours, minutes)


def _plural(count, singular, plural=None):
    return singular if count == 1 else (plural or singular + "s")


def _cell(value):
    text = "-" if value in (None, "") else str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def _table(header, rows):
    lines = ["| " + " | ".join(header) + " |",
             "| " + " | ".join("---" for _ in header) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(_cell(item) for item in row) + " |")
    return lines


def _unique(values):
    seen = set()
    items = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            items.append(value)
    return items


def _safe_cases(values):
    cases = []
    for value in values or []:
        if isinstance(value, str) and SAFE_CASE_RE.match(value):
            cases.append(value)
    return cases


def _suite_details(run, run_dir):
    details = []
    for entry in run.get("suites") or []:
        if not isinstance(entry, dict):
            continue
        tool = entry.get("tool")
        suite = entry.get("suite")
        if not isinstance(tool, str) or not SAFE_TOOL_RE.match(tool):
            tool = "unknown"
        if not isinstance(suite, str) or not SAFE_SUITE_RE.match(suite):
            suite = "unknown:unknown"
        result = {}
        known = None
        new = None
        failed_cases = []
        known_cases = []
        new_cases = []
        stale_cases = []
        return_code = None
        rel = entry.get("json_path")
        base_dir = entry["run_dir"] if isinstance(entry.get("run_dir"), str) and os.path.isabs(entry["run_dir"]) else run_dir
        if isinstance(rel, str) and not os.path.isabs(rel):
            result_path = os.path.join(base_dir, rel)
            if _inside(base_dir, result_path) and os.path.isfile(result_path):
                result = _read_json(result_path)
                sibling = os.path.join(os.path.dirname(result_path), "known_failures.json")
                if os.path.isfile(sibling):
                    classified = _read_json(sibling)
                    known = _int(classified.get("known"), None)
                    new = _int(classified.get("new"), None)
                    known_cases = _safe_cases(classified.get("known_cases"))
                    new_cases = _safe_cases(classified.get("new_cases"))
                    stale_cases = _safe_cases(classified.get("stale_entries"))
                failed_cases = _safe_cases(
                    case.get("name")
                    for case in result.get("test_cases") or []
                    if isinstance(case, dict) and case.get("status") == "FAILED"
                )
                value = result.get("return_code", result.get("exit_code"))
                if isinstance(value, int) and not isinstance(value, bool):
                    return_code = value
        counts = entry.get("counts") or {}
        details.append({
            "tool": tool,
            "suite": suite,
            "status": SUITE_STATUS.get(entry.get("status"), "FAIL"),
            "total": _int(counts.get("total")),
            "passed": _int(counts.get("passed")),
            "failed": _int(counts.get("failed")),
            "skipped": _int(counts.get("skipped")),
            "duration_ms": entry.get("duration_ms"),
            "known": known,
            "new": new,
            "failed_cases": failed_cases,
            "known_cases": known_cases,
            "new_cases": new_cases,
            "stale_cases": stale_cases,
            "return_code": return_code,
        })
    return details


def compute_verdict(run, details):
    status = run.get("status")
    attribution = run.get("failure_attribution")
    cleanup = run.get("cleanup") or {}
    cleanup_ok = (_int(cleanup.get("processes_left")) == 0 and
                  _int(cleanup.get("mounts_left")) == 0)
    classified = [item for item in details if item["new"] is not None]
    known_total = sum(item["known"] or 0 for item in classified)
    new_total = sum(item["new"] or 0 for item in classified)

    if status in ("build_failed", "deploy_failed", "aborted", "timeout", "harness_error"):
        return "NO-GO", new_total, known_total
    if isinstance(attribution, dict) and attribution:
        return "NO-GO", new_total, known_total
    if not cleanup_ok:
        return "NO-GO", new_total, known_total
    if any(item["status"] == "FAIL" and
           (item["new"] is None or (item["known"] or 0) == 0) for item in details):
        return "NO-GO", new_total, known_total
    if status == "passed":
        if not details:
            return "NO-GO", new_total, known_total
        return "GO", new_total, known_total
    if status == "known_failures":
        if details and new_total == 0:
            return "GO", new_total, known_total
        return "NO-GO", new_total, known_total
    if status == "failed":
        if classified and new_total == 0 and known_total > 0:
            return "GO", new_total, known_total
    return "NO-GO", new_total, known_total


def _gate_row(name, criterion, actual, ok):
    return [name, criterion, actual, "PASS" if ok else "FAIL"]


def _case_section(title, cases, count=None, missing=None):
    lines = ["### " + title, ""]
    if cases:
        shown = cases[:MAX_CASES]
        for case in shown:
            lines.append("- " + case)
        remaining = (count if isinstance(count, int) else len(cases)) - len(shown)
        if remaining > 0:
            lines.append("- and **%d** more" % remaining)
    elif isinstance(count, int) and count > 0:
        lines.append("**%d** %s recorded; case names are unavailable."
                     % (count, _plural(count, "failure")))
    elif missing:
        lines.append(missing)
    else:
        lines.append("None.")
    lines.append("")
    return lines


def render(run, run_dir, profiles=None):
    date = report_date(run.get("started_at"))
    if not date:
        raise ValueError("run.json has no parseable started_at")
    details = _suite_details(run, run_dir)
    verdict, new_total, known_total = compute_verdict(run, details)
    go = verdict == "GO"
    status = run.get("status")
    cleanup = run.get("cleanup") or {}
    processes_left = _int(cleanup.get("processes_left"))
    mounts_left = _int(cleanup.get("mounts_left"))
    attribution = run.get("failure_attribution")
    attribution = attribution if isinstance(attribution, dict) else {}

    suite_total = len(details)
    suite_passed = sum(1 for item in details if item["status"] == "PASS")
    suite_skipped = sum(1 for item in details if item["status"] == "SKIPPED")

    profile_total = len(profiles or [])
    profiles_passed = sum(1 for item in profiles or [] if item.get("result") == "PASS")
    profiles_failed = profile_total - profiles_passed
    if profiles and profiles_failed and go:
        # A profile that never reached passed or known_failures is a night-level
        # regression even when its suites report no new case names.
        verdict, go = "NO-GO", False

    if profiles:
        headline = ("Container lane **%s**; ran **%d** profiles, **%d** passed, "
                    "**%d** failed."
                    % ("PASSED" if go else "FAILED", profile_total, profiles_passed,
                       profiles_failed))
    elif go and known_total:
        headline = ("Container lane **PASSED** with **%d** known %s; no new regressions."
                    % (known_total, _plural(known_total, "failure")))
    elif go:
        headline = "Container lane **PASSED**; no failures were reported."
    elif status == "build_failed":
        headline = "Container lane **FAILED** during the build; deploy and suites did not run."
    elif status in ("deploy_failed", "aborted"):
        headline = "Container lane **FAILED** before the suites completed."
    else:
        headline = ("Container lane **FAILED**; **%d** new %s %s detected."
                    % (new_total, _plural(new_total, "failure"),
                       "was" if new_total == 1 else "were"))

    build_ok = status != "build_failed"
    build_actual = "failed" if status == "build_failed" else (
        "completed" if run.get("build") or run.get("suites") else "not recorded")
    suite_ok = suite_total > 0 and all(
        item["status"] in ("PASS", "SKIPPED")
        or (item["new"] == 0 and (item["known"] or 0) > 0) for item in details)
    new_ok = new_total == 0 and not any(
        item["status"] == "FAIL" and
        (item["new"] is None or (item["known"] or 0) == 0) for item in details)
    cleanup_ok = processes_left == 0 and mounts_left == 0

    quality_rows = [
        _gate_row("Profiles" if profiles else "Container lane",
                  "Every profile deployed and every suite passed or was classified as known"
                  if profiles else
                  "Deploy completed and every suite passed or was classified as known",
                  "%d/%d profiles passed, %d known %s"
                  % (profiles_passed, profile_total, known_total, _plural(known_total, "failure"))
                  if profiles else
                  "%d/%d suites passed, %d skipped, %d known %s"
                  % (suite_passed, suite_total, suite_skipped, known_total,
                     _plural(known_total, "failure")),
                  profiles_failed == 0 if profiles else suite_ok),
        _gate_row("New regressions",
                  "No failures outside the known baseline",
                  "%d new %s" % (new_total, _plural(new_total, "failure")),
                  new_ok),
        _gate_row("Build",
                  "Scoped build produced a usable dist",
                  build_actual,
                  build_ok),
        _gate_row("Resource cleanup",
                  "No leftover processes or mounts",
                  "%d processes / %d mounts" % (processes_left, mounts_left),
                  cleanup_ok),
    ]

    if profiles and go:
        conclusion = ("All **%d** profiles ran without new regressions; **%d** known %s "
                      "remain in the baseline."
                      % (profile_total, known_total, _plural(known_total, "failure")))
        if known_total == 0:
            conclusion = "All **%d** profiles passed with no failures." % profile_total
    elif profiles:
        conclusion = ("**%d** of **%d** profiles did not pass. Resolve them before the "
                      "next release decision." % (profiles_failed, profile_total))
    elif go:
        conclusion = ("The container lane passed. No new regressions were found; "
                      "**%d** known %s remain in the baseline."
                      % (known_total, _plural(known_total, "failure")))
        if known_total == 0:
            conclusion = "The container lane passed with no failures."
    elif status == "build_failed":
        conclusion = ("The build failed, so deploy and suites were not attempted. "
                      "Fix the build before the next release decision.")
    elif isinstance(attribution, dict) and attribution:
        phase = attribution.get("phase")
        phase = phase if phase in DEPLOY_PHASES else "unknown"
        conclusion = ("The lane failed in the **%s** phase. Review the failed phase "
                      "before the next release decision." % phase)
    else:
        conclusion = ("The container lane did not pass. Review the failed suites and "
                      "new failures before the next release decision.")

    lines = [
        "---",
        'title: "Curvine container lane daily test report - %s"' % date,
        'linkTitle: "%s container-lane"' % date,
        "date: %sT00:00:00Z" % date,
        "weight: -%s" % date.replace("-", ""),
        "tags: [container-lane, daily, %s]" % ("go" if go else "no-go"),
        "---",
        "",
        "## Quality conclusion",
        "",
        "### Executive summary",
        "",
        "> [%s]" % ("!TIP" if go else "!CAUTION"),
        "> Release decision: **%s**. %s" % (verdict, headline),
        "",
        "### Quality gates",
        "",
    ]
    lines += _table(["Gate", "Criterion", "Actual", "Verdict"], quality_rows)
    lines += ["", "### Conclusion", "", conclusion, "", "## Test results", ""]

    if profiles:
        lines += ["### Profile summary", ""]
        lines += _table(
            ["Profile", "Preflight", "Result", "Duration", "Class", "Cleanup"],
            [[item["name"], item["preflight"], item["result"],
              _duration(item["duration_ms"]), item["class"], item["cleanup"]]
             for item in profiles],
        )
        lines.append("")

    if details:
        lines += ["### Suite summary", ""]
        rows = []
        for item in details:
            rows.append([
                item["suite"],
                item["status"],
                item["total"],
                item["passed"],
                item["failed"],
                item["skipped"],
                "-" if item["known"] is None else item["known"],
                "-" if item["new"] is None else item["new"],
                _duration(item["duration_ms"]),
            ])
        lines += _table(
            ["Suite", "Result", "Total", "Passed", "Failed", "Skipped",
             "Known", "New", "Duration"],
            rows,
        )
        lines.append("")
    else:
        lines += ["### Suite summary", "", "No suites ran.", ""]

    ltp = next((item for item in details if item["tool"] == "ltp"), None)
    if ltp:
        lines += [
            "### LTP", "",
            "- Status: **%s**" % ltp["status"],
            "- Cases: **%d** passed / **%d** failed / **%d** skipped"
            % (ltp["passed"], ltp["failed"], ltp["skipped"]),
        ]
        if ltp["return_code"] is not None:
            lines.append("- Return code: **%d**" % ltp["return_code"])
        lines.append("")

    deploy = []
    for stage in run.get("deploy") or []:
        if not isinstance(stage, dict):
            continue
        name = stage.get("name")
        if name not in DEPLOY_PHASES:
            continue
        deploy.append([
            name,
            DEPLOY_STATUS.get(stage.get("status"), "FAIL"),
            _duration(stage.get("duration_ms")),
        ])
    if deploy and not profiles:
        lines += ["### Deploy", ""]
        lines += _table(["Phase", "Status", "Duration"], deploy)
        lines.append("")

    failed_or_known = bool(new_total or known_total or attribution or not go)
    if failed_or_known:
        lines += ["## Failures and attribution", ""]
        new_cases = _unique(
            case for item in details for case in (item["new_cases"] or item["failed_cases"]))
        known_cases = _unique(case for item in details for case in item["known_cases"])
        lines += _case_section(
            "New failures", new_cases, len(new_cases),
            "No new failures." if not new_total else None)
        if known_total or known_cases:
            lines += _case_section("Known failures", known_cases, len(known_cases))
        if attribution:
            phase = attribution.get("phase")
            reason = attribution.get("reason")
            if isinstance(phase, str) and phase in DEPLOY_PHASES:
                reason_text = reason if isinstance(reason, str) and SAFE_WORD_RE.match(reason) else "not recorded"
                lines += ["### Attribution", "",
                          "Phase: **%s**. Reason: **%s**." % (phase, reason_text), ""]
        elif status == "failed":
            lines += ["### Attribution", "",
                      "Source-test failures are classified against the known baseline.", ""]
        rows = []
        for item in details:
            named = len(set(item["failed_cases"]) | set(item["new_cases"] or [])
                        | set(item["known_cases"] or []))
            if not item["failed"] and not named:
                continue
            rows.append([
                item["suite"],
                item["failed"],
                named if named else "-",
                item["failed"] - named if named else 0,
            ])
        if rows:
            lines += ["### Failed case reconciliation", ""]
            lines += _table(["Suite", "Reported failures", "Case names", "Delta"], rows)
            lines.append("")

    stale = _unique(case for item in details for case in (item["stale_cases"] or []))
    lines += ["## Follow-up", "", "### Defects and fixes", ""]
    if not go and new_total:
        lines.append("Open a product defect for each new failure case, then rerun the lane.")
    elif not go:
        lines.append("Attribute the failed phase, fix the cause, then rerun the lane.")
    elif known_total:
        lines.append("Known failures stay in the baseline until they pass consistently.")
    else:
        lines.append("No defects were found in this run.")
    lines += ["", "### Risks", ""]
    if stale:
        lines.append("**%d** baseline %s no longer failed; remove them in a reviewed change."
                     % (len(stale), _plural(len(stale), "entry", "entries")))
    elif known_total:
        lines.append("**%d** known %s remain in the nightly baseline."
                     % (known_total, _plural(known_total, "failure")))
    else:
        lines.append("No known risks were recorded.")
    lines += ["", "### Next actions", ""]
    if go:
        lines.append("The nightly lane reruns automatically. Keep the baseline under review.")
    else:
        lines.append("Fix the failures and rerun the lane; do not publish a GO decision.")
    lines += ["", "## Publication note", "",
              "This public report contains only sanitized test outcomes. Private execution evidence remains internal.",
              ""]

    text = "\n".join(lines)
    meta = {
        "date": date,
        "slug": SLUG,
        "filename": "%s-%s.md" % (date, SLUG),
        "verdict": verdict,
        "bytes": len(text.encode("utf-8")),
    }
    return text, meta


def _front_matter(text):
    if not text.startswith("---\n"):
        return None, None
    parts = text.split("---", 2)
    if len(parts) != 3:
        return None, None
    return parts[1], parts[2]


def _front_value(front, key):
    match = re.search(r"^%s:\s*(.+)$" % re.escape(key), front, re.M)
    return match.group(1).strip() if match else None


def validate_document(text, expected_date=None):
    errors = []
    front, body = _front_matter(text)
    if front is None:
        return ["missing or malformed front matter"]
    if "`" in text:
        errors.append("backticks in report")
    if CJK_RE.search(text):
        errors.append("CJK text in report")
    if H1_RE.search(body):
        errors.append("H1 in body")
    for pattern, label in FORBIDDEN:
        if pattern.search(text):
            errors.append("forbidden %s in report" % label)
    if "<" in text:
        errors.append("raw angle bracket in report")
    alerts = body.count("> [!TIP]") + body.count("> [!CAUTION]")
    if alerts != 1:
        errors.append("expected exactly one GO/NO-GO alert")
    if "## Quality conclusion" not in body:
        errors.append("missing Quality conclusion")
    if "## Test results" not in body:
        errors.append("missing Test results")

    date_value = _front_value(front, "date")
    match = re.match(r"^(\d{4}-\d{2}-\d{2})T00:00:00Z$", date_value or "")
    date_text = None
    if not match:
        errors.append("date must be YYYY-MM-DDT00:00:00Z")
    else:
        date_text = match.group(1)
        if expected_date and date_text != expected_date:
            errors.append("front matter date does not match report date")
        if DATE_RE.match(date_text):
            try:
                parsed = datetime.date.fromisoformat(date_text)
                if parsed > datetime.datetime.now(datetime.timezone.utc).date():
                    errors.append("date is in the future")
            except ValueError:
                errors.append("invalid date")
    weight = _front_value(front, "weight")
    expected_weight = "-" + date_text.replace("-", "") if date_text else None
    if not weight or not WEIGHT_RE.match(weight) or weight != expected_weight:
        errors.append("weight must be -YYYYMMDD")
    title = _front_value(front, "title")
    link_title = _front_value(front, "linkTitle")
    tags = _front_value(front, "tags")
    if date_text:
        expected_title = '"Curvine container lane daily test report - %s"' % date_text
        expected_link = '"%s container-lane"' % date_text
        if title != expected_title:
            errors.append("unexpected title")
        if link_title != expected_link:
            errors.append("unexpected linkTitle")
    else:
        if not title:
            errors.append("missing title")
        if not link_title:
            errors.append("missing linkTitle")
    if not tags or not (tags.startswith("[container-lane, daily, ") and tags.endswith("]")):
        errors.append("missing container-lane tag")
    elif "> [!TIP]" in body and tags != "[container-lane, daily, go]":
        errors.append("GO alert and tags disagree")
    elif "> [!CAUTION]" in body and tags != "[container-lane, daily, no-go]":
        errors.append("NO-GO alert and tags disagree")

    lines = body.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        if re.match(r"^\| .+\|$", line) and index + 1 < len(lines) and re.match(r"^\|[-: |]+\|$", lines[index + 1]):
            cells = lambda value: value.strip().strip("|").split("|")
            header = cells(line)
            separator = cells(lines[index + 1])
            if len(header) != len(separator):
                errors.append("table header/separator width mismatch: %s" % line)
            for name in header:
                if "/" in name or "(" in name or ")" in name:
                    errors.append("unsupported character in table header: %s" % name)
            row_index = index + 2
            while row_index < len(lines) and lines[row_index].startswith("|"):
                if len(cells(lines[row_index])) != len(header):
                    errors.append("table row width mismatch: %s" % lines[row_index])
                row_index += 1
            if index > 0 and lines[index - 1].strip():
                errors.append("table is not preceded by a blank line")
            if row_index < len(lines) and lines[row_index].strip():
                errors.append("table is not followed by a blank line")
            index = row_index
            continue
        index += 1

    size = len(text.encode("utf-8"))
    if size > MAX_BYTES:
        errors.append("report is %d bytes, above the %d byte limit" % (size, MAX_BYTES))
    return errors


def _write(path, data):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(data)
    os.replace(tmp, path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", help="run directory, runs root, or run.json")
    parser.add_argument("--aggregate", metavar="FILE",
                        help="merged document from tools/aggregate_runs.py")
    parser.add_argument("--out", help="write the Markdown report here")
    parser.add_argument("--meta", help="write dispatch metadata JSON here")
    parser.add_argument("--validate", metavar="FILE", help="validate an existing report")
    args = parser.parse_args(argv)

    if args.validate:
        try:
            with open(args.validate, "r", encoding="utf-8") as handle:
                text = handle.read()
        except OSError as exc:
            print("cannot read %s: %s" % (args.validate, exc), file=sys.stderr)
            return 2
        errors = validate_document(text)
        for error in errors:
            print("invalid: %s" % error, file=sys.stderr)
        if errors:
            return 2
        print("report ok (%d bytes)" % len(text.encode("utf-8")))
        return 0

    if args.aggregate:
        run = _read_json(args.aggregate)
        if not run:
            print("cannot read %s" % args.aggregate, file=sys.stderr)
            return 2
        profiles = run.get("profiles") or None
        root = args.path or os.path.dirname(os.path.abspath(args.aggregate))
        run_json = None
    else:
        if not args.path:
            parser.error("path is required unless --validate or --aggregate is used")
        run_json = find_run_json(args.path)
        if not run_json:
            print("no run.json under %s" % args.path, file=sys.stderr)
            return 2
        run = _read_json(run_json)
        profiles = None
        root = os.path.dirname(run_json)
    if not run:
        print("cannot read the run document" if run_json is None else "cannot read %s" % run_json,
              file=sys.stderr)
        return 2
    try:
        text, meta = render(run, root, profiles)
    except ValueError as exc:
        print("cannot render: %s" % exc, file=sys.stderr)
        return 2
    errors = validate_document(text, meta["date"])
    if errors:
        for error in errors:
            print("invalid report: %s" % error, file=sys.stderr)
        return 2
    if args.out:
        _write(args.out, text)
    else:
        sys.stdout.write(text)
    if args.meta:
        _write(args.meta, json.dumps(meta, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
