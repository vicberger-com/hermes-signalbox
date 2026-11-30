"""Shared helpers for core tests (importable: `tests` is on pythonpath)."""

from __future__ import annotations

import json
import textwrap
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hermes_signalbox.manifest import Manifest, load_manifest

ManifestFactory = Callable[..., Manifest]


@pytest.fixture
def make_manifest(tmp_path: Path) -> ManifestFactory:
    """Write a minimal valid module and load it. Keyword arguments override manifest fields."""
    counter = iter(range(1000))

    def factory(
        module_id: str = "demo",
        *,
        request: list[str] | None = None,
        net_hosts: list[str] | None = None,
        secrets: list[str] | None = None,
        panels: list[str] | None = None,
        log_streams: list[str] | None = None,
        policies: list[str] | None = None,
        programs: list[str] | None = None,
        requires_core: str = ">=1.0,<2",
    ) -> Manifest:
        d = tmp_path / f"{module_id}-{next(counter)}"
        d.mkdir()
        (d / "mod.py").write_text("class Mod: ...\n", encoding="utf-8")
        lists = {
            "request": request if request is not None else ["ui.panel"],
            "net_hosts": net_hosts or [],
            "secrets": secrets or [],
            "panels": panels if panels is not None else [f"{module_id}.status"],
            "log_streams": log_streams if log_streams is not None else [module_id],
            "policies": policies or [],
        }
        q = {k: json.dumps(v) for k, v in lists.items()}
        programs_line = f"programs = {json.dumps(programs)}\n" if programs is not None else ""
        (d / "module.toml").write_text(
            f"""schema = 1
[module]
id = "{module_id}"
name = "Demo"
version = "0.1.0"
license = "Apache-2.0"
license_class = "open"
summary = "test module"
requires_core = "{requires_core}"
isolation = "in-process"
entry = "mod:Mod"
[capabilities]
request = {q["request"]}
net_hosts = {q["net_hosts"]}
secrets = {q["secrets"]}
{programs_line}[contributes]
panels = {q["panels"]}
log_streams = {q["log_streams"]}
policies = {q["policies"]}
[lifecycle]
activation = "manual"
""",
            encoding="utf-8",
        )
        return load_manifest(d)

    return factory


@dataclass
class RecordingAudit:
    """AuditSink test double: keeps every record in memory."""

    records: list[dict[str, Any]] = field(default_factory=list)

    def append(self, *, actor: str, action: str, module: str, detail: Mapping[str, str]) -> None:
        self.records.append({"actor": actor, "action": action, "module": module, "detail": dict(detail)})

    def actions(self) -> list[str]:
        return [r["action"] for r in self.records]


@pytest.fixture
def audit() -> RecordingAudit:
    return RecordingAudit()


GOOD = """
class Mod:
    def __init__(self):
        self.ctx = None
    def activate(self, ctx):
        self.ctx = ctx
        ctx.log("{id}", "activated")
    def deactivate(self):
        self.ctx = None
    def health(self):
        return (self.ctx is not None, "ok")
"""


def write_module(
    root: Path,
    module_id: str,
    code: str = GOOD,
    *,
    request: tuple[str, ...] = (),
    activation: str = "manual",
    idle: int = 0,
    isolation: str = "in-process",
    entry: str = "mod:Mod",
    extra_files: dict[str, str] | None = None,
    requires_core: str = ">=1.0,<2",
) -> Path:
    d = root / module_id
    d.mkdir(parents=True)
    module_file = entry.split(":")[0].replace(".", "/")
    target = d / f"{module_file}.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(textwrap.dedent(code).replace("{id}", module_id), encoding="utf-8")
    for name, text in (extra_files or {}).items():
        (d / name).parent.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(textwrap.dedent(text), encoding="utf-8")
    idle_line = f"idle_stop_seconds = {idle}\n" if idle else ""
    (d / "module.toml").write_text(
        f"""schema = 1
[module]
id = "{module_id}"
name = "{module_id}"
version = "0.1.0"
license = "Apache-2.0"
license_class = "open"
summary = "test"
requires_core = "{requires_core}"
isolation = "{isolation}"
entry = "{entry}"
[capabilities]
request = {json.dumps(list(request))}
[contributes]
panels = ["{module_id}.status"]
log_streams = ["{module_id}"]
[lifecycle]
activation = "{activation}"
{idle_line}""",
        encoding="utf-8",
    )
    return d


def log_events(core: Any, module_id: str) -> list[tuple[str, dict[str, Any]]]:
    """A module's own log as (event, fields), oldest first, read through ``module log`` (H6 WP4b)."""
    result = core.run("module", "log", {"id": module_id, "n": 1000}, actor="t")
    return [(str(r["event"]), dict(r["fields"])) for r in result["records"]]


class FakeHermesCtx:
    """A recording stand-in for Hermes's ``PluginContext`` (the registrations the adapter makes)."""

    def __init__(self, data_dir: Path, settings: dict[str, Any] | None = None) -> None:
        self.state = SimpleNamespace(data_dir=data_dir)
        self.settings = settings or {}
        self.tools: dict[str, dict[str, Any]] = {}
        self.commands: dict[str, Callable[[str], str | None]] = {}
        self.cli: dict[str, dict[str, Any]] = {}
        self.idle: dict[str, dict[str, Any]] = {}
        self.patterns: list[str] = []
        self.hooks: dict[str, Callable[..., Any]] = {}
        self.middleware: dict[str, Callable[..., Any]] = {}
        self.unload_callbacks: list[Callable[[], None]] = []

    def get_config(self, key: str, default: Any = None) -> Any:
        return self.settings.get(key, default)

    def register_tool(self, name: str, toolset: str, schema: dict[str, Any], handler: Callable[..., str],
                      **kw: Any) -> None:  # fmt: skip
        self.tools[name] = {"toolset": toolset, "schema": schema, "handler": handler, **kw}

    def register_command(self, name: str, handler: Callable[[str], str | None], description: str = "",
                         args_hint: str = "") -> None:  # fmt: skip
        self.commands[name] = handler

    def register_cli_command(
        self,
        name: str,
        help: str,
        setup_fn: Callable[..., None],
        handler_fn: Any = None,
        description: str = "",
    ) -> None:
        self.cli[name] = {"setup": setup_fn, "handler": handler_fn}

    def register_idle_task(self, name: str, fn: Callable[[Any], str | None], *, interval_hours: float,
                           min_idle_hours: float = 2.0, first_run: str = "defer") -> None:  # fmt: skip
        self.idle[name] = {"fn": fn, "interval_hours": interval_hours}

    def register_redaction_patterns(self, patterns: list[str]) -> int:
        self.patterns.extend(patterns)
        return len(patterns)

    def register_hook(self, name: str, fn: Callable[..., Any]) -> None:
        self.hooks[name] = fn

    def register_middleware(self, kind: str, fn: Callable[..., Any]) -> None:
        self.middleware[kind] = fn

    def on_unload(self, callback: Callable[[], None]) -> None:
        self.unload_callbacks.append(callback)

    def unload(self) -> None:
        """What Hermes does when the plugin is disabled, uninstalled or force-reloaded: the callbacks, newest
        first."""
        callbacks, self.unload_callbacks = self.unload_callbacks[::-1], []
        for callback in callbacks:
            callback()
