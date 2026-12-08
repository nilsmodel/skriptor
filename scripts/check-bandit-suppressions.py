#!/usr/bin/env python3
"""Check that every Bandit suppression names exactly the findings of its line (CI job "sast").

A ``# nosec`` does not stay on its line: Bandit applies it to the whole node a test
checks (B105: the dict around the value, B106 and the subprocess tests: the call), so a
misplaced one hides other findings. Bandit also drops test IDs it does not know, and a
``# nosec`` left without any switches off every test for all it covers. This reads the
report of a Bandit run with ``--ignore-nosec`` (every finding, suppressed or not) and
fails unless

- Bandit scanned every file (a file it cannot parse, on the CI's Python, is skipped
  without failing the run),
- every finding has a ``# nosec`` naming its test ID on the finding's own line (for a
  finding on a string over several lines: on the line where the string ends, the only
  place a comment can go, if Bandit's range of the finding reaches it and no other
  ``# nosec`` comes earlier in that range: Bandit reads only the first one there), and
- every ``# nosec`` names only test IDs (``B`` and three digits, separated by spaces) and
  exactly those of the findings on its line: no other ID, no stale suppression.

Usage (CI, from the repository root, after the Bandit run that writes the report):
  python3 scripts/check-bandit-suppressions.py bandit-all.json

Prints one annotation per problem and exits 1; exits 0 when there is none.
Standard library only.
"""

from __future__ import annotations

import io
import json
import re
import sys
import tokenize
from collections import defaultdict
from pathlib import Path

# Bandit's own pattern (bandit/core/manager.py): a nosec anywhere in a comment, the
# tests up to the next "#". Matched without case here, so that an upper-case marker,
# which Bandit ignores, is reported instead of silently doing nothing.
NOSEC = re.compile(r"#\s*nosec:?\s*(?P<tests>[^#]+)?", re.IGNORECASE)
# How Bandit reads the tests: of "B603,B607" it keeps only the last.
NOSEC_TESTS = re.compile(r"(?:(B\d+|[a-z\d_]+),?)+", re.IGNORECASE)
TEST_ID = re.compile(r"B\d{3}")


def _scan(source: str) -> tuple[dict[int, str], dict[int, int]]:
    """Comments by line, and the end line of every string that starts on an earlier line."""
    comments: dict[int, str] = {}
    string_end: dict[int, int] = {}
    fstrings: list[int] = []
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type == tokenize.COMMENT:
            comments[tok.start[0]] = tok.string
        elif tok.type == tokenize.STRING and tok.end[0] > tok.start[0]:
            string_end[tok.start[0]] = tok.end[0]
        elif tok.type == getattr(tokenize, "FSTRING_START", None):
            fstrings.append(tok.start[0])
        elif tok.type == getattr(tokenize, "FSTRING_END", None):
            start = fstrings.pop()
            if tok.end[0] > start:
                string_end[start] = tok.end[0]
    return comments, string_end


def check(report: dict, root: Path) -> list[str]:
    problems = [
        f"{e.get('filename', '(no file)')}:1: Bandit could not scan this file"
        f" ({e.get('reason', 'no reason given')}); it must parse on the CI's Python"
        for e in report.get("errors", [])
    ]
    found: dict[str, dict[int, set[str]]] = defaultdict(lambda: defaultdict(set))
    # Files Bandit could not scan are reported above; they may not even tokenize.
    skipped = {e.get("filename") for e in report.get("errors", [])}
    sources: dict[str, tuple[dict[int, str], dict[int, int]]] = {}
    names = set(report.get("metrics", {})) | {r["filename"] for r in report["results"]}
    for name in sorted(names - {"_totals"} - skipped):
        try:
            sources[name] = _scan((root / name).read_text())
        except (OSError, SyntaxError, UnicodeDecodeError, tokenize.TokenError) as e:
            problems.append(f"{name}:1: cannot read this file to check its suppressions ({e})")
    for result in report["results"]:
        name, line, test = result["filename"], result["line_number"], result["test_id"]
        if name not in sources:
            continue
        comments, string_end = sources[name]
        # The line that can carry the suppression of this finding: its own, or the end of
        # a string over several lines that starts there, if Bandit's range for the finding
        # reaches it (not for a finding in an f-string's replacement field, say).
        span = result.get("line_range", [line])
        end = string_end.get(line)
        target = end if end is not None and end in span else line
        if target != line:
            # Bandit takes the first nosec within the range, which can start before the
            # finding's line (and one on that line): a suppression at the end of the string
            # behind another one is ignored.
            earlier = [n for n in sorted(comments) if n < target and n in span]
            earlier = [n for n in earlier if NOSEC.search(comments[n])]
            if earlier:
                problems.append(
                    f"{name}:{target}: Bandit reads only the first `# nosec` within lines"
                    f" {span[0]}-{span[-1]} (line {earlier[0]}), so none here reaches the"
                    f" {test} of line {line}; restructure the code"
                )
        found[name][target].add(test)
    for name, (comments, _) in sorted(sources.items()):
        lines = found.get(name, {})
        marked: dict[int, set[str]] = {}
        for line, comment in sorted(comments.items()):
            m = NOSEC.search(comment)
            if not m:
                continue
            tests = m.group("tests") or ""
            words = [t.group(1) for t in NOSEC_TESTS.finditer(tests)]
            if not comment[m.start() :].startswith("# nosec ") or not words:
                problems.append(f"{name}:{line}: write it as `# nosec <test IDs>  # <reason>`")
            if "," in tests:
                problems.append(
                    f"{name}:{line}: separate the test IDs with spaces"
                    " (Bandit reads `B603,B607` as B607 alone)"
                )
            others = [w for w in words if not TEST_ID.fullmatch(w)]
            if others:
                problems.append(
                    f"{name}:{line}: `# nosec` names {', '.join(others)}, not test IDs"
                    " (a reason goes after a second `#`)"
                )
            marked[line] = {w for w in words if TEST_ID.fullmatch(w)}
        for line in sorted(set(marked) | set(lines)):
            have, need = marked.get(line, set()), lines.get(line, set())
            for test in sorted(need - have):
                problems.append(
                    f"{name}:{line}: Bandit finds {test} here; no `# nosec {test}` on this line"
                )
            for test in sorted(have - need):
                problems.append(
                    f"{name}:{line}: `# nosec {test}` but Bandit finds no {test} on this line"
                )
    return problems


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: check-bandit-suppressions.py <bandit-all.json>", file=sys.stderr)
        return 2
    problems = check(json.loads(Path(args[0]).read_text()), Path.cwd())
    for p in problems:
        name, line, message = p.split(":", 2)
        print(f"::error file={name},line={line}::{message.strip()}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
