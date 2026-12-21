"""H6 WP10a (ADR-0019): the dashboard changes configuration through the change path.

The module screen offers the module's settings, permissions and start mode as a form, and each module change
action as a form. Nothing is applied while it is edited: the pending changes are checked first (``change
check``), the checks are shown, and Apply consents to exactly those checks (``change apply``); a high finding
needs "Apply anyway" with a reason, a critical one leaves no Apply. Each applied change has an Undo, and
"Finish and review" ends the configuration session with its security recap.

The routes go through the dashboard profile of the control API, which now serves the change operations and
records them as ``dashboard``. It still serves no grant, revoke, removal or setting directly: those are
changes, so they arrive only as a check that a person then applies.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sy_testing import write_module

from hermes_signalbox.api import DASHBOARD_OPS, ControlServer
from hermes_signalbox.core import Core
from hermes_signalbox.hermes import dashboard

ROOT = Path(__file__).resolve().parents[2]

KNOB = """
    class Mod:
        def __init__(self):
            self.ctx = None
            self.level = None
            self.label = ""
        def activate(self, ctx):
            self.ctx = ctx
            self.level = ctx.config.get("level", 3)
            ctx.register_action("rename", self.rename, params={"label": str})
            ctx.register_action("peek", self.peek, read_only=True)
        def rename(self, label):
            self.label = label
            return {"label": label}
        def peek(self):
            return {"label": self.label}
        def deactivate(self):
            self.ctx = None
        def health(self):
            return (self.ctx is not None, "ok")
"""

KNOB_TOML = """
[actions.rename]
meaning = "Give the knob a label."
changes_state = true
args.label = { type = "string", meaning = "The label.", required = true }

[actions.peek]
meaning = "Read the label."
changes_state = false
model = true

[settings.level]
type = "integer"
default = 3
minimum = 1
maximum = 10
meaning = "How much."

[settings.colour]
type = "string"
default = "red"
choices = ["red", "green"]
meaning = "Which colour."

[settings.loud]
type = "boolean"
default = false
meaning = "Whether it is loud."

[settings.tags]
type = "list"
default = []
meaning = "Tags."

