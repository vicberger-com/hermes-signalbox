"""H6 WP9a (ADR-0019): one change path for every surface. Every change is checked before it is applied; the
check's findings act by severity (info and warning apply, high needs "apply anyway" with a reason, critical is
refused everywhere); an apply consents to one check and is refused when what was checked has moved; the result
is verified, audited and can be undone where the core or the module knows how.

A module reviews changes to its own state through a declared read-only ``check {action, args}`` action that
answers a summary, findings and the undo steps; a module without one is applied as asked and says plainly that
it cannot be undone from Signalbox."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sy_testing import write_module

from hermes_signalbox.cli import main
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
            self.broken = False
        def activate(self, ctx):
            self.ctx = ctx
            ctx.register_action("set", self.set, params={"value": str})
            ctx.register_action("check", self.check, read_only=True, params={"action": str, "args": str})
        def set(self, value):
            self.value = value
            return {"value": value}
        def check(self, action, args):
            if self.broken:
                raise RuntimeError("the check broke")
            wanted = json.loads(args).get("value")
            return {
                "summary": f"value {self.value} becomes {wanted}",
                "findings": list(self.findings),
                "undo": [{"action": "set", "args": {"value": self.value}}],
            }
        def deactivate(self):
            self.ctx = None
        def health(self):
            return (self.ctx is not None, "ok")
"""

BARE = """
    class Mod:
        def __init__(self):
            self.ctx = None
            self.value = "a"
        def activate(self, ctx):
            self.ctx = ctx
            ctx.register_action("set", self.set, params={"value": str})
        def set(self, value):
            self.value = value
            return {"value": value}
        def deactivate(self):
            self.ctx = None
        def health(self):
            return (self.ctx is not None, "ok")
"""

SET_TOML = """
[actions.set]
meaning = "Set the value."
changes_state = true
args.value = { type = "string", meaning = "The new value.", required = true }
"""

CHECK_TOML = """
[actions.check]
meaning = "Review a change to this module before it is applied."
changes_state = false
model = true
args.action = { type = "string", meaning = "The action to review.", required = true }
args.args = { type = "string", meaning = "Its arguments, as JSON.", required = true }
"""

BUNDLED = [Path(BUILTIN_MODULES)]  # read at import, before the suite hides the bundled modules

CATALOG = {"resources": [
    {"id": "openrouter/m1:free", "kind": "model", "provider": "openrouter", "name": "m1",
     "cost_class": "free", "tags": ["tools"], "limits": {"context": 100000}},
]}  # fmt: skip


def _module(root: Path, module_id: str, code: str, toml: str, commands: list[str], **kw: Any) -> None:
    d = write_module(root, module_id, code, **kw)
    text = (d / "module.toml").read_text(encoding="utf-8")
    text = text.replace("[contributes]\n", f"[contributes]\ncommands = {json.dumps(commands)}\n")
    (d / "module.toml").write_text(text + toml, encoding="utf-8")


@pytest.fixture(autouse=True)
def _no_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SIGNALBOX_DATA_DIR", raising=False)


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    root = tmp_path / "modules"
    _module(root, "dial", DIAL, SET_TOML + CHECK_TOML, ["set", "check"])
    _module(root, "bare", BARE, SET_TOML, ["set"])
    write_module(root, "spender", request=("llm.paid", "process.spawn", "fs.read"))
    roots = [Path(BUILTIN_MODULES), root]
    with Core(data_dir=tmp_path / "data", trusted_roots=roots, module_roots=roots, hosting=True) as c:
        for mid in ("dial", "bare"):
            c.run("module", "activate", {"id": mid}, actor="t")
        yield c


def dial(core: Core) -> Any:
    return core.manager._entry("dial").instance


def set_value(core: Core, value: str, module_id: str = "dial", actor: str = "cli", **consent: Any) -> Any:
    params = {"id": module_id, "action": "set", "args": {"value": value}, **consent}
    return core.run("module", "action", params, actor=actor)


