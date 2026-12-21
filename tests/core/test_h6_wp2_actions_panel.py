"""H6 WP2 (V-3, V-5): ``module actions`` lists what each module can do and the exact command;
``module action`` takes ``--arg KEY=VALUE`` typed by the declaration; ``module panel`` reads as text, not as
Python values."""

from __future__ import annotations

import json
import shlex
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sy_testing import write_module

from hermes_signalbox import cli
from hermes_signalbox.core import Core
from hermes_signalbox.errors import UsageError
from hermes_signalbox.present import TEXT, render

PROGS = ("hermes-signalbox", "hermes signalbox")

NOTES = """
    class Mod:
        def activate(self, ctx):
            ctx.register_action("bump", self.bump, params={"n": int, "loud": bool, "name": str})
            ctx.register_action("peek", self.peek, read_only=True)
        def bump(self, n, loud=False, name=""):
            return {"n": n, "loud": loud, "name": name}
        def peek(self):
            return {"ok": True}
        def deactivate(self):
            pass
        def health(self):
            return True
"""

DECLARED = """
[actions.bump]
meaning = "Add n to the counter."
changes_state = true
args.n = { type = "integer", meaning = "How much to add.", required = true }
args.loud = { type = "boolean", meaning = "Say it out loud." }
args.name = { type = "string", meaning = "Who asks." }

[actions.peek]
meaning = "Look at the counter."
changes_state = false
model = true
"""

PLAIN = """
    class Mod:
        def activate(self, ctx):
            ctx.register_action("bump", self.bump, params={"n": int, "name": str})
        def bump(self, n=0, name=""):
            return {"n": n, "name": name}
        def deactivate(self):
            pass
        def health(self):
            return True
"""


def _module(root: Path, module_id: str, code: str, commands: list[str], extra: str = "") -> None:
    d = write_module(root, module_id, code)
    toml = (d / "module.toml").read_text(encoding="utf-8")
    toml = toml.replace("[contributes]\n", f"[contributes]\ncommands = {json.dumps(commands)}\n")
    (d / "module.toml").write_text(toml + extra, encoding="utf-8")


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    root = tmp_path / "modules"
    _module(root, "notes", NOTES, ["bump", "peek"], DECLARED)
    _module(root, "plain", PLAIN, ["bump"])
    c = Core(data_dir=tmp_path / "data", trusted_roots=[root], module_roots=[root], hosting=True)
    try:
        yield c
    finally:
        c.close()


# --- module actions ---------------------------------------------------------------------------------------


def test_h6_wp2_a_module_actions_lists_each_action_with_meaning_state_and_command(core: Core) -> None:
    result = core.run("module", "actions", {"id": "notes"}, actor="t")
    assert result["module"] == "notes" and result["declared"] is True
    bump, peek = result["actions"]
    assert bump == {
        "name": "bump",
        "meaning": "Add n to the counter.",
        "changes_state": True,
        "model": False,
        "args": [
            {"name": "n", "type": "integer", "meaning": "How much to add.", "required": True},
            {"name": "loud", "type": "boolean", "meaning": "Say it out loud.", "required": False},
            {"name": "name", "type": "string", "meaning": "Who asks.", "required": False},
        ],
        "command": "module action notes --action bump --arg n=N",
    }
    assert peek["command"] == "module action notes --action peek" and peek["model"] is True


def test_h6_wp2_b_one_action_in_detail_and_an_unknown_one_refused(core: Core) -> None:
    result = core.run("module", "actions", {"id": "notes", "action": "peek"}, actor="t")
    assert [a["name"] for a in result["actions"]] == ["peek"]
    with pytest.raises(UsageError, match="'nope' is not an action of 'notes'; it has: bump, peek"):
        core.run("module", "actions", {"id": "notes", "action": "nope"}, actor="t")


def test_h6_wp2_c_a_module_without_declarations_lists_names_only(core: Core) -> None:
    result = core.run("module", "actions", {"id": "plain"}, actor="t")
    assert result["declared"] is False
    assert result["actions"] == [
        {"name": "bump", "meaning": None, "changes_state": None, "model": None, "args": [],
         "command": "module action plain --action bump"}
    ]  # fmt: skip


def test_h6_wp2_d_module_actions_needs_no_running_module(tmp_path: Path) -> None:
    root = tmp_path / "modules"
    _module(root, "notes", NOTES, ["bump", "peek"], DECLARED)
    with Core(data_dir=tmp_path / "data", trusted_roots=[root], module_roots=[root], hosting=False) as c:
        assert len(c.run("module", "actions", {"id": "notes"}, actor="t")["actions"]) == 2


