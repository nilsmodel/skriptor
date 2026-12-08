#!/usr/bin/env python3
"""Fail when a third-party image is not pinned by digest.

Image references checked:
  * compose: the image of every service without ``build:``, unless a service
    with ``build:`` produces that image (built locally, e.g. ``skriptor/api``
    reused by a service that only runs it); services with ``build:`` have their
    Dockerfile checked, with their build args;
  * a Dockerfile: the BuildKit frontend of a leading ``# syntax=`` parser
    directive, every ``FROM`` image, and the source of ``COPY``/``ADD --from=``
    and ``RUN --mount=...,from=...``;
  * a ``BUILDKIT_SYNTAX`` compose build arg (it replaces the ``# syntax=`` line).

A name is a build stage only when an earlier ``FROM ... AS <name>`` declares it
(or, for ``--from``, a stage index); ``scratch`` is no image. Anything else is
an image - a bare ``redis`` too, Docker Hub's library image - and must end in
``@sha256:<64 hex digits>``. Variables are expanded with the ARGs declared
before the first FROM: their defaults, overridden by compose build args.

Usage (CI; ``-`` instead of a file reads the compose JSON from stdin):
  docker compose config --format json > compose.json
  git ls-files -z '*Dockerfile*' \\
    | xargs -0 python3 scripts/check-image-pins.py --compose-json compose.json

Prints one line per unpinned reference and exits 1; exits 0 when all are pinned.
Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
from pathlib import Path

_PINNED = re.compile(r"[^\s@]+@sha256:[0-9a-f]{64}")
# BuildKit's parser-directive syntax; the first line that does not match ends them.
_DIRECTIVE = re.compile(r"#[ \t]*([A-Za-z][A-Za-z0-9]*)[ \t]*=[ \t]*(.+?)[ \t]*")
# $VAR, ${VAR}, ${VAR:-word}, ${VAR:+word}; other forms stay unexpanded.
_VAR = re.compile(r"\$\{(\w+)(?::([-+])([^}]*))?\}|\$(\w+)")


def is_pinned(ref: str) -> bool:
    return _PINNED.fullmatch(ref) is not None


def _expand(value: str, args: dict[str, str]) -> str:
    def sub(m: re.Match[str]) -> str:
        name = m.group(1) or m.group(4)
        current = args.get(name, "")
        if m.group(2) == "-":
            return current or m.group(3)
        if m.group(2) == "+":
            return m.group(3) if current else ""
        return current

    return _VAR.sub(sub, value)


def _instructions(text: str) -> list[str]:
    """Instructions with line continuations joined; comments and blank lines dropped."""
    out: list[str] = []
    buf = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue  # also inside a continuation, as BuildKit does
        if line.endswith("\\"):
            buf += line[:-1] + " "
            continue
        out.append(buf + line)
        buf = ""
    if buf.strip():
        out.append(buf.strip())
    return out


def _flags(rest: str) -> list[str]:
    """The leading --flags of an instruction."""
    flags = []
    for token in rest.split():
        if not token.startswith("--"):
            break
        flags.append(token)
    return flags


def dockerfile_refs(text: str, build_args: dict[str, str] | None = None) -> list[str]:
    """Image references of a Dockerfile, variables expanded, stages and scratch left out."""
    build_args = build_args or {}
    refs: list[str] = []
    for line in text.splitlines():
        directive = _DIRECTIVE.fullmatch(line)
        if directive is None:
            break
        if directive.group(1).lower() == "syntax":
            refs.append(directive.group(2))

    args: dict[str, str] = {}
    stages: set[str] = set()
    seen_from = False

    def source(ref: str, *, index_ok: bool) -> None:
        ref = _expand(ref, args)
        if ref.lower() in stages or ref.lower() == "scratch" or (index_ok and ref.isdigit()):
            return
        refs.append(ref)

    for inst in _instructions(text):
        keyword, _, rest = inst.replace("\t", " ").partition(" ")
        keyword = keyword.upper()
        if keyword == "ARG" and not seen_from:
            # Only ARGs before the first FROM apply to FROM lines.
            try:
                tokens = shlex.split(rest)
            except ValueError:
                tokens = rest.split()
            for token in tokens:
                name, eq, default = token.partition("=")
                if name in build_args:
                    args[name] = build_args[name]
                else:
                    args[name] = _expand(default, args) if eq else ""
        elif keyword == "FROM":
            seen_from = True
            words = rest.split()[len(_flags(rest)) :]
            if not words:
                continue
            source(words[0], index_ok=False)
            if len(words) >= 3 and words[1].lower() == "as":
                stages.add(words[2].lower())
        elif keyword in ("COPY", "ADD"):
            for flag in _flags(rest):
                if flag.startswith("--from="):
                    source(flag.removeprefix("--from="), index_ok=True)
        elif keyword == "RUN":
            for flag in _flags(rest):
                if flag.startswith("--mount="):
                    options = dict(
                        kv.split("=", 1)
                        for kv in flag.removeprefix("--mount=").split(",")
                        if "=" in kv
                    )
                    if "from" in options:
                        source(options["from"], index_ok=True)
    return refs


def _rel(path: Path) -> str:
    try:
        return os.path.relpath(path)
    except ValueError:  # other drive (Windows)
        return str(path)


def dockerfile_findings(
    where: str, text: str, build_args: dict[str, str] | None = None
) -> list[str]:
    return [f"{where}: {ref}" for ref in dockerfile_refs(text, build_args) if not is_pinned(ref)]


def compose_findings(config: dict) -> list[str]:
    """Findings for the output of `docker compose config --format json`."""
    services = config["services"]
    built = {s["image"] for s in services.values() if s.get("build") and s.get("image")}
    findings: list[str] = []
    for name, service in sorted(services.items()):
        build = service.get("build")
        if not build:
            image = service.get("image", "")
            if image not in built and not is_pinned(image):
                findings.append(f"compose service {name}: {image or '(no image)'}")
            continue
        args = {k: str(v) for k, v in (build.get("args") or {}).items() if v is not None}
        if "BUILDKIT_SYNTAX" in args and not is_pinned(args["BUILDKIT_SYNTAX"]):
            findings.append(f"compose service {name} (BUILDKIT_SYNTAX): {args['BUILDKIT_SYNTAX']}")
        if "dockerfile_inline" in build:
            where, text = f"compose service {name} (dockerfile_inline)", build["dockerfile_inline"]
        else:
            path = Path(build["context"]) / build.get("dockerfile", "Dockerfile")
            if not path.is_file():
                findings.append(
                    f"compose service {name}: Dockerfile {path} not found, cannot check"
                )
                continue
            where, text = _rel(path), path.read_text()
        findings += dockerfile_findings(where, text, args)
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fail when a third-party image is not digest-pinned."
    )
    parser.add_argument(
        "--compose-json",
        metavar="FILE",
        help="output of `docker compose config --format json` ('-' reads stdin)",
    )
    parser.add_argument("dockerfiles", nargs="*", type=Path, help="Dockerfiles to check")
    opts = parser.parse_args(argv)
    if not opts.compose_json and not opts.dockerfiles:
        parser.error("nothing to check")

    findings: list[str] = []
    if opts.compose_json:
        raw = sys.stdin.read() if opts.compose_json == "-" else Path(opts.compose_json).read_text()
        findings += compose_findings(json.loads(raw))
    for path in opts.dockerfiles:
        findings += dockerfile_findings(_rel(path), path.read_text())

    for finding in dict.fromkeys(findings):
        print(f"not digest-pinned: {finding}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