def finding(
    severity: str, code: str = "x", message: str = "Something to know.", fix: str = ""
) -> dict[str, str]:
    return {"severity": severity, "code": code, "message": message, "fix": fix}


def change_check(core: Core, op: str, args: dict[str, Any], actor: str = "dashboard") -> Any:
    return core.run("change", "check", {"op": op, "args": args}, actor=actor)


def applied_records(core: Core) -> list[dict[str, Any]]:
    """The changes made after the fixture: its own starts of dial and bare are changes too."""
    rows = core.run("audit", "tail", {"n": 200}, actor="cli")
    return [r for r in rows if r.get("action") == "change.applied" and r.get("actor") != "t"]


# --- the path ---------------------------------------------------------------------------------------------


def test_h6_wp9_a_change_with_nothing_above_a_warning_applies_and_says_what_was_checked(core: Core) -> None:
    out = set_value(core, "b")
    assert out["value"] == "b" and dial(core).value == "b"
    change = out["change"]
    assert change["applied"] is True and change["id"]
    assert change["summary"] == "value a becomes b"
    assert change["findings"] == [] and change["can_undo"] is True
    [record] = [r for r in applied_records(core) if r["module"] == "dial"]
    assert record["actor"] == "cli" and record["detail"]["op"] == "module action"
    assert record["detail"]["change"] == change["id"]


def test_h6_wp9_check_shows_the_findings_and_changes_nothing(core: Core) -> None:
    dial(core).findings = [finding("warning", "w1", "The value is unusual.", "Use a or b.")]
    checked = change_check(core, "module action", {"id": "dial", "action": "set", "args": {"value": "z"}})
    assert dial(core).value == "a"
    assert checked["check_id"] and checked["highest"] == "warning"
    assert checked["findings"] == [finding("warning", "w1", "The value is unusual.", "Use a or b.")]
    assert checked["next"] == "apply"  # the dashboard's Check button becomes Apply


def test_h6_wp9_a_warning_applies_and_reaches_the_inbox(core: Core) -> None:
    for cap in ("core.read", "ui.panel"):
        core.run("module", "grant", {"id": "inbox", "capability": cap}, actor="t")
    core.run("module", "activate", {"id": "inbox"}, actor="t")
    dial(core).findings = [finding("warning", "w1", "The value is unusual.", "Use a or b.")]
    out = set_value(core, "z")
    assert dial(core).value == "z" and out["change"]["highest"] == "warning"
    items = core.run("module", "action", {"id": "inbox", "action": "list", "args": {}}, actor="t")["items"]
    notice = next(i for i in items if i["title"] == "Change applied with a warning")
    assert "The value is unusual." in notice["detail"] and notice["module"] == "dial"


def test_h6_wp9_a_high_finding_stops_until_applied_anyway_with_a_reason(core: Core) -> None:
    dial(core).findings = [finding("high", "h1", "This can cost money.", "Set a budget first.")]
    with pytest.raises(SignalboxError, match=r"Not applied[\s\S]*This can cost money\.[\s\S]*apply-anyway"):
        set_value(core, "z")
    assert dial(core).value == "a"
    with pytest.raises(UsageError, match="reason"):
        set_value(core, "z", apply_anyway=True)
    out = set_value(core, "z", apply_anyway=True, reason="testing the budget path")
    assert dial(core).value == "z" and out["change"]["consent"] == "apply anyway"
    record = [r for r in applied_records(core) if r["module"] == "dial"][-1]
    assert record["detail"]["reason"] == "testing the budget path" and record["detail"]["highest"] == "high"


def test_h6_wp9_a_critical_finding_is_refused_on_every_surface(core: Core) -> None:
    dial(core).findings = [finding("critical", "c1", "This would turn the audit off.", "Leave it on.")]
    with pytest.raises(SignalboxError, match="This would turn the audit off"):
        set_value(core, "z", apply_anyway=True, reason="I insist on it")
    checked = change_check(core, "module action", {"id": "dial", "action": "set", "args": {"value": "z"}})
    assert checked["next"] == "none"
    with pytest.raises(SignalboxError, match="critical"):
        core.run("change", "apply", {"check_id": checked["check_id"], "apply_anyway": True,
                                     "reason": "I insist on it"}, actor="dashboard")  # fmt: skip
    assert dial(core).value == "a" and not [r for r in applied_records(core) if r["module"] == "dial"]


