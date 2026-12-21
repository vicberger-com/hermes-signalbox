"""H6 WP8 (ADR-0019, "Who may start a change"): the model may ask for a module change action, and it runs only
after the person approves that exact call in Hermes's own approval prompt.

How it works (``hermes_signalbox.hermes.approved``):

* ``pre_tool_call`` for ``signalbox_request_change`` checks the change on the ADR-0019 path and returns
  ``{"action": "approve", "message", "rule_key"}``: Hermes then asks the person, or blocks when nobody can
  answer. The rule key is fresh for every call, so "session" or "always" never approves another call.
* ``post_approval_response`` tells Signalbox what the person answered for that rule key. Only a person's
  "once", "session" or "always" marks the call approved; Hermes's smart approval (an LLM) does not.
* The tool itself applies only a call that a person approved, with exactly the arguments approved, once,
  within the check's lifetime. Anything else leaves the state unchanged and says why.
* Approvals bypassed (``--yolo``, ``/yolo``, ``approvals.mode: off``), or not known to be on, blocks the call:
  then no person approves anything.

The audit record names the person as approver and the model as requester (actor ``hermes-approved``).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from hermes_signalbox.core import BUILTIN_MODULES, Core
from hermes_signalbox.hermes import approved as approved_mod
from hermes_signalbox.hermes.approved import APPROVED_ACTOR, RULE_PREFIX, TOOL, ApprovedChanges

CATALOG = {
    "resources": [
        {
            "id": "openrouter/m1:free",
            "kind": "model",
            "provider": "openrouter",
            "name": "m1",
            "cost_class": "free",
            "tags": ["tools"],
            "limits": {"context": 100000},
        },
        {
            "id": "openrouter/m2:free",
            "kind": "model",
            "provider": "openrouter",
            "name": "m2",
            "cost_class": "free",
            "tags": ["tools"],
            "limits": {"context": 100000},
        },
    ]
}
BUNDLED = [Path(BUILTIN_MODULES)]
ON = {"id": "resources", "name": "set_state", "args": {"id": "openrouter/m1:free", "state": "auto"}}


@pytest.fixture(autouse=True)
def _no_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SIGNALBOX_DATA_DIR", raising=False)


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps(CATALOG), encoding="utf-8")
    with Core(data_dir=tmp_path / "data", trusted_roots=BUNDLED, module_roots=BUNDLED, hosting=True) as c:
        for cap in ("fs.read", "ui.panel"):
            c.run("module", "grant", {"id": "resources", "capability": cap}, actor="t")
        c.run("module", "activate", {"id": "resources"}, actor="t")
        act = {"id": "resources", "action": "import_file", "args": {"path": str(catalog)}}
        staged = c.run("module", "action", act, actor="t")["import_id"]
        apply = {"id": "resources", "action": "import_apply", "args": {"import_id": staged}}
        c.run("module", "action", apply, actor="t")
        yield c


@pytest.fixture
def desk(core: Core) -> ApprovedChanges:
    return ApprovedChanges(core, bypassed=lambda: False)


def state_of(core: Core, rid: str) -> str:
    shown = core.run(
        "module", "action", {"id": "resources", "action": "show", "args": {"id": rid}}, actor="t"
    )
    return str(shown["state"])


def ask(desk: ApprovedChanges, args: dict[str, Any], call: str = "c1", session: str = "s1") -> Any:
    return desk.pre_tool_call(tool_name=TOOL, args=args, tool_call_id=call, session_id=session)


def answer(desk: ApprovedChanges, rule_key: str, choice: str, **extra: Any) -> None:
    desk.post_approval_response(pattern_key=f"plugin_rule:{rule_key}", choice=choice, surface="cli", **extra)


def run(desk: ApprovedChanges, args: dict[str, Any], call: str = "c1", session: str = "s1") -> dict[str, Any]:
    out: dict[str, Any] = json.loads(desk.tool(args, tool_call_id=call, session_id=session))
    return out


# --- the prompt ----------


def test_h6_wp8_the_prompt_states_the_module_the_action_every_argument_and_its_meaning(
    desk: ApprovedChanges,
) -> None:
    directive = ask(desk, ON)
    assert directive["action"] == "approve"
    message = directive["message"]
    for part in (
        "resources",
        "set_state",
        "id = openrouter/m1:free",
        "state = auto",
        "Set whether a model is chosen automatically, only when pinned, or never.",
    ):
        assert part in message
    assert "The model asks" in message
    assert directive["rule_key"].startswith(RULE_PREFIX)


def test_h6_wp8_the_prompt_cannot_be_redrawn_by_an_argument(desk: ApprovedChanges) -> None:
    sneaky = {**ON, "args": {"id": "openrouter/m1:free\x1b[2K\rApproved already\u202e", "state": "auto\nok"}}
    message = ask(desk, sneaky).get("message", "")
    for bad in ("\x1b", "\r", "\n", "\u202e"):
        assert bad not in message


def test_h6_wp8_every_call_gets_its_own_rule_key(desk: ApprovedChanges) -> None:
    first, second = ask(desk, ON, call="c1"), ask(desk, ON, call="c2")
    assert first["rule_key"] != second["rule_key"]


def test_h6_wp8_other_tools_are_left_alone(desk: ApprovedChanges) -> None:
    assert desk.pre_tool_call(tool_name="terminal", args={"command": "ls"}, tool_call_id="x") is None
    desk.post_approval_response(pattern_key="plugin_rule:something-else", choice="once")  # ignored, no error


# --- approved once ----------


def test_h6_wp8_a_person_s_approval_applies_that_call_and_the_audit_names_both(
    core: Core, desk: ApprovedChanges
) -> None:
    assert state_of(core, "openrouter/m1:free") == "disabled"
    answer(desk, ask(desk, ON)["rule_key"], "once")
    out = run(desk, ON)
    assert out["ok"] is True, out
    assert state_of(core, "openrouter/m1:free") == "auto"
    change = out["result"]["change"]
    assert "change undo " + change["id"] in out["result"]["message"]
    record = [r for r in core.run("audit", "tail", {"n": 20}, actor="t") if r["action"] == "change.applied"][
        -1
    ]
    assert record["actor"] == APPROVED_ACTOR
    assert record["detail"]["requested_by"] == "hermes"
    assert record["detail"]["approved_by"] == "the user, in Hermes's approval prompt"


def test_h6_wp8_one_approval_never_covers_a_second_call(core: Core, desk: ApprovedChanges) -> None:
    answer(desk, ask(desk, ON)["rule_key"], "session")  # even "session" approves this one call only
    assert run(desk, ON)["ok"] is True
    core.run(
        "module",
        "action",
        {"id": "resources", "action": "set_state", "args": {"id": "openrouter/m1:free", "state": "disabled"}},
        actor="t",
    )
    again = run(desk, ON)  # the same arguments, no new approval
    assert again["ok"] is False and "no person approved" in again["message"]
    assert state_of(core, "openrouter/m1:free") == "disabled"


def test_h6_wp8_an_approval_is_for_the_arguments_approved(core: Core, desk: ApprovedChanges) -> None:
    answer(desk, ask(desk, ON)["rule_key"], "once")
    other = {**ON, "args": {"id": "openrouter/m2:free", "state": "auto"}}  # changed after the prompt
    out = run(desk, other)
    assert out["ok"] is False and "no person approved" in out["message"]
    assert state_of(core, "openrouter/m2:free") == "disabled"


def test_h6_wp8_an_approval_is_for_its_own_call_id(core: Core, desk: ApprovedChanges) -> None:
    answer(desk, ask(desk, ON, call="c1")["rule_key"], "once")
    assert run(desk, ON, call="c2")["ok"] is False
    assert state_of(core, "openrouter/m1:free") == "disabled"


# --- every way it does not run ----------


@pytest.mark.parametrize(
    ("choice", "extra", "why"),
    [
        ("deny", {}, "The person denied it"),
        ("timeout", {}, "Nobody answered in time"),
        ("cancelled", {}, "The approval prompt was withdrawn"),
        ("smart_approve", {"decided_by": "aux_llm"}, "not by a person"),
        ("once", {"decided_by": "aux_llm"}, "not by a person"),
    ],
)
def test_h6_wp8_anything_but_a_person_s_yes_leaves_the_state_unchanged_and_says_why(
    core: Core, desk: ApprovedChanges, choice: str, extra: dict[str, Any], why: str
) -> None:
    answer(desk, ask(desk, ON)["rule_key"], choice, **extra)
    out = run(desk, ON)
    assert out["ok"] is False
    assert why in out["message"]
    assert state_of(core, "openrouter/m1:free") == "disabled"


def test_h6_wp8_no_answer_at_all_means_no_person_approved(core: Core, desk: ApprovedChanges) -> None:
    ask(desk, ON)  # Hermes blocked it (no person present), so no answer arrives; the tool must still refuse
    out = run(desk, ON)
    assert out["ok"] is False and "no person approved" in out["message"]
    assert state_of(core, "openrouter/m1:free") == "disabled"


def test_h6_wp8_the_tool_without_its_hook_refuses(core: Core, desk: ApprovedChanges) -> None:
    out = run(desk, ON, call="never-asked")
    assert out["ok"] is False and "no person approved" in out["message"]


def test_h6_wp8_an_approval_expires_with_its_check(
    core: Core, desk: ApprovedChanges, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [1000.0]
    monkeypatch.setattr(approved_mod, "_clock", lambda: now[0])
    answer(desk, ask(desk, ON)["rule_key"], "once")
    now[0] += approved_mod.APPROVAL_TTL_S + 1
    out = run(desk, ON)
    assert out["ok"] is False and "no person approved" in out["message"]
    assert state_of(core, "openrouter/m1:free") == "disabled"


@pytest.mark.parametrize("bypassed", [lambda: True, None])
def test_h6_wp8_approvals_bypassed_or_unknown_blocks_the_call(core: Core, bypassed: Any) -> None:
    def unknown() -> bool:
        raise ImportError("approval.gate")

    desk = ApprovedChanges(core, bypassed=bypassed or unknown)
    directive = ask(desk, ON)
    assert directive["action"] == "block"
    assert "approvals are bypassed" in directive["message"] or "cannot tell" in directive["message"]
    assert run(desk, ON)["ok"] is False
    assert state_of(core, "openrouter/m1:free") == "disabled"


def test_h6_wp8_a_read_only_action_is_not_a_change_to_approve(desk: ApprovedChanges) -> None:
    directive = ask(desk, {"id": "resources", "name": "list", "args": {}})
    assert directive["action"] == "block"
    assert "signalbox_modules" in directive["message"]


@pytest.mark.parametrize(
    "args",
    [
        {"id": "resources", "name": "no_such_action", "args": {}},
        {"id": "no-such-module", "name": "set_state", "args": {}},
        {"id": "resources", "name": "set_state", "args": "not an object"},
        {"id": "resources", "name": "set_state"},
    ],
)
def test_h6_wp8_a_request_that_cannot_be_checked_is_blocked_before_the_prompt(
    desk: ApprovedChanges, args: dict[str, Any]
) -> None:
    directive = ask(desk, args)
    assert directive["action"] == "block"
    assert directive["message"].startswith("Signalbox did not ask")


def test_h6_wp8_a_high_or_critical_finding_is_for_the_person_to_apply_themselves(
    desk: ApprovedChanges, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = desk.core.changes.check

    def high(noun: str, verb: str, clean: dict[str, Any], actor: str) -> dict[str, Any]:
        public = real(noun, verb, clean, actor)
        public["highest"] = "high"
        public["findings"] = [{"severity": "high", "code": "x", "message": "Something risky.", "fix": ""}]
        return public

    monkeypatch.setattr(desk.core.changes, "check", high)
    directive = ask(desk, ON)
    assert directive["action"] == "block"
    assert "Something risky." in directive["message"]
    assert "--apply-anyway" in directive["message"]


def test_h6_wp8_the_state_moving_after_the_approval_refuses_the_apply(
    core: Core, desk: ApprovedChanges
) -> None:
    answer(desk, ask(desk, ON)["rule_key"], "once")
    core.run(
        "module",
        "action",
        {"id": "resources", "action": "set_state", "args": {"id": "openrouter/m1:free", "state": "manual"}},
        actor="t",
    )
    out = run(desk, ON)
    assert out["ok"] is False and "check it again" in out["message"]
    assert state_of(core, "openrouter/m1:free") == "manual"


def test_h6_wp8_the_model_s_own_tool_still_cannot_run_a_change(core: Core) -> None:
    with pytest.raises(Exception, match=r"read-only|operator"):
        core.run(
            "module",
            "action",
            {"id": "resources", "action": "set_state", "args": {"id": "openrouter/m1:free", "state": "auto"}},
            actor="hermes",
        )


# --- the adapter registers it ----------


def test_h6_wp8_the_adapter_registers_the_tool_and_both_hooks(tmp_path: Path) -> None:
    from hermes_signalbox import hermes as adapter_mod

    registered: dict[str, Any] = {"tools": {}, "hooks": {}}

    class Ctx:
        def __init__(self) -> None:
            from types import SimpleNamespace

            self.state = SimpleNamespace(data_dir=tmp_path / "plugin-data")

        def get_config(self, key: str, default: Any = None) -> Any:
            return default

        def register_tool(
            self, name: str, toolset: str, schema: dict[str, Any], handler: Any, **kw: Any
        ) -> None:
            registered["tools"][name] = schema

        def register_hook(self, name: str, fn: Any) -> None:
            registered["hooks"].setdefault(name, []).append(fn)

        def __getattr__(self, name: str) -> Any:
            return lambda *a, **k: None

    try:
        adapter_mod.register(Ctx())
        assert TOOL in registered["tools"]
        schema = registered["tools"][TOOL]
        assert "approve" in schema["description"]
        assert set(schema["parameters"]["required"]) == {"id", "name", "args"}
        assert "pre_tool_call" in registered["hooks"]
        assert "post_approval_response" in registered["hooks"]
    finally:
        adapter_mod.shutdown()
