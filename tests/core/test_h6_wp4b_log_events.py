"""H6 WP4b (V-8): every bundled module writes a log line for its main work, and its README lists exactly the
events its code writes, so an operator reading ``module log <id>`` knows what each line means and what is
never logged. The events come from the code (``ctx.log(stream, "<event>", ...)``, and resources' ``_record``),
not from the README, so a new log line without documentation fails here."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from hermes_signalbox.core import BUILTIN_MODULES

pytestmark = pytest.mark.bundled_modules

MODULES = sorted(p.name for p in Path(BUILTIN_MODULES).iterdir() if (p / "module.toml").is_file())
SECTION = re.compile(r"^## Log \(`module log (?P<id>[a-z_]+)`\)\n(?P<body>.*?)(?=^## |\Z)", re.M | re.S)
ROW = re.compile(r"^\| `(?P<event>[a-z][a-z0-9_]*)` \|", re.M)


def _events_in_code(module_id: str) -> tuple[set[str], list[str]]:
    """Literal event names the module's code logs, and any log call whose event is not a literal."""
    events: set[str] = set()
    dynamic: list[str] = []
    for path in sorted((Path(BUILTIN_MODULES) / module_id).rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            name, args = node.func.attr, node.args
            if name == "log" and len(args) >= 2:
                event = args[1]
            elif name == "_record" and module_id == "resources" and args:
                event = args[0]  # resources logs and audits through one helper
            else:
                continue
            if isinstance(event, ast.Constant) and isinstance(event.value, str):
                events.add(event.value)
            else:
                dynamic.append(f"{path.name}:{node.lineno}")
    return events, dynamic


def test_h6_wp4b_every_bundled_module_logs_something() -> None:
    assert len(MODULES) == 13  # H6 WP7 adds breaker
    silent = [m for m in MODULES if not _events_in_code(m)[0]]
    assert silent == []


@pytest.mark.parametrize("module_id", MODULES)
def test_h6_wp4b_the_readme_lists_exactly_the_events_the_code_logs(module_id: str) -> None:
    events, dynamic = _events_in_code(module_id)
    allowed_dynamic = ["resources_module.py"] if module_id == "resources" else []
    assert [d for d in dynamic if d.split(":")[0] not in allowed_dynamic] == []
    readme = (Path(BUILTIN_MODULES) / module_id / "README.md").read_text(encoding="utf-8")
    section = SECTION.search(readme)
    assert section, f"{module_id}/README.md has no '## Log (`module log {module_id}`)' section"
    assert section["id"] == module_id
    listed = ROW.findall(section["body"])
    assert len(listed) == len(set(listed)), f"{module_id}: an event is listed twice"
    assert set(listed) == events, f"{module_id}: README lists {sorted(listed)}, code logs {sorted(events)}"
    assert "| Event | When | Fields |" in section["body"]


@pytest.mark.parametrize("module_id", MODULES)
def test_h6_wp4b_event_names_are_plain_identifiers(module_id: str) -> None:
    events, _ = _events_in_code(module_id)
    bad = [e for e in events if not re.fullmatch(r"[a-z][a-z0-9_]*", e)]
    assert bad == []