def test_h6_wp9_a_check_that_fails_counts_as_high_never_as_passed(core: Core) -> None:
    dial(core).broken = True
    checked = change_check(core, "module action", {"id": "dial", "action": "set", "args": {"value": "z"}})
    assert checked["highest"] == "high" and checked["next"] == "apply anyway"
    assert checked["findings"][0]["code"] == "check_failed"
    assert "could not check" in checked["findings"][0]["message"]


# --- consent is for one check -----------------------------------------------------------------------------


def test_h6_wp9_apply_consents_to_one_check_and_refuses_when_it_has_moved(core: Core) -> None:
    args = {"id": "dial", "action": "set", "args": {"value": "z"}}
    first = change_check(core, "module action", args)
    dial(core).value = "q"  # the state the check saw has moved
    with pytest.raises(SignalboxError, match="changed since it was checked"):
        core.run("change", "apply", {"check_id": first["check_id"]}, actor="dashboard")
    assert dial(core).value == "q"
    second = change_check(core, "module action", args)
    out = core.run("change", "apply", {"check_id": second["check_id"]}, actor="dashboard")
    assert dial(core).value == "z" and out["change"]["applied"] is True
    with pytest.raises(SignalboxError, match="no check"):
        core.run("change", "apply", {"check_id": second["check_id"]}, actor="dashboard")  # used once
    with pytest.raises(SignalboxError, match="no check"):
        core.run("change", "apply", {"check_id": "0" * 16}, actor="dashboard")


# --- undo -------------------------------------------------------------------------------------------------


def test_h6_wp9_undo_restores_the_state_before_the_change_once(core: Core) -> None:
    changed = set_value(core, "b")["change"]
    undone = core.run("change", "undo", {"id": changed["id"]}, actor="cli")
    assert dial(core).value == "a"
    assert undone["change"]["applied"] is True and undone["change"]["undoes"] == changed["id"]
    with pytest.raises(SignalboxError, match="already undone"):
        core.run("change", "undo", {"id": changed["id"]}, actor="cli")


def test_h6_wp9_a_module_without_a_check_is_applied_and_says_it_cannot_be_undone(core: Core) -> None:
    out = set_value(core, "b", module_id="bare")
    assert core.manager._entry("bare").instance.value == "b"
    assert out["change"]["can_undo"] is False
    assert [f["code"] for f in out["change"]["findings"]] == ["unchecked"]
    assert out["change"]["findings"][0]["severity"] == "info"
    assert "cannot be undone from Signalbox" in out["change"]["findings"][0]["message"]
    with pytest.raises(SignalboxError, match="cannot be undone"):
        core.run("change", "undo", {"id": out["change"]["id"]}, actor="cli")


def test_h6_wp9_core_changes_can_be_undone(core: Core) -> None:
    granted = core.run("module", "grant", {"id": "spender", "capability": "fs.read"}, actor="cli")["change"]
    moded = core.run("module", "mode", {"id": "spender", "mode": "disabled"}, actor="cli")["change"]
    core.run("change", "undo", {"id": moded["id"]}, actor="cli")
    assert core.manager.info("spender").mode == "manual"
    core.run("change", "undo", {"id": granted["id"]}, actor="cli")
    assert "fs.read" not in core.policy.granted("spender")


# --- who may change ---------------------------------------------------------------------------------------


def test_h6_wp9_the_model_cannot_check_apply_or_undo_a_change(core: Core) -> None:
    with pytest.raises(SignalboxError, match="not read-only"):
        set_value(core, "z", actor="hermes")
    for verb in ("check", "apply", "undo"):
        with pytest.raises(CapabilityDenied):
            core.run("change", verb, {}, actor="hermes")
    with pytest.raises(CapabilityDenied):  # the model cannot give consent either
        core.run(
            "module", "activate", {"id": "dial", "apply_anyway": True, "reason": "because"}, actor="hermes"
        )
    assert dial(core).value == "a"


