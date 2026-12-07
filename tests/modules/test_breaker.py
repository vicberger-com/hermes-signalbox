"""H6 WP7 (#223 idea 8, #249; ADR-0020): loop and runaway-spend circuit breakers.

The breaker module counts on two Hermes hooks that already fire, ``post_tool_call`` and ``post_api_request``.
Rule 1: the same tool fails with the same error ``same_error_limit`` times in a row in one session. Rule 2: the
tokens of the last 60 seconds go above ``tokens_per_minute``. When a rule trips, every further tool call is
blocked (the new ``pre_tool_call`` tool gate, capability ``hermes.tool_gate``), one Inbox notice is raised, and
every next turn is blocked (``pre_llm_call`` gate) until the operator acknowledges it. Nothing is blocked while
the module is not running, and it is ``manual`` with a capability of its own, so it is off until granted.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from hermes_signalbox.bridge import metadata_only
from hermes_signalbox.contract import run_contract
from hermes_signalbox.core import BUILTIN_MODULES, Core
from hermes_signalbox.errors import SignalboxError

pytestmark = pytest.mark.bundled_modules
MODULE_DIR = Path(BUILTIN_MODULES) / "breaker"
CAPS = ("hermes.hooks", "hermes.tool_gate", "notify", "ui.panel")


def br(core: Core, action: str, actor: str = "t", **args: Any) -> Any:
    out = core.run("module", "action", {"id": "breaker", "action": action, "args": args}, actor=actor)
    if isinstance(out, dict):
        out.pop("change", None)
    return out


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("SIGNALBOX_DATA_DIR", raising=False)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "no-hermes"))


def start(data: Path, config: str = "", caps: tuple[str, ...] = CAPS) -> Core:
    data.mkdir(parents=True, exist_ok=True)
    if config:
        (data / "config.toml").write_text(f"[modules.breaker]\n{config}\n", encoding="utf-8")
    c = Core(data_dir=data, hosting=True)
    for cap in caps:
        c.run("module", "grant", {"id": "breaker", "capability": cap}, actor="t")
    for cap in ("core.read", "ui.panel"):
        c.run("module", "grant", {"id": "inbox", "capability": cap}, actor="t")
    c.run("module", "activate", {"id": "inbox"}, actor="t")
    if caps:
        c.run("module", "activate", {"id": "breaker"}, actor="t")
    return c


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    c = start(tmp_path / "data", "same_error_limit = 3\ntokens_per_minute = 1000")
    yield c
    c.close()


def tool_error(core: Core, tool: str = "terminal", message: str = "command not found: foo",
               session: str = "s1", turn: str = "t1") -> None:  # fmt: skip
    core.bridge.dispatch_hook("post_tool_call", {
        "tool_name": tool, "status": "error", "error_type": "ToolError", "error_message": message,
        "args": {"command": "foo --secret-arg"}, "result": "full output", "session_id": session, "turn_id": turn,
    })  # fmt: skip


def tool_ok(core: Core, tool: str = "terminal", session: str = "s1") -> None:
    core.bridge.dispatch_hook("post_tool_call", {"tool_name": tool, "status": "ok", "session_id": session})


def tokens(core: Core, n: int) -> None:
    core.bridge.dispatch_hook(
        "post_api_request", {"usage": {"input_tokens": n // 2, "output_tokens": n - n // 2}}
    )


def tool_gate(core: Core, tool: str = "read_file") -> str | None:
    return core.bridge.dispatch_tool_gate({"tool_name": tool, "session_id": "s1", "turn_id": "t1"})


def turn_gate(core: Core) -> str | None:
    return core.bridge.dispatch_gate({"session_id": "s1", "turn_id": "t2"})


def inbox(core: Core) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = core.run(
        "module", "action", {"id": "inbox", "action": "list", "args": {}}, actor="t"
    )["items"]
    return items


# --- the bridge: a new observer hook and a tool gate --------------------------------------------------------


def test_h6_wp7_post_tool_call_reaches_modules_as_metadata_only() -> None:
    meta = metadata_only({
        "tool_name": "terminal", "status": "error", "error_type": "ToolError",
        "error_message": "secret path C:/x/y", "args": {"command": "cat key"}, "result": "the output",
        "session_id": "s1",
    })  # fmt: skip
    assert meta["tool_name"] == "terminal" and meta["status"] == "error"
    assert len(meta["error_sha"]) == 16
    flat = repr(meta)
    for text in ("secret path", "cat key", "the output", "ToolError"):
        assert text not in flat
    same = metadata_only({"tool_name": "terminal", "status": "error", "error_type": "ToolError",
                          "error_message": "secret path C:/x/y"})  # fmt: skip
    other = metadata_only({"tool_name": "terminal", "status": "error", "error_type": "ToolError",
                           "error_message": "another error"})  # fmt: skip
    assert same["error_sha"] == meta["error_sha"] != other["error_sha"]
    assert "error_sha" not in metadata_only({"tool_name": "terminal", "status": "ok"})


def test_h6_wp7_the_tool_gate_needs_its_own_capability(tmp_path: Path) -> None:
    c = start(tmp_path / "d", caps=("hermes.hooks", "notify", "ui.panel"))
    try:
        assert c.run("module", "show", {"id": "breaker"}, actor="t")["missing_grants"] == ["hermes.tool_gate"]
        with pytest.raises(SignalboxError, match=r"hermes\.tool_gate"):
            c.run("module", "activate", {"id": "breaker"}, actor="t")
        for _ in range(5):
            tool_error(c)
        assert tool_gate(c) is None and turn_gate(c) is None  # nothing is blocked while it is off
    finally:
        c.close()


def test_h6_wp7_the_module_is_off_until_the_operator_turns_it_on(tmp_path: Path) -> None:
    c = start(tmp_path / "d", caps=())
    try:
        shown = c.run("module", "show", {"id": "breaker"}, actor="t")
        assert shown["mode"] == "manual" and shown["status"] != "running"
        for _ in range(10):
            tool_error(c)
        tokens(c, 10_000_000)
        assert tool_gate(c) is None and turn_gate(c) is None
    finally:
        c.close()


def test_h6_wp7_contract_suite() -> None:
    report = run_contract(MODULE_DIR)
    assert report.ok, report.summary()


# --- rule 1: the same tool error in a row ----------------------------------------------------------------


def test_h6_wp7_the_same_error_in_a_row_stops_tool_calls_and_the_next_turn(core: Core) -> None:
    tool_error(core)
    tool_error(core)
    assert tool_gate(core) is None  # two in a row: not yet
    tool_error(core)
    blocked = tool_gate(core)
    assert blocked is not None and "breaker" in blocked and "repeated tool error" in blocked
    assert tool_gate(core, "web_search") is not None  # every tool, not only the failing one
    assert turn_gate(core) is not None and "breaker" in turn_gate(core)  # type: ignore[operator]
    notices = [i for i in inbox(core) if i["module"] == "breaker"]
    assert len(notices) == 1 and notices[0]["severity"] == "high"
    assert "acknowledge" in notices[0]["detail"]
    tool_error(core)  # more of the same raises no second notice
    assert len([i for i in inbox(core) if i["module"] == "breaker"]) == 1


def test_h6_wp7_a_success_or_another_error_resets_the_count(core: Core) -> None:
    tool_error(core)
    tool_error(core)
    tool_ok(core)
    tool_error(core)
    tool_error(core, message="another error")
    tool_error(core)
    assert tool_gate(core) is None


def test_h6_wp7_sessions_are_counted_apart(core: Core) -> None:
    for session in ("a", "b", "a", "b"):
        tool_error(core, session=session)
    assert tool_gate(core) is None


# --- rule 2: tokens per minute ---------------------------------------------------------------------------


def test_h6_wp7_tokens_over_the_limit_in_a_minute_stop_tool_calls(core: Core) -> None:
    tokens(core, 600)
    assert tool_gate(core) is None
    tokens(core, 600)
    blocked = tool_gate(core)
    assert blocked is not None and "token rate" in blocked
    assert turn_gate(core) is not None


def test_h6_wp7_tokens_older_than_a_minute_do_not_count(core: Core, monkeypatch: pytest.MonkeyPatch) -> None:
    inst = core.manager._entry("breaker").instance
    now = [time.monotonic()]
    monkeypatch.setattr(inst, "clock", lambda: now[0])
    tokens(core, 900)
    now[0] += 61
    tokens(core, 900)
    assert tool_gate(core) is None


def test_h6_wp7_a_zero_limit_turns_a_rule_off(tmp_path: Path) -> None:
    c = start(tmp_path / "d", "same_error_limit = 0\ntokens_per_minute = 0")
    try:
        for _ in range(20):
            tool_error(c)
        tokens(c, 10_000_000)
        assert tool_gate(c) is None and turn_gate(c) is None
    finally:
        c.close()


# --- acknowledging, status, results, log -----------------------------------------------------------------


def test_h6_wp7_acknowledging_lets_tool_calls_and_turns_run_again(core: Core) -> None:
    for _ in range(3):
        tool_error(core)
    status = core.run("module", "panel", {"id": "breaker", "panel": "breaker.status"}, actor="t")
    assert status["tripped"] is True and status["rule"] == "same_error"
    with pytest.raises(SignalboxError, match="read-only"):
        br(core, "acknowledge", actor="hermes")  # the model cannot lift its own stop
    br(core, "acknowledge")
    assert tool_gate(core) is None and turn_gate(core) is None
    status = core.run("module", "panel", {"id": "breaker", "panel": "breaker.status"}, actor="t")
    assert status["tripped"] is False
    for _ in range(2):
        tool_error(core)
    assert tool_gate(core) is None  # the count starts again after an acknowledgement
    with pytest.raises(SignalboxError, match="nothing to acknowledge"):
        br(core, "acknowledge")


def test_h6_wp7_results_count_trips_blocks_and_acknowledgements(core: Core) -> None:
    def results() -> dict[str, Any]:
        out: dict[str, Any] = core.run("module", "results", {"id": "breaker", "period": "1d"}, actor="t")
        return out

    assert results()["met"] is None
    for _ in range(3):
        tool_error(core)
    tool_gate(core)
    tool_gate(core)
    turn_gate(core)
    br(core, "acknowledge")
    tokens(core, 2000)
    answer = results()
    m = {x["label"]: x["value"] for x in answer["measures"]}
    assert m["Stops"] == 2 and m["Repeated tool error"] == 1 and m["Token rate"] == 1
    assert m["Tool calls blocked"] == 2 and m["Turns blocked"] == 1 and m["Acknowledged"] == 1
    assert answer["met"] is True and answer["standard"]


def test_h6_wp7_the_log_records_the_stop_and_the_acknowledgement_without_text(core: Core) -> None:
    from sy_testing import log_events

    for _ in range(3):
        tool_error(core, message="private detail")
    br(core, "acknowledge")
    events = log_events(core, "breaker")
    assert [e for e, _ in events] == ["tripped", "acknowledged"]
    assert events[0][1]["rule"] == "same_error" and events[0][1]["tool"] == "terminal"
    assert "private detail" not in repr(events)


def test_h6_wp7_bad_settings_fail_the_start(tmp_path: Path) -> None:
    for i, bad in enumerate(("same_error_limit = 1", "tokens_per_minute = -5", "nonsense = 1")):
        c = start(tmp_path / f"b{i}", bad)
        try:
            assert c.run("module", "show", {"id": "breaker"}, actor="t")["status"] == "failed"
        finally:
            c.close()
