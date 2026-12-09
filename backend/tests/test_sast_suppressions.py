"""The rules for suppressing a SAST finding (docs/SECURITY.md, "Static analysis (SAST)";
CONTRIBUTING.md, "Static analysis (SAST)"): scripts/check-bandit-suppressions.py, which
the sast job runs on a Bandit report without suppressions, and the checks that need no
scanner."""

from __future__ import annotations

import ast
import importlib.util
import json
import pathlib
import re
import subprocess  # nosec B404  # git ls-files only, see _tracked

import pytest

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "check-bandit-suppressions.py"

_spec = importlib.util.spec_from_file_location("check_bandit_suppressions", SCRIPT)
checker = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(checker)

# The marker is spelled in two parts, so that this file does not contain it.
NOSEC = "# no" + "sec"


def _tracked() -> list[str]:
    try:
        out = subprocess.run(  # nosec B603 B607  # git ls-files: fixed argv, no shell
            ["git", "ls-files", "-z"], cwd=REPO, capture_output=True, check=True
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    return [name for name in out.decode().split("\0") if name]


def _report(tmp_path, files: dict[str, str], findings: list[tuple]) -> dict:
    """A Bandit JSON report; a finding is (file, line, test ID[, Bandit's line range])."""
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    return {
        "errors": [],
        "metrics": {"_totals": {}, **{name: {} for name in files}},
        "results": [
            {
                "filename": f[0],
                "line_number": f[1],
                "line_range": list(f[3]) if len(f) > 3 else [f[1]],
                "test_id": f[2],
                "issue_text": "x",
            }
            for f in findings
        ],
    }


def _check(tmp_path, files, findings) -> list[str]:
    return checker.check(_report(tmp_path, files, findings), tmp_path)


def test_a_suppression_on_the_line_of_its_finding_passes(tmp_path):
    files = {
        "a.py": f'token = "x"  {NOSEC} B105  # fake\n'
        f"import subprocess  {NOSEC} B404  # fixed argv\n"
        f'subprocess.run(["ls"])  {NOSEC} B603 B607  # fixed argv\n'
    }
    findings = [("a.py", 1, "B105"), ("a.py", 2, "B404"), ("a.py", 3, "B603"), ("a.py", 3, "B607")]
    assert _check(tmp_path, files, findings) == []


def test_a_string_over_several_lines_is_suppressed_where_it_ends(tmp_path):
    # Bandit reports the finding on the first line, where no comment can go, and its
    # range reaches the end of the string.
    for opening in ('"""', 'f"""'):
        files = {"m.py": f'sql = {opening}\n  SELECT {{1}}\n"""  {NOSEC} B608  # constant\n'}
        assert _check(tmp_path, files, [("m.py", 1, "B608", (1, 2, 3))]) == []


def test_a_finding_in_a_replacement_field_is_suppressed_on_its_own_line(tmp_path):
    # Since Python 3.12 a comment may end a line inside an f-string's replacement field.
    # Bandit's range for the call there is its own line: the suppression goes there.
    files = {
        "f.py": f'x = f"""{{run(cmd, shell=True)  {NOSEC} B604  # fixed command\n}}\ndone\n"""\n'
    }
    assert _check(tmp_path, files, [("f.py", 1, "B604", (1,))]) == []


def test_a_file_bandit_could_not_scan_fails(tmp_path):
    # Bandit lists such a file under "metrics" too; it may not even tokenize.
    report = _report(tmp_path, {"new.py": 'x = """unterminated\n'}, [])
    report["errors"] = [
        {"filename": "new.py", "reason": "syntax error while parsing AST from file"}
    ]
    assert checker.check(report, tmp_path) == [
        "new.py:1: Bandit could not scan this file (syntax error while parsing AST from file);"
        " it must parse on the CI's Python"
    ]


def test_a_file_the_checker_cannot_read_fails(tmp_path):
    report = _report(tmp_path, {"latin.py": ""}, [])
    (tmp_path / "latin.py").write_bytes(b"# -*- coding: latin-1 -*-\nx = '\xe4'\n")
    (problem,) = checker.check(report, tmp_path)
    assert problem.startswith("latin.py:1: cannot read this file to check its suppressions")


def test_a_suppression_behind_an_earlier_one_in_the_range_fails(tmp_path):
    # Bandit reads only the first nosec within a finding's range: the one at the end of
    # the string comes too late for the B608 that starts on line 3.
    text = (
        "q = (\n"
        f'    load(b"")  {NOSEC} B301  # probe\n'
        '    + """first line of a long string\n'
        f'""" + x  {NOSEC} B608  # probe\n'
        ")\n"
    )
    findings = [("q.py", 2, "B301"), ("q.py", 3, "B608", (2, 3, 4))]
    assert _check(tmp_path, {"q.py": text}, findings) == [
        "q.py:4: Bandit reads only the first `# nosec` within lines 2-4 (line 2), so none here"
        " reaches the B608 of line 3; restructure the code"
    ]


@pytest.mark.parametrize(
    ("text", "findings", "problem"),
    [
        # The suppression of the dict's first value hides the second one: Bandit would
        # report nothing, the report without suppressions has both.
        (
            f'd = {{\n    "token": "a",  {NOSEC} B105  # fake\n    "password": "b",\n}}\n',
            [("d.py", 2, "B105"), ("d.py", 3, "B105")],
            "d.py:3: Bandit finds B105 here; no `# nosec B105` on this line",
        ),
        # On the opening line of a call: the finding is on another line.
        (
            f'f(  {NOSEC} B106  # fake\n    password="a",\n)\n',
            [("d.py", 2, "B106")],
            "d.py:1: `# nosec B106` but Bandit finds no B106 on this line",
        ),
        # Another ID first: still checked.
        (
            f'x = "a"  {NOSEC} B101 B105  # fake\n',
            [("d.py", 1, "B105")],
            "d.py:1: `# nosec B101` but Bandit finds no B101 on this line",
        ),
        # An unknown ID: Bandit drops it and the empty list switches off every test.
        (
            f'subprocess.run("ls", shell=True)  {NOSEC} B999  # wrong\n',
            [("d.py", 1, "B602")],
            "d.py:1: Bandit finds B602 here; no `# nosec B602` on this line",
        ),
        # A test name instead of an ID, or a reason without a second "#".
        (
            f'x = "a"  {NOSEC} hardcoded_password_string\n',
            [("d.py", 1, "B105")],
            "d.py:1: `# nosec` names hardcoded_password_string, not test IDs"
            " (a reason goes after a second `#`)",
        ),
        # A bare marker.
        (
            f'x = "a"  {NOSEC}\n',
            [("d.py", 1, "B105")],
            "d.py:1: write it as `# nosec <test IDs>  # <reason>`",
        ),
        # An upper-case marker, which Bandit ignores.
        (
            f'x = "a"  {NOSEC.upper()} B105  # fake\n',
            [("d.py", 1, "B105")],
            "d.py:1: write it as `# nosec <test IDs>  # <reason>`",
        ),
        # A stale suppression: nothing to suppress on its line (any longer).
        (
            f"x = 1  {NOSEC} B105  # was a password once\n",
            [],
            "d.py:1: `# nosec B105` but Bandit finds no B105 on this line",
        ),
        # A finding without any suppression.
        ('x = "a"\n', [("d.py", 1, "B105")], "d.py:1: Bandit finds B105 here; no `# nosec B105`"),
        # A string over several lines suppressed after another statement.
        (
            f'q = "a" + """\nb\n"""\nx = 1  {NOSEC} B608  # misplaced\n',
            [("d.py", 1, "B608", (1, 2, 3))],
            "d.py:3: Bandit finds B608 here; no `# nosec B608` on this line",
        ),
        # A finding on a one-line string next to a string over several lines: Bandit's
        # range ends on the first line, so a suppression where the long string ends
        # would not reach it.
        (
            f'q = "a" + """\nb\n"""  {NOSEC} B608  # misplaced\n',
            [("d.py", 1, "B608", (1,))],
            "d.py:1: Bandit finds B608 here; no `# nosec B608` on this line",
        ),
        # IDs separated by a comma only: Bandit keeps the last one.
        (
            f'subprocess.run(["ls"])  {NOSEC} B603,B607  # fixed argv\n',
            [("d.py", 1, "B603"), ("d.py", 1, "B607")],
            "d.py:1: separate the test IDs with spaces",
        ),
    ],
)
def test_a_suppression_that_does_not_match_its_line_fails(tmp_path, text, findings, problem):
    problems = _check(tmp_path, {"d.py": text}, findings)
    assert any(p.startswith(problem) for p in problems), problems


def test_the_script_annotates_each_problem_and_fails(tmp_path, capsys, monkeypatch):
    report = _report(tmp_path, {"d.py": 'x = "a"\n'}, [("d.py", 1, "B105")])
    (tmp_path / "bandit-all.json").write_text(json.dumps(report))
    monkeypatch.chdir(tmp_path)
    assert checker.main(["bandit-all.json"]) == 1
    assert capsys.readouterr().out.startswith("::error file=d.py,line=1::Bandit finds B105 here")
    assert checker.main([]) == 2


def test_a_clean_report_passes(tmp_path, capsys, monkeypatch):
    report = _report(tmp_path, {"d.py": "x = 1\n"}, [])
    (tmp_path / "bandit-all.json").write_text(json.dumps(report))
    monkeypatch.chdir(tmp_path)
    assert checker.main(["bandit-all.json"]) == 0
    assert capsys.readouterr().out == ""


# Semgrep's marker, spelled in two parts so that this file does not contain it. Semgrep
# reads it without regard to case, also inside longer words ("...sem" + "antic"), in
# prose and in strings, and takes rule IDs only right after it: a colon or "=", at most
# one blank, the IDs. Anything else covers every rule on the line (the next line, when
# the comment stands alone).
_MARKER = re.compile("no" + "sem", re.IGNORECASE)
_HOUSE_FORM = re.compile("no" + r"semgrep: [\w.-]+")


def _bare_markers(name: str, text: str) -> list[int]:
    """Lines of a marker not in the house form `<marker>grep: <rule-id>`."""
    lines = []
    for n, line in enumerate(text.split("\n"), 1):
        for m in _MARKER.finditer(line):
            rest = line[m.start() :]
            # The documentation shows the form with a placeholder.
            placeholder = name.endswith(".md") and re.match("no" + r"semgrep: <[\w-]+>", rest)
            if not (_HOUSE_FORM.match(rest) or placeholder):
                lines.append(n)
    return lines


@pytest.mark.parametrize(
    "line",
    [
        "x = eval(y)  # {m}grep",
        "x = eval(y)  # {m}",
        "x = eval(y)  # {m}grep : python.lang.eval",
        "x = eval(y)  # {m}grep:  python.lang.eval",
        "x = eval(y)  # {m}grep=python.lang.eval",
        "x = eval(y)  # {m}grep:python.lang.eval",
        "x = eval(y)  # {upper}: python.lang.eval",
        "x = eval(y)  # see {m}antic notes",
        "x = eval(y)  # {m}grep: <rule-id>",
    ],
)
def test_a_semgrep_marker_outside_the_house_form_fails(line):
    marker = "no" + "sem"
    assert _bare_markers("a.py", line.format(m=marker, upper=f"{marker}grep".upper())) == [1]


def test_the_house_form_passes():
    rule = "python.lang.security.audit.eval-detected.eval-detected"
    assert _bare_markers("a.py", f"x = eval(y)  # {'no' + 'semgrep'}: {rule}") == []
    assert _bare_markers("a.md", f"`# {'no' + 'semgrep'}: <rule-id>`") == []


def test_every_semgrep_suppression_names_its_rule():
    # Every tracked file Semgrep may scan, read as bytes as Semgrep does; files with a NUL
    # byte are binaries Semgrep skips.
    bare = []
    for name in _tracked():
        data = (REPO / name).read_bytes() if (REPO / name).is_file() else b""
        if b"\0" in data:
            continue
        bare += [f"{name}:{n}" for n in _bare_markers(name, data.decode(errors="replace"))]
    assert bare == []


# Bandit's names of passwords (bandit/plugins/general_hardcoded_password.py).
_WORDS = "(pas+wo?r?d|pass(phrase)?|pwd|token|secrete?)"
_PASSWORD_NAME = re.compile(f"(^{_WORDS}$|_{_WORDS}_|^{_WORDS}_|_{_WORDS}$)", re.IGNORECASE)


def _literal_password(name: str | None, value: ast.AST | None) -> bool:
    return (
        bool(name)
        and bool(_PASSWORD_NAME.search(name))
        and isinstance(value, ast.Constant)
        and isinstance(value.value, str)
    )


def _crowded(source: str) -> list[tuple[int, list[str]]]:
    """Calls and functions with more than one literal password Bandit would look at."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            pairs = [(k.arg, k.value) for k in node.keywords]
        elif isinstance(node, ast.FunctionDef):
            # As B107 pairs them: the defaults right-aligned to node.args.args, cut off
            # where they also cover positional-only parameters.
            args, defaults = node.args.args, node.args.defaults
            padded = [None] * (len(args) - len(defaults)) + defaults
            pairs = [(a.arg, d) for a, d in zip(args, padded, strict=False)]
        else:
            continue
        literal = [name for name, value in pairs if _literal_password(name, value)]
        if len(literal) > 1:
            found.append((node.lineno, literal))
    return found


@pytest.mark.parametrize(
    ("source", "crowded"),
    [
        ('f(password="a", token="b")\n', [(1, ["password", "token"])]),
        ('f(password="a", token=t)\n', []),
        ('def f(password="a", token="b"):\n    pass\n', [(1, ["password", "token"])]),
        ('def f(password="a", *, token="b"):\n    pass\n', []),
        # Positional-only parameters with defaults: no crash.
        ('def f(value, lo=0, /, hi=10, password="a"):\n    pass\n', []),
    ],
)
def test_crowded_literal_passwords_are_found(source, crowded):
    assert _crowded(source) == crowded


def test_one_literal_password_per_call_and_function_at_most():
    # B106 reports only the first password-like keyword of a call, B107 only the first
    # password-like default of a function's positional parameters; a second literal one
    # would never be checked, suppressed or not.
    files = [
        p
        for d in ("backend/app", "backend/alembic", "backend/tests", "scripts")
        for p in sorted((REPO / d).rglob("*.py"))
    ]
    assert len(files) > 100
    crowded = [
        f"{path.relative_to(REPO)}:{line} {names}"
        for path in files
        for line, names in _crowded(path.read_text())
    ]
    assert crowded == []


# CodeQL's py/incomplete-url-substring-sanitization (IncompleteUrlSubstringSanitization.ql)
# reports any string literal that looks like a host name or URL and is tested with `in`,
# startswith or endswith, whatever the test is for: no data flow, also in tests.
_TLDS = "com|org|edu|gov|uk|net|io"
_HOST_LIKE = (
    re.compile(rf"([a-z]*:?//)?\.?([a-z0-9-]+\.)+({_TLDS})(:[0-9]+)?/?", re.IGNORECASE),
    re.compile(r"https?://([a-z0-9-]+\.)+([a-z]+)(:[0-9]+)?/?", re.IGNORECASE),
)
_SAFE_PREFIX = re.compile(r"https?://[.a-z0-9-]+/.*", re.IGNORECASE)  # up to the path
_SAFE_SUFFIX = re.compile(r"\.([a-z0-9-]+)(\.[a-z0-9-]+)+", re.IGNORECASE)  # from a dot


def _host_like(node: ast.AST) -> str | None:
    # CodeQL's StringLiteral is a str or a bytes literal.
    if isinstance(node, ast.Constant) and isinstance(node.value, str | bytes):
        text = node.value.decode("latin-1") if isinstance(node.value, bytes) else node.value
        if any(p.fullmatch(text) for p in _HOST_LIKE):
            return text
    return None


def _host_substring_tests(source: str) -> list[tuple[int, str]]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Compare):
            lefts = [node.left, *node.comparators[:-1]]
            for left, op in zip(lefts, node.ops, strict=True):
                if isinstance(op, ast.In) and (host := _host_like(left)):
                    found.append((node.lineno, host))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args:
            host, method = _host_like(node.args[0]), node.func.attr
            if host and (
                (method == "startswith" and not _SAFE_PREFIX.fullmatch(host))
                or (method == "endswith" and not _SAFE_SUFFIX.fullmatch(host))
            ):
                found.append((node.lineno, host))
    return found


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ('"example.com" in text\n', [(1, "example.com")]),
        ('b"example.com" in body\n', [(1, "example.com")]),
        ('"https://example.dev" in url\n', [(1, "https://example.dev")]),
        ('url.startswith("https://example.org")\n', [(1, "https://example.org")]),
        ('host.endswith("example.org")\n', [(1, "example.org")]),
        # Not reported: an address, a negated test, a prefix up to the path, a suffix from
        # a dot, and a literal that is the tested text instead of the pattern.
        ('"@example.com" in text\n', []),
        ('"example.com" not in text\n', []),
        ('url.startswith("https://example.org/")\n', []),
        ('host.endswith(".example.org")\n', []),
        ('"example.com".endswith(suffix)\n', []),
    ],
)
def test_host_names_tested_as_substrings_are_found(source, found):
    assert _host_substring_tests(source) == found


def test_no_python_file_tests_for_a_host_name_as_a_substring():
    # GitHub's CodeQL scan would report each one; a test that looks for fixture addresses
    # in output matches "@example.com", not the host name.
    files = [name for name in _tracked() if name.endswith(".py") and (REPO / name).is_file()]
    assert len(files) > 100
    found = [
        f"{name}:{line} {host!r}"
        for name in files
        for line, host in _host_substring_tests((REPO / name).read_text(encoding="utf-8"))
    ]
    assert found == []