# --- core checks ------------------------------------------------------------------------------------------


def test_h6_wp9_a_grant_says_what_it_allows_and_warns_on_the_wide_ones(core: Core) -> None:
    plain = core.run("module", "grant", {"id": "spender", "capability": "fs.read"}, actor="cli")["change"]
    assert [f["severity"] for f in plain["findings"]] == ["info"]
    assert "read files" in plain["findings"][0]["message"]
    spawn = core.run("module", "grant", {"id": "spender", "capability": "process.spawn"}, actor="cli")[
        "change"
    ]
    assert spawn["highest"] == "warning" and "any program" in spawn["findings"][-1]["message"]
    paid = core.run("module", "grant", {"id": "spender", "capability": "llm.paid"}, actor="cli")["change"]
    assert paid["highest"] == "warning" and "cost money" in paid["findings"][-1]["message"]
    unrequested = change_check(core, "module grant", {"id": "dial", "capability": "net.outbound"})
    assert unrequested["highest"] == "critical" and unrequested["next"] == "none"
    assert "not requested in the manifest" in unrequested["findings"][0]["message"]


def test_h6_wp9_core_checks_revoke_stop_and_remove(core: Core) -> None:
    for cap in ("core.read", "ui.panel"):
        core.run("module", "grant", {"id": "inbox", "capability": cap}, actor="t")
    core.run("module", "activate", {"id": "inbox"}, actor="t")
    revoke = change_check(core, "module revoke", {"id": "inbox", "capability": "core.read"})
    assert revoke["highest"] == "info" and "stops" in revoke["findings"][0]["message"]
    stop = change_check(core, "module deactivate", {"id": "inbox"})
    assert any("Notices raised while it is stopped are lost" in f["message"] for f in stop["findings"])
    remove = change_check(core, "module remove", {"id": "bare"})
    assert remove["highest"] == "warning" and "cannot be undone" in remove["findings"][0]["message"]
    kept = change_check(core, "module remove", {"id": "bare", "keep_data": True})
    assert kept["highest"] in ("info", "none")


def test_h6_wp9_verify_reports_a_module_the_change_left_unable_to_work(tmp_path: Path) -> None:
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps(CATALOG), encoding="utf-8")
    data = tmp_path / "data"
    data.mkdir()  # W-6: the provider named, as no main request comes first
    (data / "config.toml").write_text('[modules.router]\nproviders = ["openrouter"]\n', encoding="utf-8")
    with Core(data_dir=data, trusted_roots=BUNDLED, module_roots=BUNDLED, hosting=True) as c:
        _routed_registry(c, catalog)
        # the router declares that it needs resources (WP9b-3), so stopping it needs apply anyway
        out = c.run(
            "module",
            "deactivate",
            {"id": "resources", "apply_anyway": True, "reason": "testing the router without it"},
            actor="cli",
        )
        verify = [f for f in out["change"]["findings"] if f["code"] == "cannot_work"]
        assert verify and verify[0]["severity"] == "warning"
        assert "router" in verify[0]["message"] and "resources module is not running" in verify[0]["message"]


# --- the resources module checks its own changes ------------------------------------------------------------


def _res(core: Core, action: str, **args: Any) -> Any:
    return core.run("module", "action", {"id": "resources", "action": action, "args": args}, actor="cli")


def _routed_registry(c: Core, catalog: Path) -> None:
    for cap in ("fs.read", "ui.panel"):
        c.run("module", "grant", {"id": "resources", "capability": cap}, actor="t")
    c.run("module", "activate", {"id": "resources"}, actor="t")
    _res(c, "import_apply", import_id=_res(c, "import_file", path=str(catalog))["import_id"])
    _res(c, "pool_create", name="main-free")
    _res(c, "set_state", id="openrouter/m1:free", state="auto")
    _res(c, "pool_add", pool="main-free", id="openrouter/m1:free", priority=10)
    _res(c, "bind", consumer="main", pool="main-free")
    for cap in ("hermes.hooks", "llm.free", "ui.panel"):
        c.run("module", "grant", {"id": "router", "capability": cap}, actor="t")
    c.run("module", "activate", {"id": "router"}, actor="t")


