"""The project website (site/, published to GitHub Pages by .github/workflows/pages.yml).

Three pages, English (the default) at site/index.html and the German and French ones in
site/de/ and site/fr/, share one stylesheet, one small script (assets/site.js: the alignment
pass of the headline, reveals and a copy button; each page is complete without it) and the two
Instrument Serif files in assets/fonts/. scripts/build-site.sh assembles them with the
screenshots (docs/img/*.png) and the logos (frontend/public/logo*.svg), so these tests check the
assembled site: the pages have the same sections in the same order, language attributes and the
language switcher are right, every image has an alt text and its size and every screenshot's
title bar states both, every relative link resolves, the quick start shows the README's
commands, and every link to the documentation names a file in the page's language.

Nothing is loaded from outside the site: each page has the same Content-Security-Policy
(default-src 'none', and 'self' only for scripts, styles, fonts and images), its one script is
the site's own, the stylesheet loads only the two font files, and the script reads no URL and
opens no connection.
"""

from __future__ import annotations

import html.parser
import pathlib
import posixpath
import re
import shutil
import struct
import subprocess  # nosec B404  # runs scripts/build-site.sh only, see built
from urllib.parse import unquote, urlsplit

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parents[2]
SITE = REPO / "site"
LANGS = ("en", "de", "fr")
PAGES = {"en": "index.html", "de": "de/index.html", "fr": "fr/index.html"}
SECTIONS = ["hero", "what", "features", "screenshots", "privacy", "quickstart", "docs"]
SCREENSHOTS = ["dashboard.png", "job-detail.png", "dashboard-dark.png", "admin.png"]
FONTS = ("instrument-serif-latin-400-normal.woff2", "instrument-serif-latin-400-italic.woff2")
SCRIPT = "assets/site.js"
SCRIPT_MAX_BYTES = 4608
# The same policy on every page: nothing from elsewhere, no inline script or style.
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
    "img-src 'self'; base-uri 'none'; form-action 'none'"
)
GUIDES = ("ARCHITECTURE", "GPU", "OPERATIONS", "PRIVACY", "RUNBOOKS", "SECURITY")
# Links to files of the repository, rendered by GitHub.
BLOB = "/nilsmodel/skriptor/blob/main/"
# Files that exist in English only; every page may link them.
ENGLISH_ONLY = {"LICENSE", "CHANGELOG.md", "CREDITS.md", "SECURITY.md", "CONTRIBUTING.md"}
URL_ATTRS = {"href", "src", "srcset", "poster", "data", "action", "formaction", "cite"}
# ping= sends a request to each URL when the link is followed; the others load a resource.
URL_ATTRS |= {"ping", "imagesrcset", "manifest", "background"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source"}
VOID |= {"track", "wbr"}


# ---- A small DOM built with the standard library's HTML parser ------------------------------


class Node:
    def __init__(self, tag: str, attrs: list[tuple[str, str | None]], parent: Node | None):
        self.tag = tag
        self.attrs = {name: value or "" for name, value in attrs}
        self.parent = parent
        self.children: list[Node | str] = []

    def iter(self, *tags: str):
        if not tags or self.tag in tags:
            yield self
        for child in self.children:
            if isinstance(child, Node):
                yield from child.iter(*tags)

    def text(self) -> str:
        return "".join(c if isinstance(c, str) else c.text() for c in self.children)

    def ancestors(self):
        node = self.parent
        while node is not None:
            yield node
            node = node.parent


class _Builder(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#document", [], None)
        self.current = self.root
        self.errors: list[str] = []

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, self.current)
        self.current.children.append(node)
        if tag not in VOID:
            self.current = node

    def handle_startendtag(self, tag, attrs):
        self.current.children.append(Node(tag, attrs, self.current))

    def handle_endtag(self, tag):
        # Every element is closed explicitly and in order: no end tag left to the browser.
        if tag in VOID:
            return
        if self.current.tag != tag:
            self.errors.append(f"line {self.getpos()[0]}: </{tag}> closes <{self.current.tag}>")
            return
        self.current = self.current.parent or self.root

    def handle_data(self, data):
        self.current.children.append(data)


def _parse(text: str) -> _Builder:
    builder = _Builder()
    builder.feed(text)
    builder.close()
    if builder.current is not builder.root:
        builder.errors.append(f"<{builder.current.tag}> is never closed")
    return builder


# ---- The assembled site -------------------------------------------------------------------


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> pathlib.Path:
    """The site as scripts/build-site.sh assembles it for GitHub Pages."""
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is not available")
    out = tmp_path_factory.mktemp("pages") / "_site"
    script = str(REPO / "scripts" / "build-site.sh")
    subprocess.run([bash, script, str(out)], check=True, capture_output=True)  # nosec B603  # fixed argv, no shell
    return out


@pytest.fixture(scope="module")
def pages(built) -> dict[str, Node]:
    return {lang: _parse((built / PAGES[lang]).read_text(encoding="utf-8")).root for lang in LANGS}


def _one(root: Node, tag: str) -> Node:
    (node,) = list(root.iter(tag))
    return node


def _section(root: Node, section_id: str) -> Node:
    (node,) = [s for s in root.iter("section") if s.attrs.get("id") == section_id]
    return node


def _ids(root: Node) -> set[str]:
    return {node.attrs["id"] for node in root.iter() if "id" in node.attrs}


def _urls(node: Node, attr: str) -> list[str]:
    value = node.attrs[attr].strip()
    if attr in ("srcset", "imagesrcset"):
        return [candidate.split()[0] for candidate in value.split(",") if candidate.strip()]
    if attr == "ping":
        return value.split()
    return [value]


def _is_absolute(url: str) -> bool:
    parts = urlsplit(url)
    return bool(parts.scheme or parts.netloc)


def _resolve(built: pathlib.Path, page: str, url: str) -> tuple[pathlib.Path | None, str]:
    """The file a relative URL on `page` names in the built site (None outside it)."""
    parts = urlsplit(url)
    if not parts.path:
        return built / page, parts.fragment
    target = posixpath.normpath(posixpath.join(posixpath.dirname(page), unquote(parts.path)))
    if target == ".." or target.startswith("../"):
        return None, parts.fragment
    path = built / target
    if parts.path.endswith("/") or path.is_dir():
        path = path / "index.html"
    return path, parts.fragment


def _page_lang(built: pathlib.Path, path: pathlib.Path) -> str:
    root = _parse(path.read_text(encoding="utf-8")).root
    return _one(root, "html").attrs["lang"]


# ---- Files ---------------------------------------------------------------------------------


def test_three_pages_one_stylesheet_one_script_two_fonts_and_no_copied_images():
    files = [p.relative_to(SITE).as_posix() for p in SITE.rglob("*") if p.is_file()]
    assert sorted(f for f in files if f.endswith(".html")) == sorted(PAGES.values())
    assert [f for f in files if f.endswith(".css")] == ["assets/site.css"]
    assert [f for f in files if f.lower().endswith(".js")] == [SCRIPT]
    fonts = sorted(f for f in files if f.lower().endswith(".woff2"))
    assert fonts == sorted(f"assets/fonts/{name}" for name in FONTS)
    for font in fonts:
        assert (SITE / font).read_bytes()[:4] == b"wOF2", font
    # Images come from docs/img and frontend/public at build time; no other script or font.
    banned = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".svg", ".ico", ".mjs", ".cjs")
    banned += (".woff", ".ttf", ".otf", ".eot")
    assert [f for f in files if f.lower().endswith(banned)] == []


