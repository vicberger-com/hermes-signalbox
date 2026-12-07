"""H6 WP5 (V-9, V-11; ADR-0018): a module states its standard in ``[results] standard`` and reports what it
did over a period through a declared read-only ``results`` action; ``module results <id> --period`` shows
both, the module screen's Results section shows them with a period choice. A module that can run without
being able to work declares a read-only ``readiness`` action; the supervisor raises a "not ok" answer as a
finding that reaches the Inbox, and resolves it when the cause is gone."""

from __future__ import annotations

import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sy_testing import write_module

from hermes_signalbox.core import BUILTIN_MODULES, Core
from hermes_signalbox.errors import SignalboxError, UsageError
from hermes_signalbox.hermes import dashboard
from hermes_signalbox.manifest import validate_document
from hermes_signalbox.present import TEXT, render

GAUGE = """
    class Mod:
        def __init__(self):
            self.ctx = None
            self.seen = None
            self.broken = ""
        def activate(self, ctx):
            self.ctx = ctx
            ctx.register_action("results", self.answer, read_only=True, params={"since": int, "until": int})
            ctx.register_action("readiness", self.readiness, read_only=True)
        def readiness(self):
            return {"ok": not self.broken, "reason": self.broken}
        def answer(self, since, until):
            return self.results(since, until)  # a test can swap ``results`` after registration
        def results(self, since, until):
            self.seen = (since, until)
            return {
                "summary": "Counted 3 of 4 runs.",
                "met": False,
                "measures": [{"label": "Runs", "value": 4}, {"label": "Counted", "value": 3, "unit": "runs"}],
                "tables": [{"title": "By day", "columns": ["Day", "Runs"], "rows": [["2026-11-29", 4]]}],
                "note": "One run had no time.",
            }
        def deactivate(self):
            self.ctx = None
        def health(self):
            return (self.ctx is not None, "ok" if self.ctx is not None else "stopped")
"""

STANDARD = "Every run is counted, and a run that is not says why."

GAUGE_TOML = f"""
[actions.results]
meaning = "What the module did over a period, against its standard."
changes_state = false
model = true
args.since = {{ type = "integer", meaning = "Start of the period, in seconds since 1970.", required = true }}
args.until = {{ type = "integer", meaning = "End of the period, in seconds since 1970.", required = true }}

[actions.readiness]
meaning = "Whether the module can do its work now."
changes_state = false
model = true

[results]
standard = "{STANDARD}"
"""


def _gauge(root: Path) -> None:
    d = write_module(root, "gauge", GAUGE)
    toml = (d / "module.toml").read_text(encoding="utf-8")
    toml = toml.replace("[contributes]\n", '[contributes]\ncommands = ["results", "readiness"]\n')
    (d / "module.toml").write_text(toml + GAUGE_TOML, encoding="utf-8")


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    root = tmp_path / "modules"
    _gauge(root)
    write_module(root, "plain")
    with Core(data_dir=tmp_path / "data", trusted_roots=[root], module_roots=[root], hosting=True) as c:
        for mid in ("gauge", "plain"):
            c.run("module", "activate", {"id": mid}, actor="t")
        yield c


def results(core: Core, module_id: str = "gauge", actor: str = "t", **p: Any) -> Any:
    return core.run("module", "results", {"id": module_id, **p}, actor=actor)


def _doc(standard: Any) -> dict[str, Any]:
    doc = tomllib.loads((Path(BUILTIN_MODULES) / "inbox" / "module.toml").read_text(encoding="utf-8"))
    doc["results"] = {"standard": standard}
    return doc


# --- the declaration ------------------------------------------------------------------------------------


def test_h6_wp5_the_standard_is_declared_as_one_plain_line() -> None:
    assert validate_document(_doc(STANDARD)) == []
    for bad in ("", "two\nlines", "x" * 301, 7):
        assert validate_document(_doc(bad)), bad
    doc = _doc(STANDARD)
    doc["results"]["extra"] = "no"
    assert validate_document(doc)


def test_h6_wp5_the_standard_is_on_the_manifest(core: Core) -> None:
    assert core.manager.manifest("gauge").results_standard == STANDARD
    assert core.manager.manifest("plain").results_standard == ""


# --- module results ---------------------------------------------------------------------------------------