def test_h6_wp9_resources_warns_when_a_bound_pool_has_no_model_switched_on(tmp_path: Path) -> None:
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps(CATALOG), encoding="utf-8")
    data = tmp_path / "data"
    with Core(data_dir=data, trusted_roots=BUNDLED, module_roots=BUNDLED, hosting=True) as c:
        for cap in ("fs.read", "ui.panel"):
            c.run("module", "grant", {"id": "resources", "capability": cap}, actor="t")
        c.run("module", "activate", {"id": "resources"}, actor="t")
        imported = _res(c, "import_apply", import_id=_res(c, "import_file", path=str(catalog))["import_id"])
        assert imported["change"]["can_undo"] is False
        assert "cannot be undone" in imported["change"]["findings"][0]["message"]
        _res(c, "pool_create", name="main-free")
        _res(c, "pool_add", pool="main-free", id="openrouter/m1:free", priority=10)
        bound = _res(c, "bind", consumer="main", pool="main-free")["change"]
        assert bound["highest"] == "warning"
        assert [f["code"] for f in bound["findings"]] == ["pool_empty"]
        assert "main-free has no model switched on" in bound["findings"][0]["message"]
        _res(c, "set_state", id="openrouter/m1:free", state="auto")
        off = change_check(
            c,
            "module action",
            {
                "id": "resources",
                "action": "set_state",
                "args": {"id": "openrouter/m1:free", "state": "disabled"},
            },
        )
        assert [f["code"] for f in off["findings"]] == ["pool_empty"]
        c.run("change", "undo", {"id": bound["id"]}, actor="cli")
        assert _res(c, "resolve", consumer="main")["pool"] is None  # unbound again, as before the bind


# --- what a person reads ----------------------------------------------------------------------------------


def test_h6_wp9_the_typed_result_says_what_the_check_found_and_how_to_undo(core: Core) -> None:
    dial(core).findings = [finding("warning", "w1", "The value is unusual.", "Use a or b.")]
    out = set_value(core, "z")
    text = render("module", "action", out, style=TEXT)
    assert "Checked: 1 warning." in text
    assert "The value is unusual. Use a or b." in text
    assert f"change undo {out['change']['id']}" in text


def test_h6_wp9_the_command_line_takes_apply_anyway_and_a_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("SIGNALBOX_DATA_DIR", raising=False)
    data = tmp_path / "cli"
    write_module(data / "modules", "spender", isolation="subprocess", request=("llm.paid",))
    base = ["--data-dir", str(data), "module", "grant", "spender", "--capability", "llm.paid"]
    assert main([*base, "--apply-anyway", "--reason", "testing paid"]) == 0
    assert "cost money" in capsys.readouterr().out


def test_h6_wp9_a_refused_change_keeps_its_exit_code_and_audit_record(core: Core) -> None:
    # a grant the manifest does not ask for stays a policy refusal (exit 3, API 403), audited as before
    with pytest.raises(CapabilityDenied, match=r"net\.outbound is not requested in the manifest"):
        core.run("module", "grant", {"id": "dial", "capability": "net.outbound"}, actor="cli")
    rows = core.run("audit", "tail", {"n": 50}, actor="cli")
    assert [r["action"] for r in rows if r.get("module") == "dial"][-1] == "policy.grant_refused"
    # a module's own critical finding is refused the same way and recorded as change.refused
    dial(core).findings = [finding("critical", "c1", "This would turn the audit off.")]
    with pytest.raises(CapabilityDenied):
        set_value(core, "z")
    rows = core.run("audit", "tail", {"n": 50}, actor="cli")
    assert [r for r in rows if r.get("action") == "change.refused"][-1]["detail"]["findings"] == "c1"
    with pytest.raises(UsageError, match="unknown module"):
        change_check(core, "module grant", {"id": "ghost", "capability": "ui.panel"})
