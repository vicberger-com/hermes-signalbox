"""H6 WP9b-2 (ADR-0019): configuration sessions and the security recap. A run of changes is one configuration
session: it starts with the first change and ends with "Finish and review" (``change finish``) or after 30
minutes without a change. Its recap says, for someone who does not remember each step, every change with when,
from where and by whom; what it did to security (grants, paid models, modules running) as a before and after;
every finding and every "apply anyway" with its reason; and how to undo each change or the whole session. A
session that widened what a module may do, or used "apply anyway", raises an Inbox notice pointing at it."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sy_testing import write_module

from hermes_signalbox import changes
from hermes_signalbox.core import BUILTIN_MODULES, Core
from hermes_signalbox.errors import CapabilityDenied, SignalboxError, UsageError
from hermes_signalbox.present import TEXT, render

DIAL = """
    import json

    class Mod:
        def __init__(self):
            self.ctx = None
            self.value = "a"
            self.findings = []
        def activate(self, ctx):
            self.ctx = ctx
            ctx.register_action("set", self.set, params={"value": str})
            ctx.register_action("check", self.check, read_only=True, params={"action": str, "args": str})
        def set(self, value):
            self.value = value
            return {"value": value}
        def check(self, action, args):
            wanted = json.loads(args).get("value")
            return {
                "summary": f"Set the value from {self.value} to {wanted}.",
                "findings": list(self.findings),
                "undo": [{"action": "set", "args": {"value": self.value}}],
            }
        def deactivate(self):
            self.ctx = None
        def health(self):
            return (self.ctx is not None, "ok")
"""

TOML = """
[actions.set]
meaning = "Set the value."
changes_state = true
args.value = { type = "string", meaning = "The new value.", required = true }