def test_h6_wp2_e_text_output_summary_first_then_one_row_per_action(core: Core) -> None:
    result = core.run("module", "actions", {"id": "notes"}, actor="t")
    text = render(
        "module", "actions", result, style=TEXT, prog="hermes-signalbox", subject="notes", width=200
    )
    lines = text.splitlines()
    assert lines[0] == "notes has 2 actions: 1 changes something, 1 only reads. The Hermes model may run 1."
    assert "hermes-signalbox module action notes --action bump --arg n=N" in text
    assert "bump (changes state): Add n to the counter." in text
    assert "peek (only reads): Look at the counter." in text
    narrow = render(
        "module", "actions", result, style=TEXT, prog="hermes-signalbox", subject="notes", width=40
    )
    assert (
        "  hermes-signalbox module action notes --action bump --arg n=N" in narrow.splitlines()
    )  # never wrapped
    assert "hermes-signalbox module actions notes --action ACTION" in text  # how to see one in detail
    detail = render(
        "module", "actions", core.run("module", "actions", {"id": "notes", "action": "bump"}, actor="t"),
        style=TEXT, prog="hermes-signalbox", subject="notes", width=200,
    )  # fmt: skip
    assert "n (whole number, required): How much to add." in detail
    assert "loud (yes or no, optional): Say it out loud." in detail
    plain = render("module", "actions", core.run("module", "actions", {"id": "plain"}, actor="t"), style=TEXT)
    assert plain.splitlines()[0] == "plain has 1 action. It does not declare what its actions do."


# --- the printed command is accepted as written ------------------------------------------------------------


@pytest.mark.bundled_modules
@pytest.mark.parametrize("prog", PROGS)
def test_h6_wp2_f_every_printed_bundled_command_parses_as_written(tmp_path: Path, prog: str) -> None:
    with Core(data_dir=tmp_path / "data", hosting=False) as c:
        ids = c.manager.ids()
        listed = [a for m in ids for a in c.run("module", "actions", {"id": m}, actor="t")["actions"]]
    # H6 WP5: router results, readiness, meter results; WP9a/WP9b-1: resources, router check;
    # WP5b-1 and WP5b-2: ten results actions; WP7: breaker's three; Models area W-22: the meter check;
    # W-6: resources import_provider
    assert len(listed) == 102
    parser = cli._parser(prog)
    for action in listed:
        text = render("module", "actions", {"module": "x", "declared": True, "actions": [action]},
                      style=TEXT, prog=prog, width=400)  # fmt: skip
        line = next(ln.strip() for ln in text.splitlines() if ln.strip().startswith(f"{prog} module action "))
        words = shlex.split(line)[len(prog.split()) :]
        ns = parser.parse_args(words)
        operation = cli.OPERATIONS[("module", "action")]
        params = cli._params(operation, ns)
        required = {a["name"] for a in action["args"] if a["required"]}
        assert params["action"] == action["name"] and set(params.get("args", {})) == required, line


@pytest.mark.bundled_modules
def test_h6_wp2_g_the_printed_command_is_accepted_in_chat(tmp_path: Path) -> None:
    from hermes_signalbox.hermes import HermesAdapter

    with Core(data_dir=tmp_path / "data", hosting=True) as c:
        adapter = HermesAdapter.__new__(HermesAdapter)
        adapter.core = c
        pin = next(
            a
            for a in c.run("module", "actions", {"id": "router"}, actor="t")["actions"]
            if a["name"] == "pin"
        )
        reply = adapter.command(pin["command"])
    # parsed and sent: refused only because the router is not running, not because the words were not
    # understood
    assert "not active" in reply or "not running" in reply or "unknown action" in reply, reply
    for parse_error in ("expected key=value", "needs a value", "more than once", "unknown operation"):
        assert parse_error not in reply


# --- --arg KEY=VALUE, typed by the declaration --------------------------------------------------------------


def test_h6_wp2_h_cli_arg_pairs_become_the_arguments(core: Core) -> None:
    parser = cli._parser()
    operation = cli.OPERATIONS[("module", "action")]
    ns = parser.parse_args(
        ["module", "action", "notes", "--action", "bump", "--arg", "n=5", "--arg", "name=a=b"]
    )
    assert cli._params(operation, ns)["args"] == {"n": "5", "name": "a=b"}
    for bad, message in (
        (["--arg", "n"], "--arg needs KEY=VALUE"),
        (["--arg", "n=1", "--arg", "n=2"], "n was given more than once"),
        (["--arg", "n=1", "--args", '{"n": 1}'], "give --args or --arg, not both"),
    ):
        ns = parser.parse_args(["module", "action", "notes", "--action", "bump", *bad])
        with pytest.raises(UsageError, match=message):
            cli._params(operation, ns)