[settings.webhook]
type = "string"
default = ""
sensitive = true
meaning = "A webhook address; shown only as set or not set."
"""


class HTTPException(Exception):
    def __init__(self, status_code: int, detail: str = "") -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class _Router:
    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], Any] = {}

    def _add(self, method: str, path: str, dependencies: Any) -> Any:
        def deco(fn: Any) -> Any:
            self.routes[(method, path)] = dependencies
            return fn

        return deco

    def get(self, path: str) -> Any:
        return self._add("GET", path, None)

    def post(self, path: str, dependencies: Any = None) -> Any:
        return self._add("POST", path, dependencies)


class _Request:
    def __init__(self, body: Any = None) -> None:
        self._body = body
        self.headers = types.SimpleNamespace(getlist=lambda name: [], get=lambda name, default=None: default)

    async def json(self) -> Any:
        return self._body


@pytest.fixture(autouse=True)
def _no_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SIGNALBOX_DATA_DIR", raising=False)


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    root = tmp_path / "modules"
    d = write_module(root, "knob", KNOB, request=("fs.read", "schedule"))
    toml = (d / "module.toml").read_text(encoding="utf-8")
    toml = toml.replace("[contributes]\n", '[contributes]\ncommands = ["rename", "peek"]\n')
    toml = toml.replace("[contributes]", 'optional = ["schedule"]\n[contributes]', 1)
    (d / "module.toml").write_text(toml + KNOB_TOML, encoding="utf-8")
    u = write_module(root, "user")
    (u / "module.toml").write_text(
        (u / "module.toml").read_text(encoding="utf-8") + 'depends_on = ["knob"]\n', encoding="utf-8"
    )
    with Core(data_dir=tmp_path / "data", trusted_roots=[root], module_roots=[root], hosting=True) as c:
        c.run("module", "grant", {"id": "knob", "capability": "fs.read"}, actor="t")
        c.run("module", "activate", {"id": "knob"}, actor="t")
        c.run("change", "finish", {}, actor="t")
        yield c


@pytest.fixture
def server(core: Core) -> Iterator[ControlServer]:
    made = ControlServer(core, port=0, profile="dashboard")
    yield made
    made._httpd.server_close()


@pytest.fixture
def api(core: Core, server: ControlServer, monkeypatch: pytest.MonkeyPatch) -> Any:
    fastapi = types.ModuleType("fastapi")
    fastapi.APIRouter = _Router  # type: ignore[attr-defined]
    fastapi.HTTPException = HTTPException  # type: ignore[attr-defined]
    fastapi.Depends = lambda fn: fn  # type: ignore[attr-defined]
    fastapi.Request = object  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fastapi", fastapi)
    monkeypatch.setenv("SIGNALBOX_DATA_DIR", str(core.data_dir))
    calls: list[tuple[str, str, str]] = []

    class Client:
        def request(self, noun: str, verb: str, params: dict[str, Any]) -> Any:
            actor = server.actor_for(noun, verb, params)  # the restricted profile decides, as in Hermes
            assert actor is not None, f"the dashboard profile does not serve '{noun} {verb}'"
            calls.append((noun, verb, actor))
            return core.run(noun, verb, params, actor=actor)

    monkeypatch.setattr("hermes_signalbox.api.ApiClient.from_data_dir", lambda d: Client())
    spec = importlib.util.spec_from_file_location("sy_dashboard_wp10", ROOT / "dashboard" / "plugin_api.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.calls = calls
    return mod


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def check(api: Any, op: str, args: dict[str, Any]) -> Any:
    return run(api.change_check(_Request({"op": op, "args": args})))


def level(core: Core) -> Any:
    return core.manager._entry("knob").instance.level


# --- the control API's dashboard profile -------------------------------------------------------------------


def test_h6_wp10_the_dashboard_profile_serves_the_change_operations_as_the_dashboard(
    server: ControlServer,
) -> None:
    for verb in ("check", "apply", "undo", "list", "recap", "finish", "undo_session"):
        assert ("change", verb) in DASHBOARD_OPS
        params = {"op": "config set", "args": {}} if verb == "check" else {}
        assert server.actor_for("change", verb, params) == "dashboard"


def test_h6_wp10_grants_settings_and_removal_still_arrive_only_as_a_checked_change(
    server: ControlServer,
) -> None:
    for noun, verb in (("module", "grant"), ("module", "revoke"), ("module", "remove"), ("config", "set")):
        assert (noun, verb) not in DASHBOARD_OPS
        assert server.actor_for(noun, verb, {"id": "knob"}) is None
    # and a removal cannot be checked from the dashboard either, so it cannot be applied there
    assert server.actor_for("change", "check", {"op": "module remove", "args": {"id": "knob"}}) is None
    assert server.actor_for("change", "check", {"op": "module grant", "args": {}}) == "dashboard"


# --- the routes --------------------------------------------------------------------------------------------


def test_h6_wp10_a_setting_is_checked_then_applied_as_the_dashboard(api: Any, core: Core) -> None:
    checked = check(api, "config set", {"module": "knob", "key": "level", "value": "6"})
    assert checked["next"] == "apply" and checked["summary"] == "Set knob's level from its default to 6."
    assert level(core) == 3  # a check changes nothing
    applied = run(api.change_apply(_Request({"check_id": checked["check_id"]})))
    assert applied["change"]["applied"] and level(core) == 6
    assert [c for c in api.calls if c[0] == "change"] == [
        ("change", "check", "dashboard"),
        ("change", "apply", "dashboard"),
    ]
    record = core.run("change", "list", {}, actor="cli")["changes"][0]
    assert record["actor"] == "dashboard"


def test_h6_wp10_a_high_finding_needs_apply_anyway_with_a_reason(api: Any, core: Core) -> None:
    core.run("module", "activate", {"id": "user"}, actor="t")  # user declares that it needs knob
    checked = check(api, "module deactivate", {"id": "knob"})
    assert checked["next"] == "apply anyway"
    for consent in ({}, {"apply_anyway": True, "reason": ""}):
        with pytest.raises(HTTPException) as refused:
            run(api.change_apply(_Request({"check_id": checked["check_id"], **consent})))
        assert refused.value.status_code == 400
    assert core.manager.info("knob").status.value == "active"
    again = check(api, "module deactivate", {"id": "knob"})
    applied = run(
        api.change_apply(
            _Request({"check_id": again["check_id"], "apply_anyway": True, "reason": "testing the page"})
        )
    )
    assert applied["change"]["consent"] == "apply anyway"
    assert core.manager.info("knob").status.value != "active"


def test_h6_wp10_a_change_action_goes_through_the_check_and_runs_as_the_dashboard(
    api: Any, core: Core
) -> None:
    checked = check(api, "module action", {"id": "knob", "action": "rename", "args": {"label": "big"}})
    run(api.change_apply(_Request({"check_id": checked["check_id"]})))
    assert core.manager._entry("knob").instance.label == "big"


def test_h6_wp10_undo_and_the_session_recap_from_the_dashboard(api: Any, core: Core) -> None:
    checked = check(api, "config set", {"module": "knob", "key": "level", "value": "6"})
    applied = run(api.change_apply(_Request({"check_id": checked["check_id"]})))
    listed = run(api.changes())
    assert listed["changes"][0]["id"] == applied["change"]["id"]
    recap = run(api.change_finish())
    assert recap["session"] and [c["summary"] for c in recap["changes"]] == [
        "Set knob's level from its default to 6."
    ]
    assert recap["view"]["title"].startswith("Configuration session")
    run(api.change_undo(applied["change"]["id"], _Request({})))
    assert level(core) == 3
    again = run(api.change_recap(recap["session"]))
    assert again["changes"][0]["undone"] is True


@pytest.mark.parametrize(
    "body",
    [
        {"op": "module remove", "args": {"id": "knob"}},  # not offered on this page
        {"op": "audit ack", "args": {}},  # not a change
        {"op": "config set", "args": "level=6"},  # args must be an object
        {"op": 5, "args": {}},
        ["config set"],
    ],
)
def test_h6_wp10_a_check_the_page_does_not_offer_is_refused_before_the_core(api: Any, body: Any) -> None:
    with pytest.raises(HTTPException) as refused:
        run(api.change_check(_Request(body)))
    assert refused.value.status_code == 400
    assert not [c for c in api.calls if c[0] == "change"]


@pytest.mark.parametrize("bad", ["../x", "ABC", "12345678901234567", ""])
def test_h6_wp10_ids_in_the_address_are_checked(api: Any, bad: str) -> None:
    with pytest.raises(HTTPException):
        run(api.change_undo(bad, _Request({})))
    with pytest.raises(HTTPException):
        run(api.change_recap(bad))


def test_h6_wp10_every_change_route_is_a_guarded_write(api: Any) -> None:
    from hermes_signalbox.api import DASHBOARD_CHANGES

    assert api._PAGE_CHANGES == DASHBOARD_CHANGES  # the page and the core accept the same changes
    routes = api.router.routes
    for path in (
        "/change/check",
        "/change/apply",
        "/change/undo/{change_id}",
        "/change/finish",
        "/change/undo_session/{session_id}",
    ):
        assert routes[("POST", path)], path  # the Sec-Fetch-Site guard
    assert ("GET", "/changes") in routes and ("GET", "/change/recap") in routes


# --- the screen data ---------------------------------------------------------------------------------------


def _screen_of(core: Core) -> dict[str, Any]:
    show = core.run("module", "show", {"id": "knob"}, actor="cli")
    return dashboard.module_screen(
        "knob",
        show=show,
        settings=core.run("config", "show", {"module": "knob"}, actor="cli"),
        actions=core.run("module", "actions", {"id": "knob"}, actor="cli"),
        health={"ok": True, "detail": ""},
        panels={},
    )


def _section(screen: dict[str, Any], key: str) -> dict[str, Any]:
    return next(s for s in screen["sections"] if s["key"] == key)


def test_h6_wp10_each_setting_says_how_it_is_edited(core: Core) -> None:
    rows = {r["key"]: r for r in _section(_screen_of(core), "configuration")["rows"]}
    assert rows["level"]["edit"] == {"kind": "number", "value": "3", "minimum": 1, "maximum": 10}
    assert rows["colour"]["edit"] == {"kind": "choice", "value": "red", "choices": ["red", "green"]}
    assert rows["loud"]["edit"] == {"kind": "boolean", "value": "false"}
    assert rows["tags"]["edit"] == {"kind": "list", "value": ""}
    assert rows["webhook"]["edit"] is None
    assert "by hand" in rows["webhook"]["edit_reason"]


def test_h6_wp10_permissions_and_start_mode_are_offered(core: Core) -> None:
    section = _section(_screen_of(core), "configuration")
    assert [(p["capability"], p["granted"]) for p in section["permissions"]] == [
        ("fs.read", True),
        ("schedule", False),
    ]
    assert section["mode"]["value"] == "manual"
    assert [c["key"] for c in section["mode"]["choices"]] == ["auto", "manual", "disabled"]
    assert "restarts" in section["note"]


def test_h6_wp10_a_change_action_has_a_form_while_the_module_runs(core: Core) -> None:
    actions = {a["name"]: a for a in _section(_screen_of(core), "controls")["actions"]}
    assert actions["rename"]["form"] is True and actions["rename"]["reason"] == ""
    assert actions["peek"]["form"] is False and actions["peek"]["button"] is True
    core.run("module", "deactivate", {"id": "knob"}, actor="t")
    actions = {a["name"]: a for a in _section(_screen_of(core), "controls")["actions"]}
    assert actions["rename"]["form"] is False and actions["rename"]["reason"] == "The module is not running."
