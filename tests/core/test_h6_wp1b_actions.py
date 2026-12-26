"""H6 WP1, second half (ADR-0017): a module declares each action it offers: what it does, its arguments,
whether it changes state and whether the Hermes model may run it. A registration that does not match its
declaration is refused, so the declaration cannot drift from the code."""

from __future__ import annotations

import contextlib
import json
import tomllib
from pathlib import Path
from typing import Any

import pytest
from sy_testing import write_module

from hermes_signalbox.context import ContextServices, MemoryActionRegistry, ModuleContext
from hermes_signalbox.errors import SignalboxError
from hermes_signalbox.manifest import check_actions, load_manifest

ROOT = Path(__file__).resolve().parents[2]
MODULES = ROOT / "src" / "hermes_signalbox" / "modules"
BUNDLED = sorted(p.name for p in MODULES.iterdir() if (p / "module.toml").is_file())


def _doc(actions: Any, commands: tuple[str, ...] = ("list", "ack")) -> dict[str, Any]:
    return {"contributes": {"commands": list(commands)}, "actions": actions}


GOOD = {
    "list": {
        "meaning": "List notices.",
        "changes_state": False,
        "model": False,
        "args": {
            "state": {"type": "string", "meaning": "open, acked or all."},
            "limit": {"type": "integer", "meaning": "Most rows returned."},
        },
    },
    "ack": {
        "meaning": "Mark one notice as seen.",
        "changes_state": True,
        "args": {"id": {"type": "string", "meaning": "The notice.", "required": True}},
    },
}


# --- the contract --------------------------------------------------------------------------------------


def test_h6_wp1b_a_valid_declaration_is_accepted() -> None:
    assert check_actions(_doc(GOOD)) == []
    assert check_actions({"contributes": {"commands": ["x"]}}) == []  # no [actions]: valid (1.1 modules)


def _act(**fields: Any) -> dict[str, Any]:
    """An action declaration for "list": meaning "m", changes_state false, then ``fields`` on top."""
    return {"list": {"meaning": "m", "changes_state": False, **fields}}


def _arg(**fields: Any) -> dict[str, Any]:
    """An action declaration with one argument "n": ``fields`` are its table."""
    return _act(args={"n": fields})


@pytest.mark.parametrize(
    ("actions", "message"),
    [
        ("x", "actions: expected a table"),
        ({"list": "x"}, "actions.list: expected a table"),
        ({"other": {"meaning": "m", "changes_state": False}}, "actions.other: not in contributes.commands"),
        ({"list": {"changes_state": False}}, "actions.list.meaning: required"),
        (_act(meaning=""), "actions.list.meaning: required"),
        ({"list": {"meaning": "m"}}, "actions.list.changes_state: required, true or false"),
        (_act(changes_state="no"), "actions.list.changes_state: required, true or false"),
        (_act(model=1), "actions.list.model: must be true or false"),
        (_act(changes_state=True, model=True), "the model may not run an action that changes state"),
        (_act(colour=1), "unknown field(s) ['colour']"),
        (_act(args="x"), "actions.list.args: expected a table"),
        (
            _act(args={"Bad": {"type": "string", "meaning": "m"}}),
            "actions.list.args.Bad: not a valid argument",
        ),
        (_arg(type="float", meaning="m"), "actions.list.args.n.type: must be one of"),
        (_arg(type="integer"), "actions.list.args.n.meaning: required"),
        (_arg(type="integer", meaning="m", required="yes"), "actions.list.args.n.required: must be true or"),
        (_arg(type="integer", meaning="m", default=1), "actions.list.args.n: unknown field(s) ['default']"),
        (_act(args={"n": "x"}), "actions.list.args.n: expected a table"),
    ],
)
def test_h6_wp1b_b_bad_declarations_are_refused_with_the_reason(actions: Any, message: str) -> None:
    errors = check_actions(_doc(actions))
    assert any(message in e for e in errors), errors


