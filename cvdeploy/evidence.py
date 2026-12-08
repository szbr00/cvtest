"""Evidence text shaping and LTP log parsing shared by the lane writers.

Public reports only publish text that matches the whitelist in
docs/container-report-evidence.md. Writers shape the text here, so the report
chain never has to truncate, escape or half-sanitize raw output.
"""

import os
import re

SAFE_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 .,:()_/-"
)
FORBIDDEN = (
    re.compile(r"://"),
    re.compile(r"sha256:"),
    re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"),
    re.compile(r"(?:^|\s)/(?!/)"),
    re.compile(r"\b[0-9a-f]{7,}\b", re.IGNORECASE),
)
STAT_RE = re.compile(r"tag=([^\s]+).*?stat=(\d+)")
SKIP_STAT = 32


def safe_text(value, limit=80):
    """Return publishable text, or an empty string when nothing survives."""
    text = "".join(char if char in SAFE_CHARS else " " for char in str(value or ""))
    text = " ".join(text.split())
    if not text or any(pattern.search(text) for pattern in FORBIDDEN):
        return ""
    if len(text) > limit:
        cut = text.rfind(" ", limit // 2, limit)
        text = text[:cut] if cut > 0 else text[:limit]
        text = text.rstrip()
    return text


def slug(value):
    text = re.sub(r"[^a-z0-9._-]+", "-", str(value or "").lower()).strip("-._")
    return text or "suite"


def ltp_exclusions(cvtest_root):
    """Return the LTP tags removed by suites/ltp/exclusions/*.txt."""
    tags = set()
    directory = os.path.join(str(cvtest_root), "suites", "ltp", "exclusions")
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return tags
    for name in names:
        if not name.endswith(".txt"):
            continue
        try:
            with open(os.path.join(directory, name), "r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    tags.add(line.split()[0])
        except OSError:
            continue
    return tags


def parse_ltp_cases(log_path, return_code, fallback):
    """Parse runltp's log into {tag: (status, raw line)}.

    runltp writes the test's own exit code into stat; 0 passes, 32 (TCONF) is
    a skip, everything else fails. Only the last startup= block counts so a
    repeated tag keeps its latest result.
    """
    cases = {}
    try:
        with open(str(log_path), "r", encoding="utf-8", errors="ignore") as handle:
            lines = handle.read().splitlines()
    except OSError:
        lines = []
    start = 0
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].strip().startswith("startup="):
            start = index + 1
            break
    for line in lines[start:]:
        match = STAT_RE.search(line)
        if not match:
            continue
        stat = int(match.group(2))
        if stat == 0:
            status = "PASSED"
        elif stat == SKIP_STAT:
            status = "SKIPPED"
        else:
            status = "FAILED"
        cases[match.group(1)] = (status, line.strip())
    if not cases:
        cases[fallback] = ("PASSED" if return_code == 0 else "FAILED", "no test cases in log")
    return cases
