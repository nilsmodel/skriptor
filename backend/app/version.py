"""Skriptor's version and the commit it was built from, shown to admins only
(GET /api/admin/system; FastAPI's version in the API docs, which are off in prod).

VERSION is the backend's single source; tests/test_version.py keeps it in step
with pyproject.toml, frontend/package.json and the image tag in docker-compose.yml.
"""

from __future__ import annotations

import re
from pathlib import Path

VERSION = "0.4.2"

# git archive and GitHub's source tarballs write the commit's full SHA into this
# file (export-subst in .gitattributes), so a release archive knows its revision
# without a .git directory in the image. A git checkout keeps the placeholder.
REVISION_FILE = Path(__file__).with_name("REVISION")
_SHA = re.compile(r"[0-9a-f]{40}")


def read_revision(path: Path = REVISION_FILE) -> str | None:
    """The full commit SHA in ``path``, or None: the unsubstituted placeholder of a
    git checkout, a missing or unreadable file, anything that is no SHA."""
    try:
        text = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return text if _SHA.fullmatch(text) else None


# Read once at import: the file belongs to the image and never changes at runtime.
REVISION = read_revision()
