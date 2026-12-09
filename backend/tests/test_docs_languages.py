"""The documentation in three languages stays in step: docs/X.md (English, the main
version), docs/de/X.md and docs/fr/X.md exist for every guide and the README, start with the
language switcher, have the same headings per level and the same code blocks (only comments
are translated), every relative link and anchor resolves, and every reference to a section by
name from outside docs/ ("docs/OPERATIONS.md, \"Backups\"") names a heading or a bold label
that exists in that language's guide."""

from __future__ import annotations

import html
import os
import pathlib
import re
import subprocess  # nosec B404  # test harness: fixed argv list, no shell

import pytest

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parents[2]
DOCS = REPO / "docs"
GUIDES = ("ARCHITECTURE", "GPU", "OPERATIONS", "PRIVACY", "RUNBOOKS", "SECURITY")
LANGS = ("en", "de", "fr")
NAMES = {"en": "English", "de": "Deutsch", "fr": "Français"}


def _path(name: str, lang: str) -> pathlib.Path:
    if name == "README":
        return REPO / "README.md" if lang == "en" else DOCS / lang / "README.md"
    return DOCS / f"{name}.md" if lang == "en" else DOCS / lang / f"{name}.md"


PAGES = [(name, lang) for name in (*GUIDES, "README") for lang in LANGS]

_FENCE = re.compile(r"^( *)```([^\n`]*)\n(.*?)^\1```[ \t]*$", re.M | re.S)


def _read(path: pathlib.Path) -> str:
    return path.read_text(encoding="utf-8")


def _prose(text: str) -> str:
    """The text without fenced code blocks (their # lines are no headings)."""
    return _FENCE.sub("", text)


def _headings(text: str) -> list[tuple[int, str]]:
    return [
        (len(m.group(1)), m.group(2).strip())
        for m in re.finditer(r"^(#{1,6}) +(.+)$", _prose(text), re.M)
    ]


def _slug(heading: str) -> str:
    """The anchor GitHub generates: lower case, punctuation dropped, spaces to hyphens."""
    text = re.sub(r"`([^`]*)`", r"\1", heading).strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def _anchors(text: str) -> set[str]:
    seen: dict[str, int] = {}
    out = set()
    for _, heading in _headings(text):
        slug = _slug(heading)
        n = seen.get(slug, 0)
        seen[slug] = n + 1
        out.add(slug if n == 0 else f"{slug}-{n}")
    return out


def _strip_comment(line: str, marker: str) -> str:
    """The code part of a line: everything before a comment marker outside quotes."""
    quote = ""
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif line.startswith(marker, i) and (i == 0 or line[i - 1] in " \t"):
            return line[:i].rstrip()
    return line.rstrip()


def _code(info: str, body: str) -> list[str]:
    lang = info.strip().split(" ")[0].lower()
    marker = "--" if lang == "sql" else None if lang in ("json", "mermaid") else "#"
    lines = body.split("\n")
    if marker:
        lines = [_strip_comment(line, marker) for line in lines]
    return [line for line in lines if line.strip()]


def _blocks(text: str) -> list[tuple[str, list[str]]]:
    return [(m.group(2).strip(), _code(m.group(2), m.group(3))) for m in _FENCE.finditer(text)]


@pytest.mark.parametrize(("name", "lang"), PAGES)
def test_every_page_exists_and_starts_with_the_switcher(name, lang):
    page = _path(name, lang)
    assert page.is_file(), page
    links = []
    for other in LANGS:
        if other == lang:
            links.append(f"**{NAMES[other]}**")
        else:
            rel = pathlib.PurePath(os.path.relpath(_path(name, other), page.parent)).as_posix()
            links.append(f"[{NAMES[other]}]({rel})")
    assert _read(page).split("\n", 1)[0] == " · ".join(links), page


@pytest.mark.parametrize("name", (*GUIDES, "README"))
@pytest.mark.parametrize("lang", ("de", "fr"))
def test_translations_have_the_same_headings_per_level(name, lang):
    english = [level for level, _ in _headings(_read(_path(name, "en")))]
    other = [level for level, _ in _headings(_read(_path(name, lang)))]
    assert other == english


@pytest.mark.parametrize("name", (*GUIDES, "README"))
@pytest.mark.parametrize("lang", ("de", "fr"))
def test_translations_have_the_same_code_blocks(name, lang):
    english = _blocks(_read(_path(name, "en")))
    other = _blocks(_read(_path(name, lang)))
    assert len(other) == len(english), (name, lang)
    for i, ((info_en, code_en), (info_xx, code_xx)) in enumerate(zip(english, other, strict=True)):
        assert info_xx == info_en, (name, lang, i)
        if info_en.split(" ")[0].lower() == "mermaid":
            continue  # its labels are prose
        assert code_xx == code_en, (name, lang, i)