def test_the_fonts_come_with_their_licence():
    licence = (SITE / "assets" / "fonts" / "OFL.txt").read_text(encoding="utf-8")
    assert "SIL Open Font License" in licence and "Instrument Serif" in licence


def test_the_build_output_is_not_committed():
    assert "/_site/" in (REPO / ".gitignore").read_text().splitlines()


def test_the_build_adds_the_screenshots_and_logos(built):
    images = sorted(p.name for p in (REPO / "docs" / "img").glob("*.png"))
    assert sorted(p.name for p in (built / "assets" / "img").iterdir()) == images
    for logo in ("logo.svg", "logo-dark.svg"):
        assert (built / "assets" / logo).read_bytes() == (
            REPO / "frontend" / "public" / logo
        ).read_bytes()


def _run_build(script: pathlib.Path, *args: str, cwd: pathlib.Path):
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is not available")
    return subprocess.run(  # nosec B603  # fixed argv, no shell
        [bash, str(script), *args], cwd=cwd, capture_output=True, text=True, check=False
    )


def test_the_build_refuses_an_empty_out(tmp_path):
    # An unset variable passed as OUT must not put the site into /.
    result = _run_build(REPO / "scripts" / "build-site.sh", "", cwd=tmp_path)
    assert result.returncode == 2 and "OUT must not be empty" in result.stderr
    assert list(tmp_path.iterdir()) == []