def test_h6_wp5_results_cover_the_period_asked_for(core: Core) -> None:
    out = results(core, period="24h")
    inst = core.manager._entry("gauge").instance
    since, until = inst.seen
    assert until - since == 24 * 3600
    assert out["available"] is True and out["standard"] == STANDARD
    assert out["period"] == {"since": since, "until": until, "label": "last 24 hours"}
    assert out["summary"] == "Counted 3 of 4 runs." and out["met"] is False
    assert out["measures"][1] == {"label": "Counted", "value": 3, "unit": "runs"}
    assert out["tables"][0]["rows"] == [["2026-11-29", 4]] and out["note"] == "One run had no time."


def test_h6_wp5_the_default_period_is_seven_days_and_bad_periods_are_refused(core: Core) -> None:
    assert results(core)["period"]["label"] == "last 7 days"
    assert results(core, period="30d")["period"]["label"] == "last 30 days"
    assert results(core, period="1h")["period"]["label"] == "last 1 hour"
    for bad in ("7x", "0d", "91d", "2026-11-29", "-1d"):
        with pytest.raises(UsageError, match="period"):
            results(core, period=bad)


def test_h6_wp5_a_module_that_reports_nothing_says_so(core: Core) -> None:
    out = results(core, "plain")
    assert out["available"] is False and out["standard"] == ""
    assert out["reason"] == "plain does not report results yet."
    core.run("module", "deactivate", {"id": "gauge"}, actor="t")
    out = results(core)
    assert out["available"] is False and out["standard"] == STANDARD  # the standard shows while stopped
    assert out["reason"] == "gauge is not running; its results are read while it runs."


def test_h6_wp5_a_module_answer_of_the_wrong_shape_is_not_shown_as_results(core: Core) -> None:
    inst = core.manager._entry("gauge").instance
    for wrong in (["not", "a", "mapping"], "text", {"summary": 3}):
        inst.results = lambda since, until, wrong=wrong: wrong
        out = results(core)
        assert out["available"] is True  # it answered
        assert out["summary"] == "The module answered, but not in the results form."
        assert out["measures"] == [] and out["met"] is None
    inst.results = lambda since, until: {
        "summary": "x\x1b[2J  y",
        "met": "yes",
        "measures": [{"label": 5}, "x"],
    }
    out = results(core)
    assert out["summary"] == "x\x1b[2J y" and out["met"] is None and out["measures"] == []


def test_h6_wp5_unknown_module_is_refused(core: Core) -> None:
    with pytest.raises(SignalboxError):
        results(core, "nope")


def test_h6_wp5_each_bundled_readme_states_the_standard_its_manifest_declares() -> None:
    declared = {}
    for d in sorted(Path(BUILTIN_MODULES).iterdir()):
        if (d / "module.toml").is_file():
            doc = tomllib.loads((d / "module.toml").read_text(encoding="utf-8"))
            standard = dict(doc.get("results") or {}).get("standard")
            if standard:
                declared[d.name] = standard
                readme = " ".join((d / "README.md").read_text(encoding="utf-8").split())
                assert f"## Results (`module results {d.name}`) Standard: {standard}" in readme, d.name
                assert "results" in doc["actions"] and doc["actions"]["results"]["changes_state"] is False
    assert {"meter", "router"} <= set(declared)  # WP5b adds the other ten (test_h6_wp5b_results)


def test_h6_wp5_the_text_answer_leads_with_the_summary_and_states_the_standard(core: Core) -> None:
    text = render("module", "results", results(core, period="24h"), style=TEXT)
    lines = text.splitlines()
    assert lines[0] == "gauge, last 24 hours: Counted 3 of 4 runs. The standard is not met."
    assert f"Standard: {STANDARD}" in lines
    assert "Counted: 3 runs" in text and "By day" in text and "One run had no time." in text
    stopped = render("module", "results", results(core, "plain"), style=TEXT)
    assert stopped.splitlines()[0] == "plain does not report results yet."


# --- the dashboard Results section ------------------------------------------------------------------------


def _section(screen: dict[str, Any], key: str) -> dict[str, Any]:
    return next(s for s in screen["sections"] if s["key"] == key)


