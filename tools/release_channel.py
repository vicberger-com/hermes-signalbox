"""Print the GitHub release channel of this version: ``prerelease`` or ``stable`` (#243).

    python tools/release_channel.py

One source decides: the ``Development Status`` classifier in ``pyproject.toml``. Below
``5 - Production/Stable`` (Planning, Pre-Alpha, Alpha, Beta) a release is published as a GitHub
pre-release, so a Beta version never shows as "Latest". Exits 1 when there is no such classifier, more
than one, or one without a number, so the release workflow stops before it publishes anything.
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"
STABLE_FROM = 5  # "Development Status :: 5 - Production/Stable"


def channel(project: dict[str, object]) -> str:
    """``prerelease`` or ``stable`` for a ``[project]`` table; ``ValueError`` when the status is unclear."""
    classifiers = project.get("classifiers")
    entries = [str(c) for c in classifiers] if isinstance(classifiers, list) else []
    statuses = [c for c in entries if c.startswith("Development Status ::")]
    if len(statuses) != 1:
        raise ValueError(
            f"pyproject.toml needs exactly one Development Status classifier, found {len(statuses)}"
        )
    match = re.fullmatch(r"Development Status :: (\d) - .+", statuses[0])
    if match is None:
        raise ValueError(f"unreadable Development Status classifier: {statuses[0]!r}")
    return "stable" if int(match.group(1)) >= STABLE_FROM else "prerelease"


def main(argv: list[str]) -> int:
    if argv:
        print("usage: python tools/release_channel.py", file=sys.stderr)
        return 2
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]
    try:
        print(channel(project))
    except ValueError as exc:
        print(f"release_channel: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
