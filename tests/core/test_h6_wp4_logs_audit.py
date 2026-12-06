"""H6 WP4 (V-7, V-8; #242 A-4): the audit log and each module's own log, by module.

- ``audit tail`` filters by module, by action (exact, or a prefix ending in ``.``) and by time (``--since``).
- ``module log <id>`` reads only that module's declared log streams in the data directory's ``logs`` folder,
  only records the core wrote for that module, and refuses anything there that is not a regular file.
- #242 A-4: a declared argument marked ``audit = true`` is named in the audit record (the Inbox's notice id);
  an action registered read-only is not recorded as a change when an operator runs it (the model's reads still
  are); the dashboard's requests have their own actor, ``dashboard``, apart from the control API's ``api``.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sy_testing import write_module

from hermes_signalbox import cli, labels
from hermes_signalbox.api import ControlServer
from hermes_signalbox.audit import AuditLog
from hermes_signalbox.core import Core
from hermes_signalbox.errors import SignalboxError, UsageError
from hermes_signalbox.hermes import dashboard
from hermes_signalbox.manifest import check_actions
from hermes_signalbox.present import TEXT, render

NOTES = """
    class Mod:
        def activate(self, ctx):
            self.ctx = ctx
            ctx.register_action("ack", self.ack, params={"id": str, "note": str})
            ctx.register_action("peek", self.peek, read_only=True)
            ctx.log("notes", "started", version=1)
        def ack(self, id, note=""):
            self.ctx.log("notes", "acked", notice=id)
            return {"acked": id}
        def peek(self):
            return {"ok": True}
        def deactivate(self):
            pass
        def health(self):
            return True
"""

DECLARED = """
[actions.ack]
meaning = "Mark one notice as seen."
changes_state = true
args.id = { type = "string", meaning = "Id of the notice.", required = true, audit = true }
args.note = { type = "string", meaning = "Free text, never recorded." }

[actions.peek]
meaning = "Look at the notices."
changes_state = false
model = true
"""

OTHER = """
    class Mod:
        def activate(self, ctx):
            ctx.log("other", "started")
        def deactivate(self):
            pass
        def health(self):
            return True