def test_the_build_refuses_symbolic_links(tmp_path):
    # cp and the Pages upload follow links: a committed link would publish its target.
    repo = tmp_path / "repo"
    for name in ("site/index.html", "docs/img/a.png", "frontend/public/logo.svg"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("x")
    (repo / "frontend/public/logo-dark.svg").write_text("x")
    (repo / "scripts").mkdir()
    script = repo / "scripts" / "build-site.sh"
    shutil.copy(REPO / "scripts" / "build-site.sh", script)
    assert _run_build(script, str(tmp_path / "ok"), cwd=tmp_path).returncode == 0
    (repo / "secret.txt").write_text("not for the website")
    (repo / "site" / "leak.txt").symlink_to("../secret.txt")
    result = _run_build(script, str(tmp_path / "out"), cwd=tmp_path)
    assert result.returncode == 1 and "leak.txt" in result.stderr
    assert not (tmp_path / "out").exists()


# ---- Structure -----------------------------------------------------------------------------


@pytest.mark.parametrize("lang", LANGS)
def test_page_is_well_formed(built, lang):
    assert _parse((built / PAGES[lang]).read_text(encoding="utf-8")).errors == []


@pytest.mark.parametrize("lang", LANGS)
def test_the_encoding_is_declared_in_the_first_1024_bytes(built, lang):
    # A server that sends no charset (python3 -m http.server, say) leaves the browser to find
    # <meta charset> in the first 1024 bytes, so nothing long may come before it.
    data = (built / PAGES[lang]).read_bytes()
    meta = b'<meta charset="utf-8">'
    assert data.find(meta) != -1 and data.find(meta) + len(meta) <= 1024


@pytest.mark.parametrize("lang", LANGS)
def test_sections_have_the_same_ids_in_the_same_order(pages, lang):
    sections = list(_one(pages[lang], "main").iter("section"))
    assert [s.attrs.get("id") for s in sections] == SECTIONS
    # Each section is named by its own heading.
    for section in sections:
        (heading,) = [h for h in section.iter("h1", "h2") if h.attrs.get("id")]
        assert section.attrs["aria-labelledby"] == heading.attrs["id"]


def _levels(root: Node) -> list[int]:
    return [int(h.tag[1]) for h in root.iter() if re.fullmatch(r"h[1-6]", h.tag)]


@pytest.mark.parametrize("lang", LANGS)
def test_one_h1_and_headings_in_order(pages, lang):
    levels = _levels(pages[lang])
    assert levels.count(1) == 1 and levels[0] == 1
    assert all(b <= a + 1 for a, b in zip(levels, levels[1:], strict=False)), levels
    # The translations keep the English outline.
    assert levels == _levels(pages["en"])


@pytest.mark.parametrize("lang", LANGS)
def test_landmarks_skip_link_and_fragments(pages, lang):
    root = pages[lang]
    body = _one(root, "body")
    landmarks = [n.tag for n in body.children if isinstance(n, Node)]
    assert landmarks == ["a", "header", "main", "footer"]
    skip = next(body.iter("a"))
    assert skip.attrs["href"] == "#main" and _one(root, "main").attrs["id"] == "main"
    assert len(list(root.iter("nav"))) == 1
    ids = _ids(root)
    fragments = [a.attrs["href"][1:] for a in root.iter("a") if a.attrs["href"].startswith("#")]
    assert "quickstart" in fragments
    assert [f for f in fragments if f not in ids] == []


@pytest.mark.parametrize("lang", LANGS)
def test_title_and_description(pages, lang):
    assert _one(pages[lang], "title").text().strip()
    (meta,) = [m for m in pages[lang].iter("meta") if m.attrs.get("name") == "description"]
    assert meta.attrs["content"].strip()


# ---- Languages ------------------------------------------------------------------------------


@pytest.mark.parametrize("lang", LANGS)
def test_html_lang_and_hreflang_alternates(built, pages, lang):
    root = pages[lang]
    assert _one(root, "html").attrs["lang"] == lang
    alternates = {
        link.attrs["hreflang"]: link.attrs["href"]
        for link in root.iter("link")
        if link.attrs.get("rel") == "alternate"
    }
    assert sorted(alternates) == sorted([*LANGS, "x-default"])
    for hreflang, href in alternates.items():
        assert not _is_absolute(href), href
        path, _ = _resolve(built, PAGES[lang], href)
        assert path is not None and path.is_file(), href
        assert _page_lang(built, path) == ("en" if hreflang == "x-default" else hreflang)


@pytest.mark.parametrize("lang", LANGS)
def test_language_switcher(built, pages, lang):
    header = _one(pages[lang], "header")
    links = [a for a in header.iter("a") if "hreflang" in a.attrs]
    assert [a.attrs["hreflang"] for a in links] == list(LANGS)
    for a in links:
        target = a.attrs["hreflang"]
        # The visible code first, then the language's own name, in that language.
        assert a.attrs["lang"] == target
        assert a.text().strip().startswith(target.upper())
        current = a.attrs.get("aria-current")
        assert current == ("page" if target == lang else None), (target, current)
        path, _ = _resolve(built, PAGES[lang], a.attrs["href"])
        assert path is not None and path.is_file() and _page_lang(built, path) == target


# ---- Images ---------------------------------------------------------------------------------


def _png_size(path: pathlib.Path) -> tuple[int, int]:
    head = path.read_bytes()[:24]
    assert head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR", path
    return struct.unpack(">II", head[16:24])


@pytest.mark.parametrize("lang", LANGS)
def test_images_have_alt_text_size_and_lazy_loading(built, pages, lang):
    images = list(pages[lang].iter("img"))
    assert len(images) == 1 + len(SCREENSHOTS)
    for i, img in enumerate(images):
        assert img.attrs.get("alt", "").strip(), img.attrs["src"]
        width, height = int(img.attrs["width"]), int(img.attrs["height"])
        path, _ = _resolve(built, PAGES[lang], img.attrs["src"])
        assert path is not None and path.is_file(), img.attrs["src"]
        if path.suffix == ".png":
            assert (width, height) == _png_size(path), path.name
        else:
            box = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', path.read_text())
            assert box and float(box[1]) * height == float(box[2]) * width, path.name
        # The first image (the logo) loads at once, every later one when it comes near.
        assert img.attrs.get("loading") == (None if i == 0 else "lazy"), path.name
    gallery = list(_section(pages[lang], "screenshots").iter("img"))
    assert [posixpath.basename(i.attrs["src"]) for i in gallery] == SCREENSHOTS
    alts = [i.attrs["alt"] for i in gallery]
    assert len(set(alts)) == len(alts)


@pytest.mark.parametrize("lang", LANGS)
def test_screenshot_title_bars_state_the_file_and_its_size(built, pages, lang):
    figures = list(_section(pages[lang], "screenshots").iter("figure"))
    assert len(figures) == len(SCREENSHOTS)
    for figure in figures:
        path, _ = _resolve(built, PAGES[lang], _one(figure, "img").attrs["src"])
        assert path is not None
        width, height = _png_size(path)
        assert figure.attrs.get("data-bar") == f"{path.name} · {width} × {height}"


@pytest.mark.parametrize("lang", LANGS)
def test_the_h1_is_text_and_one_em(pages, lang):
    # The claim is its one <em>; the alignment pass measures the text where it stands.
    h1 = _one(pages[lang], "h1")
    assert [child.tag for child in h1.children if isinstance(child, Node)] == ["em"]


# ---- Links and resources ------------------------------------------------------------------


@pytest.mark.parametrize("lang", LANGS)
def test_relative_links_resolve(built, pages, lang):
    broken = []
    for node in pages[lang].iter():
        for attr in URL_ATTRS & node.attrs.keys():
            for url in _urls(node, attr):
                if _is_absolute(url):
                    continue
                path, fragment = _resolve(built, PAGES[lang], url)
                if path is None or not path.is_file():
                    broken.append(url)
                elif fragment and fragment not in _ids(_parse(path.read_text()).root):
                    broken.append(url)
    assert broken == []


@pytest.mark.parametrize("lang", LANGS)
def test_nothing_is_loaded_from_outside_the_site(pages, lang):
    root = pages[lang]
    head = _one(root, "head")
    prefix = "" if lang == "en" else "../"
    banned = {"noscript", "style", "iframe", "frame", "object", "embed", "video"}
    banned |= {"audio", "track", "base", "form", "svg", "math"}
    assert [n.tag for n in root.iter(*banned)] == []
    # One script, the site's own, deferred, in the head, with nothing inline.
    (script,) = list(root.iter("script"))
    assert script.parent is head
    assert script.attrs == {"src": f"{prefix}{SCRIPT}", "defer": ""}
    assert script.children == []
    # The policy comes before anything that loads, and it is the same on every page.
    (policy,) = [meta for meta in root.iter("meta") if "http-equiv" in meta.attrs]
    assert policy.attrs == {"http-equiv": "Content-Security-Policy", "content": CSP}
    order = [node for node in head.children if isinstance(node, Node)]
    loads = [order.index(node) for node in order if node.tag in ("link", "script")]
    assert order.index(policy) < min(loads)
    rels = [link.attrs.get("rel") for link in root.iter("link")]
    assert set(rels) == {"stylesheet", "icon", "alternate", "preload"}
    assert rels.count("stylesheet") == 1
    # Only the two font files are preloaded.
    preloads = [link.attrs for link in root.iter("link") if link.attrs.get("rel") == "preload"]
    assert preloads == [
        {
            "rel": "preload",
            "href": f"{prefix}assets/fonts/{name}",
            "as": "font",
            "type": "font/woff2",
            "crossorigin": "",
        }
        for name in FONTS
    ]
    external = []
    for node in root.iter():
        for name, value in node.attrs.items():
            assert name != "style" and not name.startswith("on"), (node.tag, name)
            if node.tag == "a" and name == "href":
                if _is_absolute(value) and urlsplit(value).scheme != "https":
                    external.append(value)  # only https links, no mailto: or javascript:
                continue
            urls = _urls(node, name) if name in URL_ATTRS else []
            if "://" in value or any(_is_absolute(url) for url in urls):
                external.append(f"<{node.tag} {name}={value!r}>")
    assert external == []


def test_the_stylesheet_loads_only_the_two_fonts():
    (css,) = SITE.rglob("*.css")
    raw = css.read_text(encoding="utf-8")
    # A CSS escape could spell any of the names below (\75 rl( is url(); the stylesheet needs none.
    assert "\\" not in raw
    text = re.sub(r"/\*.*?\*/", "", raw, flags=re.S).lower()
    for banned in ("@import", "image-set("):
        assert banned not in text, banned
    faces = re.findall(r"@font-face\s*\{([^{}]*)\}", text)
    assert len(faces) == text.count("@font-face") == 14
    sources = [re.search(r"(?:^|;)\s*src\s*:([^;]*)", face)[1].strip() for face in faces]
    # Two faces are the font files next to the stylesheet; the other twelve are the visitor's own
    # fonts, scaled to stand in until they load (Times New Roman or Liberation Serif, and
    # Android's Noto Serif), in roman and italic, with one scale for each page's language.
    urls = [re.fullmatch(r'url\("([^"]*)"\) format\("woff2"\)', src) for src in sources]
    assert sorted(m[1] for m in urls if m) == sorted(f"fonts/{name}" for name in FONTS)
    local = [src for src, m in zip(sources, urls, strict=True) if not m]
    assert len(local) == 12
    for src in local:
        assert re.fullmatch(r'local\("[^"]+"\)(\s*,\s*local\("[^"]+"\))*', src), src
    assert text.count("url(") == 2


# What a script would need to load or send anything, or to write or parse markup or styles that
# could.
SCRIPT_BANNED = (
    "fetch(",
    "XMLHttpRequest",
    "sendBeacon",
    "WebSocket",
    "EventSource",
    "import",
    "eval(",
    "Function(",
    "innerHTML",
    "outerHTML",
    "insertAdjacentHTML",
    "document.write",
    "cookie",
    "Storage",
    "indexedDB",
    "://",
    "cssText",
    "href",
    ".src",
    "Worker",
    "postMessage",
    "location",
    "atob(",
    "fromCharCode",
    # Markup parsed from a string makes elements without createElement: a <meta http-equiv=
    # refresh> navigates, and the policy cannot stop that.
    "createContextualFragment",
    "DOMParser",
    "HTMLUnsafe",
    "srcdoc",
    "http-equiv",
    # The window by another name, to reach the names above by a computed property.
    "defaultView",
    "globalThis",
    # Not covered by the policy: navigation, the Cache API, the storage manager, and URLs that
    # name another host without a scheme.
    "open(",
    "caches",
    ".storage",
    "'//",
    '"//',
    "`//",
)


def test_the_script_is_small_and_loads_nothing():
    data = (SITE / SCRIPT).read_bytes()
    assert len(data) <= SCRIPT_MAX_BYTES, len(data)
    text = data.decode("utf-8")
    assert [word for word in SCRIPT_BANNED if word in text] == []
    # A name built at run time escapes the list (window['fe' + 'tch'], d['create' + 'Element']):
    # no property is read through a string, and no string is joined inside brackets.
    assert re.search(r"""[\w$)\]]\s*\[\s*['"`]""", text) is None
    assert re.search(r"""\[[^\[\]]*(?:['"`]\s*\+|\+\s*['"`])""", text) is None
    assert re.search(r"""setAttribute\(\s*['"`]style""", text) is None
    assert re.search(r"""createElement\(\s*['"`](script|link|img)\b""", text, re.I) is None
    # Elements are made only by the el() helper, and only these four kinds, so with no markup
    # parsed (above) no script, link, image or frame can be made, whatever the props say.
    assert text.count("createElement(") == 1 and "d.createElement(tag)" in text
    tags = re.findall(r"\bel\(\s*([^,)]*)", text)
    assert tags and set(tags) <= {"'div'", "'i'", "'button'", "'span'"}, tags
    # Escapes could spell any of them.
    assert re.search(r"\\[xu]", text) is None


def test_the_script_hides_only_what_is_below_the_fold_and_only_if_it_can_show_it():
    # Before anything else the script returns unless both observers exist, so a browser without
    # them never gets .rv; and it tags an element .rv only after it has skipped what starts
    # above the fold, so the first screen is never hidden.
    text = (SITE / SCRIPT).read_text(encoding="utf-8")
    statements = [line.strip() for line in text.splitlines()[1:] if line.strip()]
    assert statements[:3] == [
        "(() => {",
        "const d = document, h1 = d.querySelector('#hero h1');",
        "if (!(window.IntersectionObserver && window.ResizeObserver)) return;",
    ]
    # 'rv' is written once, in the loop over the reveal hooks, after the skip.
    assert re.findall(r"""['"`]\s*rv\s*['"`]""", text) == ["'rv'"]
    hooks = "for (const e of d.querySelectorAll('[data-rv], [data-rv-list] > *')) {\n"
    loop = text.split(hooks, 1)[1].split("\n  }\n", 1)[0].splitlines()
    assert loop[0].strip() == "if (e.getBoundingClientRect().top < innerHeight) continue;"
    assert "e.classList.add('rv');" in [line.strip() for line in loop[1:]]


# ---- Content --------------------------------------------------------------------------------


def _without_comment(line: str) -> str:
    """A shell line without its comment: everything from a `#` after a blank, outside quotes."""
    quote = ""
    for i, ch in enumerate(line):
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i].rstrip()
    return line.rstrip()