def test_h6_wp2_i_text_values_are_converted_by_the_declared_type(core: Core) -> None:
    core.run("module", "activate", {"id": "notes"}, actor="t")
    out = core.run(
        "module", "action", {"id": "notes", "action": "bump", "args": {"n": "5", "loud": "yes", "name": "5"}},
        actor="t",
    )  # fmt: skip
    out.pop("change")  # H6 WP9a: what the check found; the action's own result is unchanged
    assert out == {"n": 5, "loud": True, "name": "5"}  # "5" stays text where text is declared
    with pytest.raises(UsageError, match="argument 'n' of action 'bump' must be a whole number, got 'five'"):
        core.run("module", "action", {"id": "notes", "action": "bump", "args": {"n": "five"}}, actor="t")
    with pytest.raises(
        UsageError, match="argument 'loud' of action 'bump' must be true or false, got 'maybe'"
    ):
        core.run(
            "module",
            "action",
            {"id": "notes", "action": "bump", "args": {"n": 1, "loud": "maybe"}},
            actor="t",
        )
    assert (
        core.run("module", "action", {"id": "notes", "action": "bump", "args": {"n": 2}}, actor="t")["n"] == 2
    )


def test_h6_wp2_j_undeclared_modules_keep_the_old_rules(core: Core) -> None:
    core.run("module", "activate", {"id": "plain"}, actor="t")
    with pytest.raises(UsageError, match="argument 'n' must be int"):
        core.run("module", "action", {"id": "plain", "action": "bump", "args": {"n": "5"}}, actor="t")


def test_h6_wp2_k_chat_takes_the_same_words(core: Core) -> None:
    from hermes_signalbox.hermes import HermesAdapter

    core.run("module", "activate", {"id": "notes"}, actor="t")
    adapter = HermesAdapter.__new__(HermesAdapter)
    adapter.core = core
    reply = adapter.command("module action notes --action bump --arg n=5 --arg name=5 json=true")
    assert {k: v for k, v in json.loads(reply).items() if k != "change"} == {
        "n": 5,
        "loud": False,
        "name": "5",
    }
    assert json.loads(adapter.command("module action notes bump n=7 name=x json=true"))["n"] == 7
    core.run("module", "activate", {"id": "plain"}, actor="t")
    plain = json.loads(adapter.command("module action plain bump n=3 json=true"))
    assert plain.pop("change")["applied"] is True  # H6 WP9a: what the check found
    assert plain == {"n": 3, "name": ""}


# --- readable panels ---------------------------------------------------------------------------------------

AT = datetime(2026, 11, 30, 17, 5, tzinfo=UTC).timestamp()

ROUTER = {
    "consumer": "main",
    "providers": ["openrouter"],
    "max_attempts": 3,
    "hard_stop": False,
    "rules": {},
    "pins": {"main": "openrouter/big"},
    "paid_today": 0,
    "last_run": None,
    "recent": [
        {"at": AT, "consumer": "main", "tier": "T2", "tokens": 1200, "chosen": "", "reason": "no candidate"},
    ],
}


def _panel(data: Any, subject: str = "router", md: bool = False) -> str:
    style = "markdown" if md else TEXT
    return render("module", "panel", data, style=style, subject=subject, tz=UTC, width=200)


def test_h6_wp2_l_a_panel_reads_as_labelled_fields_not_python_values() -> None:
    text = _panel(ROUTER)
    assert text.splitlines()[0] == "router reports:"
    shown_fields = (
        "Consumer: main", "Providers: openrouter", "Max attempts: 3", "Hard stop: no", "Rules: none",
        "Paid today: 0", "Last run: none", "Pins: main openrouter/big",
    )  # fmt: skip
    for shown in shown_fields:
        assert shown in text, shown
    assert "Recent (1)" in text and "2026-11-30 17:05" in text and "no candidate" in text
    for python in ("{", "}", "[", "]", "True", "False", "None", "'"):
        assert python not in text, python


def test_h6_wp2_m_nested_groups_and_tables_of_named_rows() -> None:
    data = {
        "today": {"requests": 4, "cost_usd": 0.0125},
        "runs": {"jevk5": {"runs": 2, "failures": 1}},
        "llm_calls": 0,
        "checked_at": "2026-11-30T17:05:00+00:00",
    }
    text = _panel(data, subject="meter")
    assert "Today: requests 4, cost USD 0.0125" in text
    assert "Runs (1)" in text and "jevk5" in text and "Failures" in text
    assert "LLM calls: 0" in text and "Checked at: 2026-11-30 17:05" in text


def test_h6_wp2_n_deep_values_stay_readable_and_bounded() -> None:
    text = _panel({"a": {"b": {"c": {"d": {"e": 1}}}}}, subject="x")
    assert "{" not in text and "e 1" in text


def test_h6_wp2_o_module_written_text_cannot_take_over_the_output() -> None:
    hostile = {
        "note\x1b[2J": "line1\nline2 **bold** <b>x</b>",
        "rows": [{"cell": "\x1b]8;;http://x\x07link"}],
    }
    text = _panel(hostile, subject="evil")
    assert "\x1b" not in text and "\x07" not in text
    md = _panel(hostile, subject="evil", md=True)
    assert "\x1b" not in md and "**bold**" not in md  # escaped: shown as text, not as markup
    assert "line1 / line2" in md


def test_h6_wp2_p_an_empty_panel_says_so() -> None:
    assert _panel({}, subject="inbox").splitlines()[0] == "inbox reports nothing."