"""


def _module(root: Path, module_id: str, code: str, commands: list[str], extra: str = "") -> Path:
    d = write_module(root, module_id, code)
    toml = (d / "module.toml").read_text(encoding="utf-8")
    toml = toml.replace("[contributes]\n", f"[contributes]\ncommands = {json.dumps(commands)}\n")
    (d / "module.toml").write_text(toml + extra, encoding="utf-8")
    return d


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    root = tmp_path / "modules"
    _module(root, "notes", NOTES, ["ack", "peek"], DECLARED)
    _module(root, "other", OTHER, [])
    c = Core(data_dir=tmp_path / "data", trusted_roots=[root], module_roots=[root], hosting=True)
    try:
        for mid in ("notes", "other"):
            c.run("module", "activate", {"id": mid}, actor="cli")
        yield c
    finally:
        c.close()


def _tail(core: Core, **params: Any) -> list[dict[str, Any]]:
    result = core.run("audit", "tail", params, actor="cli")
    assert isinstance(result, list)
    return result


# --- audit tail filters (V-7) -------------------------------------------------------------------------------


def test_h6_wp4_a_audit_tail_by_module_counts_only_matching_records(core: Core) -> None:
    core.run("module", "action", {"id": "notes", "action": "ack", "args": {"id": "n1"}}, actor="cli")
    core.run("module", "action", {"id": "notes", "action": "ack", "args": {"id": "n2"}}, actor="cli")
    rows = _tail(core, module="notes", action="module.action", n=2)  # H6 WP9a: each also has change.applied
    assert [r["detail"].get("id") for r in rows] == ["n1", "n2"]  # the two newest notes records, oldest first
    assert all(r["module"] == "notes" for r in _tail(core, module="notes", n=100))
    assert {r["module"] for r in _tail(core, n=100)} >= {"notes", "other"}


def test_h6_wp4_b_audit_tail_by_action_exact_or_prefix(core: Core) -> None:
    core.run("module", "action", {"id": "notes", "action": "ack", "args": {"id": "n1"}}, actor="cli")
    exact = _tail(core, action="module.action", n=100)
    assert exact and {r["action"] for r in exact} == {"module.action"}
    prefix = _tail(core, action="module.", n=100)
    assert {r["action"] for r in prefix} >= {"module.action", "module.activated"}
    assert all(r["action"].startswith("module.") for r in prefix)
    assert _tail(core, action="module", n=100) == []  # not a prefix without the dot: no partial words


def test_h6_wp4_c_since_takes_a_duration_or_a_date_and_refuses_anything_else(tmp_path: Path) -> None:
    now = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    stamps = iter([now - timedelta(days=3), now - timedelta(hours=5), now - timedelta(minutes=10)])
    log = AuditLog(tmp_path / "audit", clock=lambda: next(stamps).isoformat())
    for i in range(3):
        log.append(actor="cli", action="t.event", module="core", detail={"i": str(i)})
    assert [r["detail"]["i"] for r in log.tail(10, since=now - timedelta(hours=6))] == ["1", "2"]
    from hermes_signalbox.ops import parse_since

    assert parse_since("30m", now=now) == now - timedelta(minutes=30)
    assert parse_since("6h", now=now) == now - timedelta(hours=6)
    assert parse_since("2d", now=now) == now - timedelta(days=2)
    assert parse_since("2026-11-29", now=now) == datetime(2026, 11, 29).astimezone()  # local midnight
    assert parse_since("2026-11-29T08:30:00+00:00", now=now) == datetime(2026, 11, 29, 8, 30, tzinfo=UTC)
    for bad in ("yesterday", "5", "-2h", "0h", "2026-13-01", "9999999d"):
        with pytest.raises(UsageError, match="since must be"):
            parse_since(bad, now=now)


def test_h6_wp4_d_the_command_line_takes_the_filters_and_says_what_was_filtered(core: Core) -> None:
    parser = cli._parser()
    ns = parser.parse_args(["audit", "tail", "--module", "notes", "--action", "module.", "--since", "1d"])
    params = cli._params(cli.OPERATIONS[("audit", "tail")], ns)
    assert (
        params == {"module": "notes", "action": "module.", "since": "1d"}
        or params.items()
        >= {
            "module": "notes",
            "action": "module.",
            "since": "1d",
        }.items()
    )
    rows = _tail(core, module="notes", since="1d")
    text = render("audit", "tail", rows, style=TEXT, prog="hermes-signalbox", width=120)
    assert text.splitlines()[0].startswith(f"Last {len(rows)} audit records, newest first")
    with pytest.raises(UsageError, match="module"):
        _tail(core, module="Bad Name")


# --- module log (V-8) ---------------------------------------------------------------------------------------


def test_h6_wp4_e_module_log_reads_its_own_records_oldest_first(core: Core) -> None:
    core.run("module", "action", {"id": "notes", "action": "ack", "args": {"id": "n7"}}, actor="cli")
    result = core.run("module", "log", {"id": "notes"}, actor="cli")
    assert result["module"] == "notes" and result["streams"] == ["notes"]
    events = [r["event"] for r in result["records"]]
    assert events == ["started", "acked"]
    assert result["records"][1]["fields"] == {"notice": "n7"}
    assert result["skipped"] == 0


def test_h6_wp4_f_records_another_module_wrote_into_a_same_named_stream_are_left_out(core: Core) -> None:
    logs = core.data_dir / "logs"
    forged = {"ts": "2026-11-30T10:00:00+00:00", "module": "other", "stream": "notes", "event": "forged",
              "fields": {}}  # fmt: skip
    with (logs / "notes.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(forged) + "\n")
        f.write("not json\n")
    result = core.run("module", "log", {"id": "notes"}, actor="cli")
    assert "forged" not in [r["event"] for r in result["records"]]
    assert result["skipped"] == 1  # the broken line is counted, not shown and not fatal


def test_h6_wp4_g_the_rotated_file_comes_first_and_n_keeps_the_newest(core: Core) -> None:
    logs = core.data_dir / "logs"
    old = [{"ts": f"2026-11-0{i}T00:00:00+00:00", "module": "notes", "stream": "notes", "event": f"old{i}",
            "fields": {}} for i in range(1, 4)]  # fmt: skip
    (logs / "notes.1.jsonl").write_text("".join(json.dumps(r) + "\n" for r in old), encoding="utf-8")
    events = [
        r["event"] for r in core.run("module", "log", {"id": "notes", "n": 100}, actor="cli")["records"]
    ]
    assert events[:3] == ["old1", "old2", "old3"] and events[3] == "started"
    two = core.run("module", "log", {"id": "notes", "n": 2}, actor="cli")["records"]
    assert [r["event"] for r in two] == ["old3", "started"]


def test_h6_wp4_h_module_log_refuses_what_is_not_a_regular_file_in_the_logs_folder(core: Core) -> None:
    logs = core.data_dir / "logs"
    (logs / "notes.1.jsonl").mkdir()
    with pytest.raises(SignalboxError, match="not a regular file"):
        core.run("module", "log", {"id": "notes"}, actor="cli")


def test_h6_wp4_i_module_log_refuses_an_undeclared_stream_and_an_unknown_module(core: Core) -> None:
    with pytest.raises(UsageError, match="'other' is not a log stream of 'notes'; it has: notes"):
        core.run("module", "log", {"id": "notes", "stream": "other"}, actor="cli")
    with pytest.raises(UsageError):
        core.run("module", "log", {"id": "ghost"}, actor="cli")


def test_h6_wp4_j_module_log_needs_no_running_module_and_reads_with_since(tmp_path: Path) -> None:
    root = tmp_path / "modules"
    _module(root, "notes", NOTES, ["ack", "peek"], DECLARED)
    data = tmp_path / "data"
    (data / "logs").mkdir(parents=True)
    rec = {
        "ts": "2026-11-01T00:00:00+00:00",
        "module": "notes",
        "stream": "notes",
        "event": "e",
        "fields": {},
    }
    (data / "logs" / "notes.jsonl").write_text(json.dumps(rec) + "\n", encoding="utf-8")
    with Core(data_dir=data, trusted_roots=[root], module_roots=[root], hosting=False) as c:
        assert [r["event"] for r in c.run("module", "log", {"id": "notes"}, actor="cli")["records"]] == ["e"]
        assert c.run("module", "log", {"id": "notes", "since": "2026-11-02"}, actor="cli")["records"] == []


def test_h6_wp4_k_module_log_reads_as_text_summary_first(core: Core) -> None:
    core.run("module", "action", {"id": "notes", "action": "ack", "args": {"id": "n7"}}, actor="cli")
    result = core.run("module", "log", {"id": "notes"}, actor="cli")
    text = render("module", "log", result, style=TEXT, prog="hermes-signalbox", subject="notes", width=120)
    lines = text.splitlines()
    assert lines[0] == "notes log: 2 records from the notes stream, oldest first."
    assert any("acked" in ln and "Notice: n7" in ln for ln in lines)
    assert "{" not in text and "fields" not in text
    empty = render("module", "log", {**result, "records": []}, style=TEXT, prog="hermes-signalbox",
                   subject="notes", width=120)  # fmt: skip
    assert empty.splitlines()[0] == "notes has written no log records (notes stream)."


# --- #242 A-4 -----------------------------------------------------------------------------------------------


def test_h6_wp4_l_a4_an_argument_marked_audit_is_named_in_the_record_and_no_other(core: Core) -> None:
    core.run("module", "action", {"id": "notes", "action": "ack", "args": {"id": "abc", "note": "private"}},
             actor="api")  # fmt: skip
    [record] = _tail(core, action="module.action", n=1)
    assert record["detail"] == {"action": "ack", "id": "abc"}
    assert "private" not in json.dumps(record)


def test_h6_wp4_m_a4_audit_must_be_true_or_false() -> None:
    doc = {"contributes": {"commands": ["ack"]}, "actions": {"ack": {
        "meaning": "x", "changes_state": True,
        "args": {"id": {"type": "string", "meaning": "y", "audit": "yes"}},
    }}}  # fmt: skip
    assert check_actions(doc) == ["actions.ack.args.id.audit: must be true or false"]


def test_h6_wp4_n_a4_a_page_load_read_is_not_recorded_but_typed_and_model_reads_are(core: Core) -> None:
    before = len(_tail(core, n=1000))
    core.run("module", "action", {"id": "notes", "action": "peek"}, actor="dashboard")
    assert len(_tail(core, n=1000)) == before  # the dashboard filling a page: a read, not a change
    for actor in ("cli", "api", "hermes-user", "hermes"):  # typed by an operator, or the model (1.1 #124)
        core.run("module", "action", {"id": "notes", "action": "peek"}, actor=actor)
    last = _tail(core, n=4)
    assert [(r["actor"], r["action"], r["detail"]) for r in last] == [
        (a, "module.action", {"action": "peek"}) for a in ("cli", "api", "hermes-user", "hermes")
    ]
    core.run("module", "action", {"id": "notes", "action": "ack", "args": {"id": "z"}}, actor="dashboard")
    assert _tail(core, n=1)[0]["actor"] == "dashboard"  # a change from the dashboard is recorded


def test_h6_wp4_o_a4_the_dashboard_has_its_own_actor(core: Core) -> None:
    full = ControlServer(core, profile="full")
    board = ControlServer(core, profile="dashboard")
    try:
        assert full.actor_for("module", "list", {}) == "api"
        assert board.actor_for("module", "list", {}) == "dashboard"
        assert board.actor_for("module", "action", {"id": "inbox", "action": "ack"}) == "dashboard"
        assert board.actor_for("module", "action", {"id": "notes", "action": "peek"}) == "hermes"
    finally:
        full.close() if hasattr(full, "close") else None
        board.close() if hasattr(board, "close") else None
    assert labels.actor("dashboard") == "Dashboard"
    assert labels.actor("api") == "Control API"
    record = {"actor": "dashboard", "action": "module.activated", "module": "notes", "detail": {}}
    assert labels.sentence(record).startswith("Dashboard started notes")


# --- the dashboard Log section -------------------------------------------------------------------------


def test_h6_wp4_p_the_module_screen_log_section_shows_audit_records_and_log_lines(core: Core) -> None:
    core.run("module", "action", {"id": "notes", "action": "ack", "args": {"id": "n7"}}, actor="dashboard")
    screen = dashboard.module_screen(
        "notes",
        show=core.run("module", "show", {"id": "notes"}, actor="cli"),
        settings=None,
        actions=None,
        health=None,
        panels={},
        audit=_tail(core, module="notes", n=20),
        log=core.run("module", "log", {"id": "notes", "n": 20}, actor="cli"),
    )
    log = next(s for s in screen["sections"] if s["key"] == "log")
    assert log["available"] is True
    # newest first: the change record (H6 WP9a, what the check found and who approved it), then the action
    assert log["records"][0]["text"] == (
        "Dashboard applied a checked change to notes (module action; the check found notes only); "
        "it cannot be undone from Signalbox"
    )
    assert log["records"][1]["text"].startswith("Dashboard ran ack on notes")
    assert [e["event"] for e in log["lines"]] == ["acked", "started"]  # newest first
    assert log["lines"][0]["text"] == "Notice: n7"
    commands = [c["command"] for c in log["commands"]]
    assert "hermes signalbox module log notes" in commands
    assert "hermes signalbox audit tail --module notes" in commands
    failed = dashboard.module_screen("notes", show={"id": "notes", "status": "active"}, settings=None,
                                     actions=None, health=None, panels={}, audit=UsageError("off"),
                                     log=UsageError("off"))  # fmt: skip
    flog = next(s for s in failed["sections"] if s["key"] == "log")
    assert flog["audit_error"] == "off" and flog["log_error"] == "off"


def test_h6_wp4_q_the_dashboard_may_read_module_log() -> None:
    from hermes_signalbox.api import DASHBOARD_OPS

    assert ("module", "log") in DASHBOARD_OPS


def test_h6_wp4_r_the_page_shows_the_log_section_as_two_tables_and_commands(core: Core) -> None:
    from sy_dashboard import by_marker, find_all, loaded, render, text_of

    core.run(
        "module", "action", {"id": "notes", "action": "ack", "args": {"id": "<b>n7</b>"}}, actor="dashboard"
    )
    show = core.run("module", "show", {"id": "notes"}, actor="cli")
    log = core.run("module", "log", {"id": "notes"}, actor="cli")
    screen = dashboard.module_screen("notes", show=show, settings=None, actions=None, health=None, panels={},
                                     audit=_tail(core, module="notes", n=20), log=log)  # fmt: skip
    tree = render(view="ModuleScreen", props={"id": "notes"}, state=[loaded(screen)])["tree"]
    section = by_marker(tree, "section-log")
    captions = [text_of(c) for c in find_all(section, lambda n: n["type"] == "caption")]
    assert captions == ["Audit records about this module, newest first", "The module's own log, newest first"]
    audit_text = text_of(by_marker(section, "log-audit"))
    assert "Dashboard ran ack on notes (id: <b>n7</b>)" in audit_text  # module-supplied text stays text
    assert not find_all(section, lambda n: n["type"] == "b")
    assert text_of(by_marker(section, "log-lines")).startswith(
        "The module's own log, newest firstWhenEventDetails"
    )
    assert "ackedNotice: <b>n7</b>" in text_of(by_marker(section, "log-lines"))
    assert text_of(by_marker(section, "cmd-log-1")) == "hermes signalbox module log notes"
    broken = dashboard.module_screen("notes", show=show, settings=None, actions=None, health=None, panels={},
                                     audit=UsageError("audit off"), log=UsageError("log off"))  # fmt: skip
    btree = render(view="ModuleScreen", props={"id": "notes"}, state=[loaded(broken)])["tree"]
    bsection = by_marker(btree, "section-log")
    alerts = [text_of(a) for a in find_all(bsection, lambda n: n["props"].get("role") == "alert")]
    assert alerts == [
        "Could not read the audit records: audit off",
        "Could not read the module's log: log off",
    ]
    empty = dashboard.module_screen("notes", show=show, settings=None, actions=None, health=None, panels={},
                                    audit=[], log={"records": []})  # fmt: skip
    etree = render(view="ModuleScreen", props={"id": "notes"}, state=[loaded(empty)])["tree"]
    etext = text_of(by_marker(etree, "section-log"))
    assert "No audit records about this module yet." in etext
    assert "The module has written no log records yet." in etext