def test_h6_wp5_the_results_section_shows_the_standard_the_period_and_the_numbers(core: Core) -> None:
    out = results(core, period="30d")
    screen = dashboard.module_screen(
        "gauge", {"id": "gauge", "status": "active"}, {}, {}, {}, {}, results=out
    )
    section = _section(screen, "results")
    assert section["available"] is True and section["standard"] == STANDARD
    assert section["summary"] == "Last 30 days: Counted 3 of 4 runs. The standard is not met."
    assert section["periods"] == [
        {"key": "24h", "label": "24 hours", "current": False},
        {"key": "7d", "label": "7 days", "current": False},
        {"key": "30d", "label": "30 days", "current": True},
    ]
    assert section["fields"][0] == {"label": "Runs", "value": "4"}
    assert section["tables"][0]["title"] == "By day"
    assert section["command"] == "hermes signalbox module results gauge --period 30d"


def test_h6_wp5_the_results_section_says_why_there_are_none(core: Core) -> None:
    screen = dashboard.module_screen("plain", {"id": "plain"}, {}, {}, {}, {}, results=results(core, "plain"))
    section = _section(screen, "results")
    assert section["available"] is False and section["text"] == "plain does not report results yet."
    broken = dashboard.module_screen("gauge", {"id": "gauge"}, {}, {}, {}, {}, results=SignalboxError("boom"))
    assert _section(broken, "results")["text"] == "Could not read the results: boom"


# --- V-11: running but cannot do its work -----------------------------------------------------------------


def test_h6_wp5_v11_a_running_module_that_cannot_work_raises_a_finding_that_reaches_the_inbox(
    tmp_path: Path,
) -> None:
    root = tmp_path / "modules"
    _gauge(root)
    roots = [Path(BUILTIN_MODULES), root]
    with Core(data_dir=tmp_path / "data", trusted_roots=roots, module_roots=roots, hosting=True) as c:
        for mid, caps in (
            ("supervisor", ("schedule", "core.read", "ui.panel")),
            ("inbox", ("core.read", "ui.panel")),
        ):
            for cap in caps:
                c.run("module", "grant", {"id": mid, "capability": cap}, actor="t")
            c.run("module", "activate", {"id": mid}, actor="t")
        c.run("module", "activate", {"id": "gauge"}, actor="t")

        def sv(action: str) -> Any:
            args = {"state": "all"} if action == "findings" else {}
            return c.run("module", "action", {"id": "supervisor", "action": action, "args": args}, actor="t")

        sv("run_now")
        assert "module:gauge:cannot_work" not in {f["key"] for f in sv("findings")["findings"]}
        c.manager._entry("gauge").instance.broken = "no input folder is set"
        sv("run_now")
        finding = next(f for f in sv("findings")["findings"] if f["key"] == "module:gauge:cannot_work")
        assert finding["severity"] == "high" and finding["state"] == "open"
        assert finding["message"] == "module gauge is running but cannot do its work: no input folder is set"
        inbox = c.run("module", "action", {"id": "inbox", "action": "list", "args": {}}, actor="t")["items"]
        assert any("module:gauge:cannot_work" in str(i) for i in inbox)
        assert c.manager._entry("gauge").status.value == "active"  # reported, never stopped
        c.manager._entry("gauge").instance.broken = ""
        sv("run_now")
        finding = next(f for f in sv("findings")["findings"] if f["key"] == "module:gauge:cannot_work")
        assert finding["state"] == "resolved"


def test_h6_wp5_v11_a_stopped_module_is_not_reported_as_unable_to_work(tmp_path: Path) -> None:
    root = tmp_path / "modules"
    _gauge(root)
    roots = [Path(BUILTIN_MODULES), root]
    with Core(data_dir=tmp_path / "data", trusted_roots=roots, module_roots=roots, hosting=True) as c:
        for cap in ("schedule", "core.read", "ui.panel"):
            c.run("module", "grant", {"id": "supervisor", "capability": cap}, actor="t")
        c.run("module", "activate", {"id": "supervisor"}, actor="t")
        c.run("module", "action", {"id": "supervisor", "action": "run_now", "args": {}}, actor="t")
        found = c.run("module", "action", {"id": "supervisor", "action": "findings", "args": {}}, actor="t")
        assert not [f for f in found["findings"] if f["key"].endswith(":cannot_work")]
