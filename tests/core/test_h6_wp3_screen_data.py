"""H6 WP3 part 1 (V-1, V-2, V-6, V-10; #242 A-6, A-7): the data behind the dashboard's module screen and core
screen, the routes that serve it, and the declared effect of starting and stopping a module.

The view (part 2) lays this out; here every sentence and every rule is fixed on known inputs. FastAPI is
replaced by a recording stand-in, as in the H5 dashboard tests; the real-FastAPI check is in
``tests/integration``.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

import pytest
from sy_testing import write_module

from hermes_signalbox import cli
from hermes_signalbox.api import DASHBOARD_OPS, ApiOutcomeUnknown, ControlServer
from hermes_signalbox.core import Core
from hermes_signalbox.errors import SignalboxError
from hermes_signalbox.hermes import dashboard
from hermes_signalbox.manifest import validate_document

ROOT = Path(__file__).resolve().parents[2]
BUNDLED = ROOT / "src" / "hermes_signalbox" / "modules"
PREFIX = "hermes signalbox "


class HTTPException(Exception):
    def __init__(self, status_code: int, detail: str = "") -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class _Router:
    def __init__(self) -> None:
        self.order: list[tuple[str, str]] = []
        self.guards: dict[tuple[str, str], Any] = {}

    def _add(self, method: str, path: str, dependencies: Any) -> Any:
        def deco(fn: Any) -> Any:
            self.order.append((method, path))
            self.guards[(method, path)] = dependencies
            return fn

        return deco

    def get(self, path: str) -> Any:
        return self._add("GET", path, None)

    def post(self, path: str, dependencies: Any = None) -> Any:
        return self._add("POST", path, dependencies)


SICK = """
    class Mod:
        def activate(self, ctx):
            ctx.register_action("peek", self.peek, read_only=True)
            ctx.register_action("poke", self.poke)
            ctx.register_panel("sick.status", self.panel)
        def peek(self):
            return {"seen": 3, "last_run": None}
        def poke(self):
            return {"poked": True}
        def panel(self):
            return {"note": "fine\\x1b[2J", "recent": [{"at": 1764522300, "what": "ran"}]}
        def deactivate(self):
            pass
        def health(self):
            raise RuntimeError("secret detail that must not show")
"""

EFFECTS = """start_effect = "The sick module starts poking."
stop_effect = "Nothing is poked while it is stopped."

[actions.peek]
meaning = "Look at the count."
changes_state = false
model = true