[actions.check]
meaning = "Review a change to this module before it is applied."
changes_state = false
model = true
args.action = { type = "string", meaning = "The action to review.", required = true }
args.args = { type = "string", meaning = "Its arguments, as JSON.", required = true }
"""


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def _no_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SIGNALBOX_DATA_DIR", raising=False)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    c = Clock()
    monkeypatch.setattr(changes, "_clock", c)
    return c


@pytest.fixture
def core(tmp_path: Path, clock: Clock) -> Iterator[Core]:
    root = tmp_path / "modules"
    d = write_module(root, "dial", DIAL)
    text = (d / "module.toml").read_text(encoding="utf-8")
    text = text.replace("[contributes]\n", f"[contributes]\ncommands = {json.dumps(['set', 'check'])}\n")
    (d / "module.toml").write_text(text + TOML, encoding="utf-8")
    write_module(root, "spender", request=("llm.paid", "fs.read"))
    roots = [Path(BUILTIN_MODULES), root]
    with Core(data_dir=tmp_path / "data", trusted_roots=roots, module_roots=roots, hosting=True) as c:
        for cap in ("core.read", "ui.panel"):
            c.run("module", "grant", {"id": "inbox", "capability": cap}, actor="t")
        for mid in ("inbox", "dial"):
            c.run("module", "activate", {"id": mid}, actor="t")
        c.run("change", "finish", {}, actor="t")  # the setup is a session of its own
        clock.now += 60
        yield c


def dial(core: Core) -> Any:
    return core.manager._entry("dial").instance


def set_value(core: Core, value: str, actor: str = "cli", **consent: Any) -> Any:
    params = {"id": "dial", "action": "set", "args": {"value": value}, **consent}
    return core.run("module", "action", params, actor=actor)["change"]


def grant(core: Core, cap: str, actor: str = "cli") -> Any:
    return core.run("module", "grant", {"id": "spender", "capability": cap}, actor=actor)["change"]


def notices(core: Core, title: str, about: str = "spender") -> list[dict[str, Any]]:
    """The notices with ``title`` that mention ``about``; the fixture's own session widened the inbox's
    grants."""
    items = core.run("module", "action", {"id": "inbox", "action": "list", "args": {}}, actor="t")["items"]
    return [i for i in items if i["title"] == title and about in i["detail"]]


WIDENED = "Configuration session widened what modules may do"
ANYWAY = "Configuration session used apply anyway"


# --- what a session is ------------------------------------------------------------------------------------


def test_h6_wp9b2_changes_in_a_row_are_one_session_and_the_recap_lists_each(core: Core, clock: Clock) -> None:
    first = set_value(core, "b", actor="dashboard")
    clock.now += 600
    second = set_value(core, "c", actor="cli")
    listed = core.run("change", "list", {}, actor="cli")["changes"]
    assert [c["id"] for c in listed[:2]] == [second["id"], first["id"]]  # newest first
    assert listed[0]["session"] == listed[1]["session"]
    recap = core.run("change", "recap", {}, actor="cli")
    assert recap["open"] is True and recap["session"] == listed[0]["session"]
    assert [(c["id"], c["actor"]) for c in recap["changes"]] == [
        (first["id"], "dashboard"),
        (second["id"], "cli"),
    ]
    assert recap["changes"][0]["summary"] == "Set the value from a to b."
    assert recap["changes"][0]["at"] == clock.now - 600


def test_h6_wp9b2_thirty_minutes_without_a_change_ends_the_session(core: Core, clock: Clock) -> None:
    first = set_value(core, "b")
    clock.now += changes.SESSION_IDLE_S + 1
    second = set_value(core, "c")
    listed = {c["id"]: c["session"] for c in core.run("change", "list", {}, actor="cli")["changes"]}
    assert listed[first["id"]] != listed[second["id"]]
    ended = core.run("change", "recap", {"session": listed[first["id"]]}, actor="cli")
    assert ended["open"] is False and ended["ended_by"] == "idle"
    assert [c["id"] for c in ended["changes"]] == [first["id"]]


def test_h6_wp9b2_an_idle_session_is_closed_by_the_clock_without_a_new_change(
    core: Core, clock: Clock
) -> None:
    set_value(core, "b")
    grant(core, "fs.read")
    clock.now += changes.SESSION_IDLE_S + 1
    core.tick()
    assert notices(core, WIDENED), "the recap of a widening session is raised when the session ends by itself"
    with pytest.raises(UsageError, match="no configuration session is open"):
        core.run("change", "finish", {}, actor="cli")


def test_h6_wp9b2_finish_closes_the_session_once(core: Core) -> None:
    set_value(core, "b")
    recap = core.run("change", "finish", {}, actor="cli")
    assert recap["open"] is False and recap["ended_by"] == "finish"
    with pytest.raises(UsageError, match="no configuration session is open"):
        core.run("change", "finish", {}, actor="cli")
    assert core.run("change", "recap", {}, actor="cli")["session"] == recap["session"]  # the latest one


def test_h6_wp9b2_an_action_declared_as_not_changing_state_is_no_change(core: Core) -> None:
    """The Inbox's ``list`` is operator only (``read_only=False``) but declares ``changes_state = false``:
    reading the Inbox must not be recorded as a change, or every look at it would open a session."""
    before = len(core.run("change", "list", {}, actor="cli")["changes"])
    notices(core, WIDENED)
    assert len(core.run("change", "list", {}, actor="cli")["changes"]) == before
    with pytest.raises(UsageError, match="no configuration session is open"):
        core.run("change", "finish", {}, actor="cli")


# --- what the recap says about security -------------------------------------------------------------------


def test_h6_wp9b2_a_session_that_widens_a_grant_says_so_and_raises_a_notice(core: Core) -> None:
    grant(core, "llm.paid")
    recap = core.run("change", "finish", {}, actor="cli")
    assert "llm.paid" not in recap["before"]["modules"]["spender"]["granted"]
    assert "llm.paid" in recap["after"]["modules"]["spender"]["granted"]
    assert any("spender can now" in line and "llm.paid" in line for line in recap["security"]["widened"])
    assert recap["security"]["narrowed"] == []
    [notice] = notices(core, WIDENED)
    assert "spender can now" in notice["detail"] and recap["session"] in notice["detail"]


def test_h6_wp9b2_a_session_that_only_narrows_raises_no_notice(core: Core, clock: Clock) -> None:
    grant(core, "fs.read")
    core.run("change", "finish", {}, actor="cli")
    clock.now += 60
    before = len(notices(core, WIDENED))
    core.run("module", "revoke", {"id": "spender", "capability": "fs.read"}, actor="cli")
    recap = core.run("change", "finish", {}, actor="cli")
    assert any("spender can no longer" in line for line in recap["security"]["narrowed"])
    assert recap["security"]["widened"] == []
    assert len(notices(core, WIDENED)) == before


def test_h6_wp9b2_apply_anyway_is_in_the_recap_with_its_reason_and_raises_a_notice(core: Core) -> None:
    dial(core).findings = [{"severity": "high", "code": "h1", "message": "This can cost money.", "fix": ""}]
    set_value(core, "z", apply_anyway=True, reason="testing the budget path")
    dial(core).findings = []
    recap = core.run("change", "finish", {}, actor="cli")
    assert recap["applied_anyway"] == [
        {"change": recap["changes"][0]["id"], "summary": "Set the value from a to z.",
         "reason": "testing the budget path"},
    ]  # fmt: skip
    assert recap["findings"] == {"high": 1}
    [_notice] = notices(core, ANYWAY, about="testing the budget path")


def test_h6_wp9b2_modules_started_or_stopped_are_in_the_before_and_after(core: Core) -> None:
    core.run("module", "deactivate", {"id": "dial"}, actor="cli")
    recap = core.run("change", "finish", {}, actor="cli")
    assert recap["before"]["modules"]["dial"]["status"] == "active"
    assert recap["after"]["modules"]["dial"]["status"] != "active"
    assert any(line.startswith("dial stopped") for line in recap["security"]["running"])


# --- undo -------------------------------------------------------------------------------------------------


def test_h6_wp9b2_the_whole_session_is_undone_newest_first(core: Core) -> None:
    set_value(core, "b")
    set_value(core, "c")
    grant(core, "fs.read")
    recap = core.run("change", "finish", {}, actor="cli")
    assert recap["undo"]["session"] == f"change undo_session {recap['session']}"
    assert list(recap["undo"]["each"]) == [f"change undo {c['id']}" for c in recap["changes"]]
    out = core.run("change", "undo_session", {"id": recap["session"]}, actor="cli")
    assert dial(core).value == "a" and "fs.read" not in core.policy.granted("spender")
    assert len(out["undone"]) == 3
    with pytest.raises(SignalboxError, match="nothing left to undo"):
        core.run("change", "undo_session", {"id": recap["session"]}, actor="cli")


def test_h6_wp9b2_a_session_with_a_change_that_cannot_be_undone_is_left_as_it_is(
    core: Core, tmp_path: Path
) -> None:
    set_value(core, "b")
    core.run("module", "remove", {"id": "spender"}, actor="cli")  # removing a module cannot be undone
    recap = core.run("change", "finish", {}, actor="cli")
    with pytest.raises(SignalboxError, match=r"cannot be undone[\s\S]*Remove spender"):
        core.run("change", "undo_session", {"id": recap["session"]}, actor="cli")
    assert dial(core).value == "b", "nothing is undone when one change cannot be"


# --- other periods, surfaces and who may ask --------------------------------------------------------------


def test_h6_wp9b2_a_recap_can_be_opened_for_any_period(core: Core, clock: Clock) -> None:
    start = clock.now
    set_value(core, "b")
    core.run("change", "finish", {}, actor="cli")
    clock.now += 3600
    set_value(core, "c")
    since = core.run("change", "recap", {"since": int(start)}, actor="cli")
    assert [c["summary"] for c in since["changes"]] == [
        "Set the value from a to b.",
        "Set the value from b to c.",
    ]
    assert since["session"] == "" and since["since"] == int(start)


def test_h6_wp9b2_the_model_cannot_read_finish_or_undo_sessions(core: Core) -> None:
    for verb in ("list", "recap", "finish", "undo_session"):
        with pytest.raises(CapabilityDenied):
            core.run("change", verb, {}, actor="hermes")


def test_h6_wp9b2_the_changes_report_keeps_the_recaps(core: Core) -> None:
    grant(core, "fs.read")
    recap = core.run("change", "finish", {}, actor="cli")
    report = core.run("report", "show", {"kind": "changes"}, actor="cli")
    assert report["sessions"][0]["session"] == recap["session"]
    assert report["sessions"][0]["widened"] == len(recap["security"]["widened"])


def test_h6_wp9b2_the_typed_recap_reads_as_sentences(core: Core) -> None:
    grant(core, "fs.read")
    recap = core.run("change", "finish", {}, actor="cli")
    text = render("change", "finish", recap, style=TEXT)
    assert "Configuration session" in text and "spender can now" in text
    assert f"change undo_session {recap['session']}" in text