def _commands(code: str) -> list[str]:
    return [cmd for cmd in (_without_comment(line) for line in code.splitlines()) if cmd]


def _readme_quickstart() -> list[str]:
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    section = readme.split("\n## Quick start", 1)[1]
    block = re.search(r"^```bash\n(.*?)^```", section, re.M | re.S)
    assert block, "README.md has no bash block under 'Quick start'"
    return _commands(block[1])


@pytest.mark.parametrize("lang", LANGS)
def test_quickstart_commands_equal_the_readme(pages, lang):
    (code,) = list(_section(pages[lang], "quickstart").iter("pre"))
    commands = _commands(code.text())
    assert commands == _readme_quickstart() and commands
    # The labels of the copy button that assets/site.js adds, in the page's language.
    for label in ("data-copy", "data-copied", "data-copy-failed"):
        assert code.attrs[label].strip(), label


@pytest.mark.parametrize("lang", LANGS)
def test_the_copy_button_copies_only_the_commands(pages, lang):
    # A zsh without interactivecomments, as macOS ships it, runs a pasted comment: the backticks
    # in "(also run by `make up`)" would start make. assets/site.js therefore copies the text
    # without its comments, from the blanks before a "#" to the end of the line.
    script = (SITE / SCRIPT).read_text(encoding="utf-8")
    assert "pre.textContent.replace(/ *#.*$/gm, '')" in script
    (code,) = list(_section(pages[lang], "quickstart").iter("pre"))
    copied = re.sub(r" *#.*$", "", code.text(), flags=re.M)
    assert copied.split("\n") == _readme_quickstart()
    # Each comment is one muted span at the end of its line.
    comments = [node.text() for node in code.iter("span") if node.attrs.get("class") == "cm"]
    assert len(comments) == len(_readme_quickstart())
    assert all(comment.startswith("# ") for comment in comments)