[actions.poke]
meaning = "Poke once."
changes_state = true
"""


def _sick(root: Path) -> None:
    d = write_module(root, "sick", SICK, request=("ui.panel",))
    toml = (d / "module.toml").read_text(encoding="utf-8")
    toml = toml.replace("[contributes]\n", '[contributes]\ncommands = ["peek", "poke"]\n')
    toml = toml.replace('panels = ["sick.status"]', 'panels = ["sick.status"]')
    (d / "module.toml").write_text(toml + EFFECTS, encoding="utf-8")


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    root = tmp_path / "modules"
    _sick(root)
    write_module(root, "plain", request=("schedule",))
    with Core(data_dir=tmp_path / "data", trusted_roots=[root], module_roots=[root], hosting=True) as c:
        c.run("module", "grant", {"id": "sick", "capability": "ui.panel"}, actor="t")
        yield c


@pytest.fixture
def server(core: Core) -> Iterator[ControlServer]:
    made = ControlServer(core, port=0, profile="dashboard")
    yield made
    made._httpd.server_close()


def _load_api(core: Core, server: ControlServer, monkeypatch: pytest.MonkeyPatch, client: Any = None) -> Any:
    fastapi = types.ModuleType("fastapi")
    fastapi.APIRouter = _Router  # type: ignore[attr-defined]
    fastapi.HTTPException = HTTPException  # type: ignore[attr-defined]
    fastapi.Depends = lambda fn: fn  # type: ignore[attr-defined]
    fastapi.Request = object  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fastapi", fastapi)
    monkeypatch.setenv("SIGNALBOX_DATA_DIR", str(core.data_dir))

    class Client:
        calls: ClassVar[list[tuple[str, str]]] = []

        def request(self, noun: str, verb: str, params: dict[str, Any]) -> Any:
            Client.calls.append((noun, verb))
            actor = server.actor_for(noun, verb, params)  # the restricted profile decides, as in Hermes
            assert actor is not None, f"the dashboard profile does not serve '{noun} {verb}'"
            return core.run(noun, verb, params, actor=actor)

    made = client or Client()
    monkeypatch.setattr("hermes_signalbox.api.ApiClient.from_data_dir", lambda d: made)
    spec = importlib.util.spec_from_file_location("sy_dashboard_h6", ROOT / "dashboard" / "plugin_api.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.calls = Client.calls
    return mod


@pytest.fixture
def api(core: Core, server: ControlServer, monkeypatch: pytest.MonkeyPatch) -> Any:
    return _load_api(core, server, monkeypatch)


# --- #242 A-7: reading health from the dashboard has no side effect ---------------------------------------


def test_h6_wp3_a7_the_modules_list_never_stops_a_module_whose_check_raises(api: Any, core: Core) -> None:
    core.run("module", "activate", {"id": "sick"}, actor="t")
    rows = asyncio.run(api.modules())
    row = next(r for r in rows if r["id"] == "sick")
    assert row["health"] == "failing: health check raised RuntimeError"
    assert core.manager.info("sick").status.value == "active"  # still running: the read changed nothing
    assert "secret detail" not in str(rows)


def test_h6_wp3_a7_probe_reports_without_stopping_and_the_plain_check_keeps_failing_closed(
    core: Core,
) -> None:
    core.run("module", "activate", {"id": "sick"}, actor="t")
    probed = core.run("module", "health", {"id": "sick", "probe": True}, actor="t")
    assert (probed["ok"], probed["detail"]) == (False, "health check raised RuntimeError")
    assert core.manager.info("sick").status.value == "active"
    core.run("module", "health", {"id": "sick"}, actor="t")  # an explicit check still fails the module closed
    assert core.manager.info("sick").status.value == "failed"


def test_h6_wp3_a7_probe_is_a_cli_flag() -> None:
    ns = cli._parser().parse_args(["module", "health", "sick", "--probe"])
    assert cli._params(cli.OPERATIONS[("module", "health")], ns) == {"id": "sick", "probe": True}


# --- #242 A-6: an unknown outcome is not reported as a refusal --------------------------------------------


def test_h6_wp3_a6_an_unknown_outcome_reaches_the_page_as_504_not_as_a_refusal(
    core: Core, server: ControlServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Lost:
        def request(self, noun: str, verb: str, params: dict[str, Any]) -> Any:
            raise ApiOutcomeUnknown(  # the real ApiClient text (api.py, request)
                "'module deactivate' was sent to the daemon but no answer came back (TimeoutError); "
                "it may have been applied: check before retrying"
            )

    api = _load_api(core, server, monkeypatch, client=Lost())
    with pytest.raises(HTTPException) as unknown:
        asyncio.run(api.module_lifecycle("sick", "deactivate"))
    assert unknown.value.status_code == 504
    assert unknown.value.detail.startswith("Outcome unknown: ")
    assert "may have been applied: check before retrying" in unknown.value.detail


def test_h6_wp3_a6_a_real_refusal_stays_400(api: Any) -> None:
    with pytest.raises(HTTPException) as refused:
        asyncio.run(api.module_lifecycle("nosuch", "activate"))
    assert refused.value.status_code == 400


# --- the stated effect of starting and stopping ------------------------------------------------------------


def test_h6_wp3_every_bundled_module_states_what_start_and_stop_do() -> None:
    import tomllib

    for toml in sorted(BUNDLED.glob("*/module.toml")):
        life = tomllib.loads(toml.read_text(encoding="utf-8"))["lifecycle"]
        for key in ("start_effect", "stop_effect"):
            text = life.get(key, "")
            assert 20 <= len(text) <= 300 and text.endswith("."), (toml.parent.name, key, text)


@pytest.mark.parametrize(
    "value",
    ["", "two\nlines.", "x" * 301, "tab\there.", "escape \x1b[2J."],
)
def test_h6_wp3_an_effect_must_be_one_short_plain_line(value: str) -> None:
    doc = _doc({"start_effect": value})
    assert any("$.lifecycle.start_effect" in e for e in validate_document(doc)), value


def test_h6_wp3_effects_are_optional() -> None:
    assert validate_document(_doc({})) == []


def _doc(life: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": 1,
        "module": {
            "id": "ext",
            "name": "ext",
            "version": "0.1.0",
            "license": "MIT",
            "license_class": "open",
            "summary": "x",
            "requires_core": ">=1.0,<2",
            "isolation": "subprocess",
            "entry": "m:M",
        },
        "capabilities": {"request": []},
        "contributes": {},
        "lifecycle": {"activation": "manual", **life},
    }


def test_h6_wp3_module_show_carries_the_effects(core: Core) -> None:
    shown = core.run("module", "show", {"id": "sick"}, actor="t")
    assert shown["effects"] == {
        "start": "The sick module starts poking.",
        "stop": "Nothing is poked while it is stopped.",
    }
    assert core.run("module", "show", {"id": "plain"}, actor="t")["effects"] == {"start": "", "stop": ""}


# --- the module screen: pure function on known inputs ------------------------------------------------------

SHOW = {
    "id": "router",
    "version": "0.4.0",
    "status": "active",
    "mode": "auto",
    "error": None,
    "requested": ["hermes.hooks", "llm.paid", "ui.panel"],
    "granted": ["hermes.hooks", "llm.paid", "ui.panel"],
    "missing_grants": [],
    "summary": "Picks the model.",
    "source": {"kind": "bundled"},
    "contributes": {"panels": ["router.status"], "commands": ["status", "pin"]},
    "host_pid": 4242,
    "effects": {"start": "Each request gets a model.", "stop": "Requests go out unrouted."},
}
SETTINGS = {
    "module": "router",
    "config_file": "C:/data/config.toml",
    "settings": [
        {
            "key": "consumer",
            "type": "string",
            "value": "main",
            "default": "main",
            "source": "default",
            "meaning": "Which consumer.",
        },
        {
            "key": "max_attempts",
            "type": "integer",
            "value": 5,
            "default": 3,
            "source": "config.toml",
            "meaning": "Tries per turn.",
            "range": "1 to 10",
        },
        {
            "key": "token",
            "type": "string",
            "value": "set",
            "default": "not set",
            "source": "config.toml",
            "meaning": "A webhook token.",
            "sensitive": True,
        },
    ],
    "undeclared": [],
}
ACTIONS = {
    "module": "router",
    "declared": True,
    "actions": [
        {
            "name": "status",
            "meaning": "Pins and budget.",
            "changes_state": False,
            "model": True,
            "args": [],
            "command": "module action router --action status",
        },
        {
            "name": "pin",
            "meaning": "Always use one model.",
            "changes_state": True,
            "model": False,
            "args": [{"name": "consumer", "type": "string", "meaning": "Who.", "required": True}],
            "command": "module action router --action pin --arg consumer=CONSUMER",
        },
        {
            "name": "explain",
            "meaning": "What it would choose.",
            "changes_state": False,
            "model": True,
            "args": [{"name": "tokens", "type": "integer", "meaning": "Size.", "required": True}],
            "command": "module action router --action explain --arg tokens=TOKENS",
        },
    ],
}
PANELS = {"router.status": {"consumer": "main", "hard_stop": False, "recent": []}}
HEALTHY = {"ok": True, "detail": ""}


def _screen(**over: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "module_id": "router",
        "show": SHOW,
        "settings": SETTINGS,
        "actions": ACTIONS,
        "health": HEALTHY,
        "panels": PANELS,
    }
    args.update(over)
    return dashboard.module_screen(**args)


def _section(screen: dict[str, Any], key: str) -> dict[str, Any]:
    return next(s for s in screen["sections"] if s["key"] == key)


def test_h6_wp3_a_the_screen_has_the_five_sections_in_the_adr_order() -> None:
    screen = _screen()
    assert [(s["key"], s["title"]) for s in screen["sections"]] == [
        ("configuration", "Configuration"),
        ("controls", "Controls"),
        ("status", "Status"),
        ("results", "Results"),
        ("log", "Log and report"),
    ]


def test_h6_wp3_b_summary_line_first() -> None:
    assert _screen()["summary"] == (
        "router 0.4.0: Running, healthy. 3 settings, 2 set in config.toml. "
        "3 actions, 1 can run from this page."
    )
    sick = _screen(health={"ok": False, "detail": "no candidate"})["summary"]
    assert sick.startswith("router 0.4.0: Running, but the health check fails: no candidate.")
    stopped = _screen(show={**SHOW, "status": "verified"}, health=None, panels={})["summary"]
    assert stopped.startswith("router 0.4.0: Ready, starts with Hermes.")
    bare = _screen(
        settings={"module": "router", "settings": [], "undeclared": []},
        actions={"module": "router", "declared": False, "actions": []},
    )["summary"]
    assert bare == "router 0.4.0: Running, healthy. Declares no settings. Declares no actions."


def test_h6_wp3_c_configuration_rows_and_how_to_change_them() -> None:
    conf = _section(_screen(), "configuration")
    assert [r["key"] for r in conf["rows"]] == ["consumer", "max_attempts", "token"]
    assert conf["rows"][1]["value"] == "5" and conf["rows"][1]["default"] == "3"
    assert conf["rows"][1]["range"] == "1 to 10"
    assert conf["rows"][2]["value"] == "set"  # sensitive: never the value
    assert conf["file"] == "C:/data/config.toml"
    assert conf["note"] == (
        "Settings come from the [modules.router] table in C:/data/config.toml. "
        "Change a value below and press Check: nothing changes until you apply what the check found. "
        "A running module restarts to use a new value."  # H6 WP10a
    )
    assert {
        "what": "Show these settings at a terminal",
        "command": PREFIX + "config show --module router",
    } in (conf["commands"])
    none = _section(_screen(settings={"module": "router", "settings": [], "undeclared": []}), "configuration")
    assert none["rows"] == [] and none["empty"] == "router declares no settings."


def test_h6_wp3_d_controls_buttons_only_for_read_only_actions_without_values() -> None:
    controls = _section(_screen(), "controls")
    status, pin, explain = controls["actions"]
    assert (status["button"], status["reason"]) == (True, "")
    # H6 WP10a: a change action is a form on the change path while the module runs
    assert (pin["button"], pin["form"], pin["reason"]) == (False, True, "")
    assert (explain["button"], explain["reason"]) == (
        False,
        "Needs values: run it from a terminal or in chat.",
    )
    assert pin["command"] == PREFIX + "module action router --action pin --arg consumer=CONSUMER"
    assert pin["chat"] == "/signalbox module action router --action pin --arg consumer=CONSUMER"
    stopped = _section(_screen(show={**SHOW, "status": "verified"}, health=None, panels={}), "controls")
    assert (stopped["actions"][0]["button"], stopped["actions"][0]["reason"]) == (
        False,
        "The module is not running.",
    )
    undeclared = _section(
        _screen(
            actions={
                "module": "router",
                "declared": False,
                "actions": [
                    {
                        "name": "x",
                        "meaning": None,
                        "changes_state": None,
                        "model": None,
                        "args": [],
                        "command": "module action router --action x",
                    }
                ],
            }
        ),
        "controls",
    )
    assert undeclared["actions"][0]["button"] is False
    assert undeclared["actions"][0]["reason"] == (
        "The module does not say whether this action changes anything: run it from a terminal or in chat."
    )


def test_h6_wp3_e_start_and_stop_carry_the_stated_effect() -> None:
    life = _section(_screen(), "controls")["lifecycle"]
    assert life["stop"] == {
        "allowed": True,
        "reason": "",
        "effect": "Stopping router: Requests go out unrouted.",
    }
    assert life["start"]["allowed"] is False and life["start"]["reason"] == "Already running."
    stopped = _section(_screen(show={**SHOW, "status": "verified"}, health=None, panels={}), "controls")
    assert stopped["lifecycle"]["start"] == {
        "allowed": True,
        "reason": "",
        "effect": "Starting router: Each request gets a model.",
    }
    assert stopped["lifecycle"]["stop"]["allowed"] is False
    needs = {**SHOW, "status": "verified", "missing_grants": ["llm.paid"]}
    start = _section(_screen(show=needs, health=None, panels={}), "controls")["lifecycle"]["start"]
    assert start["allowed"] is False
    assert start["reason"] == "Needs permissions first; grant them from a terminal (commands below)."
    off = _section(
        _screen(show={**SHOW, "status": "verified", "mode": "disabled"}, health=None, panels={}), "controls"
    )["lifecycle"]["start"]
    assert off["reason"] == "Start mode is Disabled: set it to Manual or Auto first."
    plain = {**SHOW, "status": "verified", "effects": {"start": "", "stop": ""}}
    generic = _section(_screen(show=plain, health=None, panels={}), "controls")["lifecycle"]
    assert generic["start"]["effect"] == "Starting router: its hooks, schedules and actions become active."
    assert (
        generic["stop"]["effect"]
        == "Stopping router: its hooks, schedules and actions end until it starts again."
    )


def test_h6_wp3_f_privileged_changes_are_commands_never_buttons() -> None:
    needs = {**SHOW, "status": "verified", "missing_grants": ["llm.paid"], "granted": ["hermes.hooks"]}
    commands = _section(_screen(show=needs, health=None, panels={}), "controls")["commands"]
    assert {
        "what": "Grant: Use paid models (llm.paid)",
        "command": PREFIX + "module grant router --capability llm.paid",
    } in commands
    assert {
        "what": "Revoke a permission",
        "command": PREFIX + "module revoke router --capability CAPABILITY",
    } in commands
    assert not any("remove" in c["command"] for c in commands)  # bundled: removed with Signalbox only
    git = {**SHOW, "source": {"kind": "git", "url": "https://example.org/x.git", "ref": "abc"}}
    more = [c["command"] for c in _section(_screen(show=git), "controls")["commands"]]
    assert PREFIX + "module check_updates" in more
    assert PREFIX + "module preview router --ref REF" in more
    assert PREFIX + "module remove router" in more


def test_h6_wp3_g_status_fields_and_panels_read_as_labelled_fields() -> None:
    status = _section(_screen(), "status")
    fields = {f["label"]: f["value"] for f in status["fields"]}
    assert fields == {
        "State": "Running",
        "Health": "ok",
        "Start mode": "Starts with Hermes",
        "Version": "0.4.0",
        "Hosted by process": "4242",
    }
    (panel,) = status["panels"]
    assert panel["name"] == "router.status" and panel["summary"] == "router reports:"
    assert {"label": "Hard stop", "value": "no"} in panel["fields"]
    assert {"label": "Recent", "value": "none"} in panel["fields"]
    stopped = _section(_screen(show={**SHOW, "status": "verified"}, health=None, panels={}), "status")
    assert stopped["panels"] == [{"name": "router.status", "text": "Shown while the module runs."}]
    broken = _section(_screen(panels={"router.status": SignalboxError("panel failed")}), "status")
    assert broken["panels"] == [{"name": "router.status", "error": "panel failed"}]


def test_h6_wp3_h_results_say_plainly_what_is_not_there_yet() -> None:
    screen = _screen()
    section = _section(screen, "results")
    assert section["available"] is False and section["text"].endswith(".")
    assert _section(screen, "log")["available"] is True  # H6 WP4 fills the Log section


def test_h6_wp3_i_module_written_text_leaves_without_control_characters() -> None:
    hostile = "x\x1b[2J\u202ey\r\nz"
    screen = _screen(
        show={**SHOW, "effects": {"start": hostile, "stop": hostile}},
        panels={"router.status": {hostile: hostile}},
        health={"ok": False, "detail": hostile},
    )
    text = str(screen)
    for bad in ("\x1b", "\u202e", "\r"):
        assert bad not in text


def test_h6_wp3_j_any_shape_gives_a_screen_never_an_exception() -> None:
    for junk in (None, [], "x", 3, {"settings": "x"}, {"actions": [None, 1]}):
        screen = dashboard.module_screen(
            "router", show=junk, settings=junk, actions=junk, health=junk, panels=junk
        )  # type: ignore[arg-type]
        assert [s["key"] for s in screen["sections"]] == [
            "configuration",
            "controls",
            "status",
            "results",
            "log",
        ]


# --- the core screen ---------------------------------------------------------------------------------------

CONFIG = {
    "data_dir": "C:/data",
    "data_dir_source": "Hermes plugin data folder",
    "config_file": "C:/data/config.toml",
    "api": {"enabled": True, "port": 0},
    "log": {"level": "INFO"},
    "host": {"profile": "auto"},
    "hosting": {"here": False, "pid": 4242},
    "tools": {"git": "C:/Git/git.exe"},
}
LIST = [
    {"id": "router", "status": "active"},
    {"id": "meter", "status": "failed"},
    {"id": "inbox", "status": "verified"},
]
VERIFY = {"ok": True, "records": 92, "first_bad_seq": None, "reason": ""}
HOST = {"platform": "win32", "cpu_count": 20, "ram_bytes": 68333879296, "profile_name": "workstation"}
TAIL = [
    {
        "seq": 91,
        "ts": "2026-11-30T17:05:00+00:00",
        "actor": "dashboard",
        "action": "module.activated",
        "module": "router",
        "detail": {},
        "hash": "h1",
    },
    {
        "seq": 92,
        "ts": "2026-11-30T17:06:00+00:00",
        "actor": "cli",
        "action": "policy.granted",
        "module": "meter",
        "detail": {"capability": "llm.paid"},
        "hash": "h2",
    },
]
REPORTS = {"health": {"summary": {"headline": "1 module failed"}}, "usage": SignalboxError("not running")}


def _core(**over: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "config": CONFIG,
        "modules": LIST,
        "verify": VERIFY,
        "host": HOST,
        "tail": TAIL,
        "reports": REPORTS,
    }
    args.update(over)
    return dashboard.core_screen(**args)


def test_h6_wp3_k_core_screen_summary_and_sections() -> None:
    screen = _core()
    assert screen["summary"] == (
        "Signalbox core: modules hosted by process 4242. Audit chain verified (92 records). "
        "1 of 3 modules running, 1 failed."
    )
    assert [s["key"] for s in screen["sections"]] == ["configuration", "controls", "status", "results", "log"]
    broken = _core(verify={"ok": False, "records": 92, "first_bad_seq": 40, "reason": "hash mismatch"})
    assert "Audit chain broken at record 40: hash mismatch." in broken["summary"]
    nobody = _core(config={**CONFIG, "hosting": {"here": False, "pid": None}})
    assert nobody["summary"].startswith("Signalbox core: no process hosts the modules.")


def test_h6_wp3_l_core_configuration_status_results_and_log() -> None:
    screen = _core()
    conf = _section(screen, "configuration")
    rows = {r["label"]: r["value"] for r in conf["rows"]}
    assert rows["Data folder"] == "C:/data (Hermes plugin data folder)"
    assert rows["Control API"] == "on" and rows["Log level"] == "INFO" and rows["Host profile"] == "auto"
    assert conf["file"] == "C:/data/config.toml"
    status = {f["label"]: f["value"] for f in _section(screen, "status")["fields"]}
    assert status["Audit chain"] == "verified, 92 records"
    assert status["Modules"] == "1 running, 1 failed, 3 in all"
    assert status["Machine"] == "workstation: 20 CPUs, 64 GB memory"
    reports = _section(screen, "results")["reports"]
    assert reports[0] == {"kind": "health", "title": "Health", "headline": "1 module failed"}
    assert reports[1] == {"kind": "usage", "title": "Usage", "error": "not running"}
    log = _section(screen, "log")["records"]
    assert log[0]["text"] == "CLI granted meter the permission to use paid models"  # newest first
    assert log[0]["when"] and log[1]["text"] == "Dashboard started router"
    assert all("hash" not in r and "seq" not in r for r in log)
    commands = [c["command"] for c in _section(screen, "controls")["commands"]]
    for command in commands:  # every printed command parses as written
        cli._parser("hermes signalbox").parse_args(command.split()[2:])


# --- routes ------------------------------------------------------------------------------------------------


def test_h6_wp3_m_screen_route_serves_a_running_and_a_stopped_module(api: Any, core: Core) -> None:
    stopped = asyncio.run(api.module_screen("sick"))
    assert stopped["summary"].startswith("sick 0.1.0: ")
    core.run("module", "activate", {"id": "sick"}, actor="t")
    running = asyncio.run(api.module_screen("sick"))
    status = _section(running, "status")
    assert status["panels"][0]["name"] == "sick.status" and "fields" in status["panels"][0]
    assert core.manager.info("sick").status.value == "active"  # the health read stopped nothing (A-7)
    peek = next(a for a in _section(running, "controls")["actions"] if a["name"] == "peek")
    assert peek["button"] is True
    with pytest.raises(HTTPException) as bad:
        asyncio.run(api.module_screen("../x"))
    assert bad.value.status_code == 400


def test_h6_wp3_n_read_only_action_route_runs_reads_and_refuses_changes(api: Any, core: Core) -> None:
    core.run("module", "activate", {"id": "sick"}, actor="t")
    reply = asyncio.run(api.module_read_action("sick", "peek"))
    assert reply["result"] == {"seen": 3, "last_run": None}
    assert {"label": "Seen", "value": "3"} in reply["view"]["fields"]
    with pytest.raises(HTTPException) as refused:
        asyncio.run(api.module_read_action("sick", "poke"))  # changes state: refused by the core itself
    assert refused.value.status_code == 400 and "not read-only" in refused.value.detail
    with pytest.raises(HTTPException):
        asyncio.run(api.module_read_action("sick", "Bad Name"))
    assert ("GET", "/modules/{module_id}/actions/{action}") in api.router.order


def test_h6_wp3_o_core_route(api: Any, core: Core) -> None:
    screen = asyncio.run(api.core_screen())
    assert screen["summary"].startswith("Signalbox core: ")
    assert [s["key"] for s in screen["sections"]] == ["configuration", "controls", "status", "results", "log"]


def test_h6_wp3_o_with_the_api_off_the_core_route_says_so_instead_of_an_empty_screen(
    core: Core, server: ControlServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hermes_signalbox.api import ApiUnavailable

    class Off:
        def request(self, noun: str, verb: str, params: dict[str, Any]) -> Any:
            raise ApiUnavailable("no running daemon")

    api = _load_api(core, server, monkeypatch, client=Off())
    for call in (api.core_screen(), api.module_screen("sick"), api.module_read_action("sick", "peek")):
        with pytest.raises(HTTPException) as off:
            asyncio.run(call)
        assert off.value.status_code == 503


def test_h6_wp3_p_the_dashboard_serves_reads_only_more(server: ControlServer) -> None:
    assert ("config", "show") in DASHBOARD_OPS and ("module", "actions") in DASHBOARD_OPS
    for privileged in (
        ("module", "grant"),
        ("module", "revoke"),
        ("module", "install"),
        ("module", "update"),
        ("module", "remove"),
        ("module", "preview"),
    ):
        assert server.actor_for(*privileged, {"id": "sick"}) is None, privileged
    # a module action that changes state still runs as the model actor, which the core limits to reads
    assert server.actor_for("module", "action", {"id": "sick", "action": "poke"}) == "hermes"