def test_h6_wp1b_c_the_schema_accepts_an_actions_table() -> None:
    schema = json.loads(
        (ROOT / "src" / "hermes_signalbox" / "schemas" / "module.schema.json").read_text("utf-8")
    )
    assert schema["properties"]["actions"]["type"] == "object"


# --- every bundled module declares every action, matching the code -------------------------------------


def _manifest_doc(module: str) -> dict[str, Any]:
    return tomllib.loads((MODULES / module / "module.toml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("module", BUNDLED)
def test_h6_wp1b_d_every_command_of_a_bundled_module_is_declared(module: str) -> None:
    doc = _manifest_doc(module)
    assert check_actions(doc) == [], module
    assert set(doc.get("actions", {})) == set(doc["contributes"].get("commands", [])), module


def test_h6_wp1b_e_all_bundled_actions_are_counted() -> None:
    # 70 actions registered by the twelve modules (inventory taken while their tests ran, 2026-11-30); H6 WP5
    # adds three (ADR-0018): router results and readiness, meter results; H6 WP9a one (ADR-0019): the
    # resources check
    # resources check; WP9b-1 the router check; WP5b-1 five results actions (activation, inbox, secrets,
    # trimmer, updates); WP5b-2 five more (offload, resources, scanner, supervisor, workers); WP7 breaker (3);
    # Models area W-22: the meter check; W-6: resources import_provider; W-28: resources use_list
    assert sum(len(_manifest_doc(m).get("actions", {})) for m in BUNDLED) == 103


# --- a registration must match its declaration ----------------------------------------------------------


DECLARED = """
[actions.list]
meaning = "List notices."
changes_state = false
model = true
args.state = { type = "string", meaning = "open or all." }
args.limit = { type = "integer", meaning = "Most rows." }

[actions.ack]
meaning = "Mark one notice as seen."
changes_state = true
args.id = { type = "string", meaning = "The notice.", required = true }
"""


def _ctx(tmp_path: Path, extra: str = DECLARED) -> tuple[ModuleContext, MemoryActionRegistry]:
    d = write_module(tmp_path, "notes")
    toml = (
        (d / "module.toml")
        .read_text(encoding="utf-8")
        .replace("[contributes]\n", '[contributes]\ncommands = ["list", "ack"]\n')
    )
    (d / "module.toml").write_text(toml + extra, encoding="utf-8")
    actions = MemoryActionRegistry()
    services = ContextServices(policy=None, logs=None, panels=None, bus=None, actions=actions)  # type: ignore[arg-type]
    return ModuleContext(load_manifest(d / "module.toml"), services), actions


def _list(state: str = "open", limit: int = 50) -> dict[str, Any]:
    return {}


def _ack(id: str) -> dict[str, Any]:
    return {}


def test_h6_wp1b_f_a_matching_registration_is_accepted(tmp_path: Path) -> None:
    ctx, actions = _ctx(tmp_path)
    ctx.register_action("list", _list, params={"state": str, "limit": int}, read_only=True)
    ctx.register_action("ack", _ack, params={"id": str})
    assert actions.get("notes", "list").read_only and not actions.get("notes", "ack").read_only


_REQ_DEFAULT = "argument 'id' is declared required, the handler has a default"
_OPT_REQUIRED = "argument 'state' is declared optional, the handler requires it"


@pytest.mark.parametrize(
    ("name", "handler", "params", "read_only", "message"),
    [
        ("list", _list, {"state": str}, True, "arguments differ from the declaration: missing ['limit']"),
        ("list", _list, {"state": str, "limit": int, "x": str}, True, "not declared ['x']"),
        (
            "list",
            _list,
            {"state": str, "limit": str},
            True,
            "argument 'limit' is declared integer, registered str",
        ),
        (
            "list",
            _list,
            {"state": str, "limit": int},
            False,
            "declared model = true, registered read_only = false",
        ),
        ("ack", _ack, {"id": str}, True, "declared model = false, registered read_only = true"),
        ("ack", lambda id="": {}, {"id": str}, False, _REQ_DEFAULT),
        ("list", lambda state, limit=1: {}, {"state": str, "limit": int}, True, _OPT_REQUIRED),
    ],
)
def test_h6_wp1b_g_a_registration_that_differs_is_refused(
    tmp_path: Path, name: str, handler: Any, params: dict[str, type], read_only: bool, message: str
) -> None:
    ctx, actions = _ctx(tmp_path)
    with pytest.raises(SignalboxError) as caught:
        ctx.register_action(name, handler, params=params, read_only=read_only)
    assert message in str(caught.value) and f"action {name!r} of 'notes'" in str(caught.value)
    with pytest.raises(SignalboxError):
        actions.get("notes", name)  # nothing was registered


def test_h6_wp1b_h_an_undeclared_action_is_refused_when_the_module_declares_actions(tmp_path: Path) -> None:
    ctx, _ = _ctx(tmp_path, DECLARED.split("[actions.ack]")[0])  # "ack" is a command but not declared
    with pytest.raises(SignalboxError, match=r"action 'ack' of 'notes' is not declared in \[actions\]"):
        ctx.register_action("ack", _ack, params={"id": str})


def test_h6_wp1b_i_a_module_without_actions_table_registers_as_before(tmp_path: Path) -> None:
    ctx, actions = _ctx(tmp_path, "")
    ctx.register_action("list", lambda **kw: {}, params={"anything": str}, read_only=True)
    assert actions.get("notes", "list").params == {"anything": str}


def test_h6_wp1b_j_the_manifest_exposes_the_declarations(tmp_path: Path) -> None:
    _ctx(tmp_path)
    manifest = load_manifest(tmp_path / "notes" / "module.toml")
    ack = manifest.actions["ack"]
    assert (ack.meaning, ack.changes_state, ack.model) == ("Mark one notice as seen.", True, False)
    assert ack.args["id"].type == "string" and ack.args["id"].required
    assert manifest.actions["list"].model is True and not manifest.actions["list"].args["limit"].required


MISMATCHED = """
    class Mod:
        def activate(self, ctx):
            ctx.register_action("list", self.list, params={"state": str}, read_only=True)
        def list(self, state="open"):
            return {}
        def deactivate(self):
            pass
        def health(self):
            return True
"""


def test_h6_wp1b_k_the_operator_sees_which_action_differs_and_how(tmp_path: Path) -> None:
    from hermes_signalbox.core import Core

    root = tmp_path / "mods"
    d = write_module(root, "notes", MISMATCHED)
    toml = (
        (d / "module.toml")
        .read_text(encoding="utf-8")
        .replace("[contributes]\n", '[contributes]\ncommands = ["list", "ack"]\n')
    )
    (d / "module.toml").write_text(toml + DECLARED, encoding="utf-8")
    core = Core(data_dir=tmp_path / "data", hosting=True, trusted_roots=[root], module_roots=[root])
    try:
        with contextlib.suppress(SignalboxError):  # the recorded error is what the operator reads
            core.run("module", "activate", {"id": "notes"}, actor="t")
        info = core.manager.info("notes")
    finally:
        core.close()
    assert info.status.value == "failed"
    assert info.error == (
        "DeclarationMismatch: action 'list' of 'notes' arguments differ from the declaration: "
        "missing ['limit'], not declared []"
    )


def test_h6_wp1b_l_only_the_core_written_form_is_shown() -> None:
    from hermes_signalbox.errors import DeclarationMismatch
    from hermes_signalbox.lifecycle import _error_name

    assert _error_name(DeclarationMismatch("action 'a' of 'm' is not declared in [actions]")).startswith(
        "DeclarationMismatch: action 'a'"
    )
    # anything else a module could put in the message is reduced to the class name, as for every other error
    for text in ("token sk-live-ABC123", "action 'a' of 'm' leaked SECRET", "action 'a' of 'm' x\ny"):
        assert _error_name(DeclarationMismatch(text)) == "DeclarationMismatch"

    class Sub(DeclarationMismatch):
        pass

    assert _error_name(Sub("action 'a' of 'm' is not declared in [actions]")) == "Sub"
    assert _error_name(SignalboxError("action 'a' of 'm' is not declared in [actions]")) == "SignalboxError"