def test_without_the_script_nothing_is_hidden():
    # Only assets/site.js adds .rv, and only to what is below the fold. The stylesheet hides an
    # element for its reveal only under "prefers-reduced-motion: no-preference" and never by the
    # data-rv hooks themselves, so a page without the script shows everything; every animation
    # and transition sits in that block too, apart from the print rule that switches them off.
    raw = (SITE / "assets" / "site.css").read_text(encoding="utf-8")
    text = re.sub(r"/\*.*?\*/", "", raw, flags=re.S)
    assert "[data-rv" not in text
    head = "@media (prefers-reduced-motion: no-preference)"
    assert text.count(head) == 1
    start, depth = text.index(head), 0
    for end in range(text.index("{", start), len(text)):
        depth += {"{": 1, "}": -1}.get(text[end], 0)
        if depth == 0:
            break
    outside = text[:start] + text[end + 1 :]
    rules = re.findall(r"([^{}]+)\{([^{}]*)\}", outside)
    hiding = re.compile(
        r"(?:^|;)\s*(?:opacity\s*:\s*0*\.?0+%?|visibility\s*:\s*(?:hidden|collapse)"
        r"|display\s*:\s*none|content-visibility\s*:\s*hidden)\s*(?:!important\s*)?(?:;|$)"
    )
    hidden = [" ".join(sel.split()) for sel, body in rules if hiding.search(body.strip())]
    # The alignment cursor and its rule start unseen; the alignment layer and the ruler are
    # hidden in forced colours and in print.
    assert hidden == [".ap-box", ".ap-rule", ".ap, .hero-grid::after", ".ap"]
    assert "@keyframes" not in outside
    moving = re.findall(r"(?<![-\w])(?:animation|transition)\s*:\s*([^;}]*)", outside)
    assert moving and set(moving) == {"none !important"}


