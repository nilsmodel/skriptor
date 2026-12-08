#!/usr/bin/env python3
"""Fail when Semgrep left code unchecked (CI job "sast").

``semgrep scan --error`` fails on findings only. A file Semgrep can parse only in part
is reported as a warning, and the regions it skipped go unchecked; so does a rule that
times out. This reads the JSON reports of the scans (``--json-output``) and fails on
every error in them except the known gaps below, each with its reason
(docs/SECURITY.md, "Statische Analyse (SAST)").

Semgrep reports one PartialParsing error per file. Its message names only the first
region it skipped; the error's spans list all of them. A known gap is therefore checked
span by span: every skipped region must be exactly the known construct, so any other
region Semgrep skips in the same file fails, and the annotation names that region.

Usage (CI, after the scans, from the repository root):
  python3 scripts/check-semgrep-errors.py semgrep.json [more reports ...]

Prints one annotation per unexpected error or skipped region and exits 1; exits 0 when
there is none.
Standard library only.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# File -> the only source text Semgrep may skip in it, as a review accepted (bytes:
# Semgrep counts columns in bytes).
KNOWN_GAPS = {
    # Bash's base prefix in journal_days ($((10#$days)): 08 would be an invalid octal
    # number). Semgrep's Bash parser does not support it and skips those expressions;
    # the rest of the file is checked.
    "backup/restore-probe.sh": b"10#",
}


def _kind(error: dict) -> object:
    kind = error.get("type")
    return kind[0] if isinstance(kind, list) and kind else kind


def _skipped(span: dict, lines: list[bytes]) -> bytes | None:
    """The source bytes a span covers, or None if it is not a single-line span."""
    start, end = span.get("start") or {}, span.get("end") or {}
    line = start.get("line")
    if not isinstance(line, int) or line != end.get("line") or not 0 < line <= len(lines):
        return None
    # Semgrep's columns start at 1, count bytes, and the end column is exclusive.
    return lines[line - 1][start.get("col", 0) - 1 : end.get("col", 0) - 1]


def problems(error: dict, root: Path) -> list[str]:
    """Annotations for an error; none if it is a known gap."""
    path = error.get("path")
    message = " ".join(str(error.get("message", "")).split())
    plain = [f"::error::Semgrep could not check {path or '(no file)'}: {message}"]
    known = KNOWN_GAPS.get(path) if isinstance(path, str) else None
    spans = error.get("spans")
    if known is None or _kind(error) != "PartialParsing" or not spans:
        return plain
    # Lines split at \n only, as Semgrep counts them.
    lines = (root / path).read_bytes().split(b"\n")
    found = []
    for span in spans:
        text = _skipped(span, lines) if span.get("file") == path else None
        if text == known:
            continue
        start = span.get("start") or {}
        where = f"file={path},line={start.get('line')},col={start.get('col')}"
        if text is None:
            found.append(f"::error {where}::Semgrep skipped a region the guard cannot check")
        else:
            shown = text.decode(errors="replace")
            found.append(f"::error {where}::Semgrep could not parse `{shown}` and skipped it")
    return found


def unexpected(errors: list[dict], root: Path) -> list[str]:
    """Annotations for the errors that are not a known gap."""
    return [line for e in errors for line in problems(e, root)]


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print("usage: check-semgrep-errors.py <semgrep JSON report> ...", file=sys.stderr)
        return 2
    found: list[str] = []
    for report in args:
        found += unexpected(json.loads(Path(report).read_text())["errors"], Path.cwd())
    for line in found:
        print(line)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
