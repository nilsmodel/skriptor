"""scripts/check-semgrep-errors.py: the CI guard that Semgrep checked what it scanned."""

from __future__ import annotations

import importlib.util
import json
import pathlib

import pytest

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "check-semgrep-errors.py"

_spec = importlib.util.spec_from_file_location("check_semgrep_errors", SCRIPT)
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)

PROBE = "backup/restore-probe.sh"
# A stand-in for restore-probe.sh: the known construct on lines 2 and 3, another
# construct Semgrep's Bash parser might skip on line 4.
PROBE_TEXT = """\
days() {
  if [ $((10#$days)) -gt 0 ]; then
    echo $((10#$keep * 10#$interval))
  fi; echo $((16#$hex))
}
"""


def _span(path: str, line: int, col: int, end_col: int, *, key: str = "file") -> dict:
    return {
        key: path,
        "start": {"line": line, "col": col, "offset": 0},
        "end": {"line": line, "col": end_col, "offset": end_col - col},
    }


def _partial(path: str, *spans: tuple[int, int, int]) -> dict:
    # The shape of a PartialParsing error in Semgrep's JSON report (1.187): one error
    # per file, every skipped region a span, the message naming only the first one.
    line = spans[0][0] if spans else 1
    return {
        "code": 3,
        "level": "warn",
        "type": ["PartialParsing", [_span(path, *s, key="path") for s in spans]],
        "message": f"Syntax error at line {path}:{line}:\n `10#` was unexpected",
        "path": path,
        "spans": [_span(path, *s) for s in spans],
    }


# Every 10# of PROBE_TEXT: (line, start column, end column), as Semgrep counts them.
KNOWN = ((2, 11, 14), (3, 13, 16), (3, 24, 27))
PROBE_GAP = _partial(PROBE, *KNOWN)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    (tmp_path / "backup").mkdir()
    (tmp_path / PROBE).write_text(PROBE_TEXT)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _run(repo, *reports: list[dict]) -> int:
    paths = []
    for i, errors in enumerate(reports):
        report = repo / f"semgrep-{i}.json"
        report.write_text(json.dumps({"results": [], "errors": errors}))
        paths.append(str(report))
    return guard.main(paths)


def test_the_spans_cover_the_known_construct():
    lines = PROBE_TEXT.encode().split(b"\n")
    assert [guard._skipped(span, lines) for span in PROBE_GAP["spans"]] == [b"10#"] * 3


def test_a_scan_without_errors_passes(repo, capsys):
    assert _run(repo, []) == 0
    assert capsys.readouterr().out == ""


def test_the_known_gap_passes(repo, capsys):
    assert _run(repo, [PROBE_GAP], []) == 0
    assert capsys.readouterr().out == ""


PLAIN = "::error::Semgrep could not check "


@pytest.mark.parametrize(
    ("error", "annotation"),
    [
        # Another region skipped in the file with the known gap: the same single error,
        # with one more span and the message still naming the first 10#. The annotation
        # points at the new region, not at the message's.
        (
            _partial(PROBE, *KNOWN, (4, 15, 18)),
            f"::error file={PROBE},line=4,col=15::Semgrep could not parse `16#` and skipped it",
        ),
        # A span that covers more than the known construct.
        (
            _partial(PROBE, (2, 9, 14)),
            f"::error file={PROBE},line=2,col=9::Semgrep could not parse `((10#`",
        ),
        # A span over several lines.
        (
            {**PROBE_GAP, "spans": [{**_span(PROBE, 2, 11, 14), "end": {"line": 3, "col": 3}}]},
            f"::error file={PROBE},line=2,col=11::Semgrep skipped a region the guard cannot check",
        ),
        # A span in another file than the error's.
        (
            {**PROBE_GAP, "spans": [_span("backup/other.sh", 2, 11, 14)]},
            f"::error file={PROBE},line=2,col=11::Semgrep skipped a region the guard cannot check",
        ),
        # A partial parse of the known file without spans.
        ({**PROBE_GAP, "spans": []}, f"{PLAIN}{PROBE}: "),
        # The known construct in another file.
        (
            _partial("backup/skriptor-backup.sh", (40, 11, 14)),
            f"{PLAIN}backup/skriptor-backup.sh: ",
        ),
        # A rule that ran out of time on the known file.
        ({"level": "warn", "type": "Timeout", "path": PROBE, "message": "x"}, f"{PLAIN}{PROBE}: x"),
        # A rule that ran out of time on another file.
        (
            {"level": "warn", "type": "Timeout", "path": "frontend/src/App.tsx", "message": "x"},
            f"{PLAIN}frontend/src/App.tsx: x",
        ),
        # An error without a file.
        (
            {"level": "error", "type": "Rule parse error", "message": "invalid rule"},
            f"{PLAIN}(no file): invalid rule",
        ),
    ],
)
def test_any_other_error_fails(repo, capsys, error, annotation):
    assert _run(repo, [PROBE_GAP, error]) == 1
    # One annotation, for the unexpected error or region only.
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 1
    assert out[0].startswith(annotation)


def test_columns_count_bytes(repo, capsys):
    # Semgrep counts columns in bytes: after "äöü" (6 bytes) the 10# starts in column 18,
    # where it would be 15 in characters.
    (repo / PROBE).write_text('echo "äöü" $((10#$days))\n')
    assert _run(repo, [_partial(PROBE, (1, 18, 21))]) == 0
    assert capsys.readouterr().out == ""


def test_an_error_in_any_report_fails(repo, capsys):
    other = _partial("backend/Dockerfile.gpu", (30, 1, 3))
    assert _run(repo, [PROBE_GAP], [other]) == 1
    assert "backend/Dockerfile.gpu" in capsys.readouterr().out


def test_no_report_is_a_usage_error(capsys):
    assert guard.main([]) == 2
    assert "usage" in capsys.readouterr().err


def test_every_known_gap_is_real_and_documented():
    security = (REPO / "docs" / "SECURITY.md").read_text()
    for path, text in guard.KNOWN_GAPS.items():
        assert text in (REPO / path).read_bytes(), path
        assert f"`{path}`" in security, path