def _repository_file(href: str) -> str | None:
    """The repository path a link to a file rendered by GitHub names, else None."""
    parts = urlsplit(href)
    if (parts.scheme, parts.netloc) != ("https", "github.com"):
        return None
    if not parts.path.startswith(BLOB):
        return None
    return unquote(parts.path[len(BLOB) :])


def _expected_doc(name: str, lang: str) -> str:
    if name == "README":
        return "README.md" if lang == "en" else f"docs/{lang}/README.md"
    return f"docs/{name}.md" if lang == "en" else f"docs/{lang}/{name}.md"


@pytest.mark.parametrize("lang", LANGS)
def test_documentation_links_name_existing_files_in_the_page_language(pages, lang):
    allowed = {_expected_doc(name, lang) for name in (*GUIDES, "README")} | ENGLISH_ONLY
    linked = []
    for a in pages[lang].iter("a"):
        path = _repository_file(a.attrs["href"])
        if path is None:
            continue
        # No section names: nothing would notice when a heading is renamed.
        assert not urlsplit(a.attrs["href"]).fragment, a.attrs["href"]
        linked.append(path)
        assert (REPO / path).is_file(), path
        assert path in allowed, f"{path} is not the {lang} version"
    # The documentation section lists the README and every guide.
    docs = {_repository_file(a.attrs["href"]) for a in _section(pages[lang], "docs").iter("a")}
    assert docs == {_expected_doc(name, lang) for name in (*GUIDES, "README")}
    assert set(linked) >= {"LICENSE", "CHANGELOG.md", "SECURITY.md"}