_LINK = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)\)")


@pytest.mark.parametrize(("name", "lang"), PAGES)
def test_relative_links_and_anchors_resolve(name, lang):
    page = _path(name, lang)
    text = _read(page)
    broken = []
    for target in _LINK.findall(_prose(text)):
        if re.match(r"[a-z]+:", target):
            continue  # http(s), mailto
        file, _, anchor = target.partition("#")
        dest = (page.parent / file).resolve() if file else page
        if not dest.exists():
            broken.append(target)
            continue
        if anchor and dest.suffix == ".md" and anchor not in _anchors(_read(dest)):
            broken.append(target)
    assert not broken, (page, broken)


# ---- references to sections by name from outside docs/ ------------------------------------
_REF = re.compile(
    r"docs/(?:(de|fr)/)?(ARCHITECTURE|DATENSCHUTZ|GPU|OPERATIONS|PRIVACY|README|RUNBOOKS|SECURITY)\.md"
    r"(?:#([\w-]+))?"
    r"(?:,|\s)*(?:\(\s*)?(?:section\s+)?"
    r"(?:\"([^\"\n]{2,80})\"|„([^“\n]{2,80})“|«\s*([^»\n]{2,80}?)\s*»)?"
)


def _tracked() -> list[pathlib.Path]:
    out = subprocess.run(  # nosec B603 B607  # fixed git command
        ["git", "-C", str(REPO), "ls-files"], capture_output=True, text=True, check=True
    ).stdout.split()
    skip = (".png", ".svg", ".ico", ".woff2", ".lock", ".age")
    return [
        REPO / f
        for f in out
        if not f.startswith("docs/") and not f.endswith(skip) and (REPO / f).is_file()
    ]


def _flatten(text: str) -> str:
    """Join comment continuation lines, so a name on the next comment line follows its path."""
    return re.sub(r"\n[ \t]*(?:#|//|\*|--)?[ \t]*", " ", text)


def _labels(text: str) -> set[str]:
    prose = _prose(text)
    names = {heading for _, heading in _headings(text)}
    names |= {m.strip(" .:") for m in re.findall(r"\*\*([^*\n]+?)\*\*", prose)}
    # Headings are also referenced without a trailing part in parentheses or after a colon,
    # or by that part in parentheses alone ("Drain").
    names |= {re.sub(r"\s*\(.*\)$", "", n) for n in names} | {n.split(":")[0] for n in names}
    names |= {m for n in list(names) for m in re.findall(r"\(([^()]+)\)$", n)}
    return {n.strip() for n in names}


def _changelog_unreleased(text: str) -> str:
    return text.split("\n## [", 2)[1] if "\n## [" in text else text


def test_section_references_from_outside_docs_resolve():
    labels = {(lang, name): _labels(_read(_path(name, lang))) for name in GUIDES for lang in LANGS}
    anchors = {
        (lang, name): _anchors(_read(_path(name, lang))) for name in GUIDES for lang in LANGS
    }
    broken = []
    for path in _tracked():
        try:
            text = _read(path)
        except UnicodeDecodeError:
            continue
        if path.name == "CHANGELOG.md":
            text = _changelog_unreleased(text)  # released entries keep the names of their time
        if path.suffix == ".html":
            # Only the text of a page is prose: in a tag, the quote after ".md" ends an
            # attribute. The site's links to the guides are checked in test_site.py.
            text = html.unescape(re.sub(r"<(?!!--)[^>]*>", " ", text))
        for m in _REF.finditer(_flatten(text)):
            lang, name, anchor = m.group(1) or "en", m.group(2), m.group(3)
            if name == "README" and not anchor and _path(name, lang).is_file():
                continue  # the translated README, linked from the English one
            if name not in GUIDES:  # DATENSCHUTZ.md, renamed to PRIVACY.md
                broken.append(f"{path.relative_to(REPO)}: {m.group(0)[:40]} (no such guide)")
                continue
            quoted = next((g for g in m.group(4, 5, 6) if g), None)
            if anchor and anchor not in anchors[(lang, name)]:
                broken.append(f"{path.relative_to(REPO)}: #{anchor}")
            if quoted and quoted.strip() not in labels[(lang, name)]:
                broken.append(f"{path.relative_to(REPO)}: {name} {quoted!r}")
    assert not broken, broken