# ---- The Pages workflow -------------------------------------------------------------------

WORKFLOW = REPO / ".github" / "workflows" / "pages.yml"


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def test_pages_workflow_runs_on_site_changes_to_main_and_by_hand():
    workflow = _workflow()
    on = workflow.get("on", workflow.get(True))  # YAML 1.1 reads the key `on` as True
    assert set(on) == {"push", "workflow_dispatch"}
    assert on["push"]["branches"] == ["main"]
    assert on["push"]["paths"] == [
        "site/**",
        "docs/img/**",
        "frontend/public/logo*.svg",
        "scripts/build-site.sh",
        ".github/workflows/pages.yml",
    ]


def test_pages_workflow_has_least_privilege():
    workflow = _workflow()
    jobs = workflow["jobs"]
    assert workflow["permissions"] == {}
    # configure-pages reads the Pages settings (GET /repos/{owner}/{repo}/pages).
    assert jobs["build"]["permissions"] == {"contents": "read", "pages": "read"}
    assert jobs["deploy"]["permissions"] == {"pages": "write", "id-token": "write"}
    assert jobs["deploy"]["needs"] == "build"
    assert jobs["deploy"]["environment"] == {
        "name": "github-pages",
        "url": "${{ steps.deployment.outputs.page_url }}",
    }
    # One deployment at a time, and a running one is never cancelled half-way.
    assert workflow["concurrency"] == {"group": "pages", "cancel-in-progress": False}


def test_pages_workflow_steps_are_pinned_and_bounded():
    jobs = _workflow()["jobs"]
    uses = []
    for name, job in jobs.items():
        assert 0 < job.get("timeout-minutes", 0) <= 15, name
        for step in job["steps"]:
            if "uses" in step:
                assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", step["uses"]), step
                uses.append(step["uses"].split("@")[0])
            if step.get("uses", "").startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] is False
    # deploy-pages cancels a deployment that takes longer than its timeout (10 minutes by
    # default); the runner must not stop the job first.
    assert jobs["deploy"]["timeout-minutes"] > 10
    assert uses == [
        "actions/checkout",
        "actions/configure-pages",
        "actions/upload-pages-artifact",
        "actions/deploy-pages",
    ]
    runs = [step["run"] for step in jobs["build"]["steps"] if "run" in step]
    assert runs == ["bash scripts/build-site.sh"]
    (upload,) = [s for s in jobs["build"]["steps"] if "upload-pages-artifact" in s.get("uses", "")]
    assert upload["with"]["path"] == "_site"
