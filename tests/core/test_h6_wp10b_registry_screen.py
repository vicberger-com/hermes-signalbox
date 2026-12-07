"""H6 WP10b (ADR-0019): the resources registry on the dashboard, as in the approved mockup
(``docs/qa/h6-config-mockup.html``): the catalog and staged imports, the models with their state, the pools in
order with who uses them, and the router's paid-models card. Every control only adds a pending change to the
WP10a change form, so each one is checked first and applied by the person, like any other change.

Data and view are tested together: the screen data comes from ``hermes_signalbox.hermes.dashboard``, and the
view runs the real ``dashboard/dist/index.js`` under Node (``tests/fixtures/dashboard_harness.js``).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sy_dashboard import by_marker as _by
from sy_dashboard import loaded, render
from sy_dashboard import markers as _markers
from sy_dashboard import text_of as _text

from hermes_signalbox.core import BUILTIN_MODULES, Core
from hermes_signalbox.hermes import dashboard

CATALOG = {
    "resources": [
        {
            "id": "openrouter/m1:free",
            "kind": "model",
            "provider": "openrouter",
            "name": "m1",
            "cost_class": "free",
            "tags": ["tools"],
            "limits": {"context": 1000000},
        },
        {
            "id": "openrouter/m2:free",
            "kind": "model",
            "provider": "openrouter",
            "name": "m2",
            "cost_class": "free",
            "tags": ["tools", "vision"],
            "limits": {"context": 262144},
        },
        {
            "id": "openrouter/m3",
            "kind": "model",
            "provider": "openrouter",
            "name": "m3",
            "cost_class": "paid",
            "tags": [],
            "limits": {"context": 128000},
        },
    ]
}
BUNDLED = [Path(BUILTIN_MODULES)]


@pytest.fixture(autouse=True)
def _no_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SIGNALBOX_DATA_DIR", raising=False)


def res(c: Core, action: str, **args: Any) -> Any:
    return c.run("module", "action", {"id": "resources", "action": action, "args": args}, actor="t")


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps(CATALOG), encoding="utf-8")
    with Core(data_dir=tmp_path / "data", trusted_roots=BUNDLED, module_roots=BUNDLED, hosting=True) as c:
        for cap in ("fs.read", "ui.panel"):
            c.run("module", "grant", {"id": "resources", "capability": cap}, actor="t")
        c.run("module", "activate", {"id": "resources"}, actor="t")
        res(c, "import_apply", import_id=res(c, "import_file", path=str(catalog))["import_id"])
        res(c, "pool_create", name="main-free")
        res(c, "set_state", id="openrouter/m1:free", state="auto")
        res(c, "pool_add", pool="main-free", id="openrouter/m1:free", priority=10)
        res(c, "pool_add", pool="main-free", id="openrouter/m2:free", priority=20)
        res(c, "bind", consumer="main", pool="main-free")
        for cap in ("hermes.hooks", "llm.free", "ui.panel"):
            c.run("module", "grant", {"id": "router", "capability": cap}, actor="t")
        c.run("module", "activate", {"id": "router"}, actor="t")
        yield c


def registry_of(c: Core) -> dict[str, Any]:
    return dashboard.registry_view(
        models=res(c, "list", limit=1000),
        pools=res(c, "pools"),
        status=c.run("module", "panel", {"id": "resources", "panel": "resources.status"}, actor="t"),
        router=c.run("module", "action", {"id": "router", "action": "status", "args": {}}, actor="t"),
        router_show=c.run("module", "show", {"id": "router"}, actor="t"),
    )


def screen_of(c: Core) -> dict[str, Any]:
    return dashboard.module_screen(
        "resources",
        show=c.run("module", "show", {"id": "resources"}, actor="t"),
        settings=c.run("config", "show", {"module": "resources"}, actor="t"),
        actions=c.run("module", "actions", {"id": "resources"}, actor="t"),
        health={"ok": True, "detail": ""},
        panels={},
        registry=registry_of(c),
    )


# --- the module's pools answer and the screen data ----------


def test_h6_wp10b_pools_lists_each_pool_s_models_in_order(core: Core) -> None:
    [pool] = res(core, "pools")["pools"]
    assert pool["models"] == [
        {"id": "openrouter/m1:free", "priority": 10},
        {"id": "openrouter/m2:free", "priority": 20},
    ]
    assert pool["members"] == 2  # unchanged: the count stays for existing readers


def test_h6_wp10b_the_registry_says_what_is_there_in_words(core: Core) -> None:
    reg = registry_of(core)
    assert reg["catalog"]["text"] == "3 models in the registry, 1 switched on, in 1 pool."
    rows = {m["id"]: m for m in reg["models"]}
    assert rows["openrouter/m1:free"] == {
        "id": "openrouter/m1:free",
        "cost": "free",
        "can": "tools",
        "context": "1,000,000",
        "state": "auto",
        "pools": ["main-free"],
        "note": "",
    }
    assert rows["openrouter/m2:free"]["note"] == "in a pool, but off"
    assert rows["openrouter/m3"]["cost"] == "paid"
    assert [m["id"] for m in reg["models"]][:2] == [
        "openrouter/m1:free",
        "openrouter/m2:free",
    ]  # on, then pooled
    assert reg["states"] == [
        {"key": "auto", "label": "Auto"},
        {"key": "manual", "label": "Manual"},
        {"key": "disabled", "label": "Off"},
    ]


def test_h6_wp10b_pools_show_their_models_in_order_and_who_uses_them(core: Core) -> None:
    [pool] = registry_of(core)["pools"]
    assert pool["name"] == "main-free" and pool["consumers"] == ["main"]
    assert [(m["id"], m["priority"], m["state"]) for m in pool["models"]] == [
        ("openrouter/m1:free", 10, "auto"),
        ("openrouter/m2:free", 20, "disabled"),
    ]
    assert pool["warning"] == ""


def test_h6_wp10b_the_paid_card_says_what_is_missing(core: Core) -> None:
    paid = registry_of(core)["paid"]
    assert paid == {
        "consumer": "main",
        "granted": False,
        "rule": "",
        "budget": 0,
        "tiers": ["T1", "T2", "T3", "T4", "T5"],
        "text": "Paid models are not allowed for main: the router has no llm.paid permission, "
        "no paid rule for "
        "main and a daily budget of 0.",
    }


def test_h6_wp10b_only_the_resources_screen_carries_the_registry(core: Core) -> None:
    conf = next(s for s in screen_of(core)["sections"] if s["key"] == "configuration")
    assert conf["registry"]["catalog"]["text"].startswith("3 models")
    other = dashboard.module_screen("router", show={}, settings={}, actions={}, health=None, panels={})
    assert "registry" not in next(s for s in other["sections"] if s["key"] == "configuration")


def test_h6_wp10b_a_registry_that_cannot_be_read_says_so() -> None:
    from hermes_signalbox.errors import SignalboxError

    reg = dashboard.registry_view(
        models=SignalboxError("module 'resources' is not running"),
        pools={},
        status={},
        router={},
        router_show={},
    )
    assert reg["error"] == "module 'resources' is not running"


# --- the view ----------


def view(core: Core, **scenario: Any) -> dict[str, Any]:
    edits = scenario.pop("edits", {})
    state = [loaded(screen_of(core)), None, None, {}, "", None, edits, None, "", None, None, False, {}]
    return render(view="ModuleScreen", props={"id": "resources"}, state=state, **scenario)


def edits_after(out: dict[str, Any], n: int = 0) -> dict[str, Any]:
    return next(v for i, v in out["clicks"][n]["sets"] if i == 6)


def test_h6_wp10b_v_the_registry_is_laid_out_as_in_the_mockup(core: Core) -> None:
    tree = view(core)["tree"]
    reg = _by(tree, "registry")
    text = _text(reg)
    assert "3 models in the registry, 1 switched on, in 1 pool." in text
    assert _by(reg, "state-openrouter/m1:free")["props"]["value"] == "auto"
    assert "in a pool, but off" in _text(_by(reg, "model-openrouter/m2:free"))
    assert _by(reg, "prio-main-free-openrouter/m1:free")["props"]["value"] == "10"
    assert _by(reg, "bind-main-free")["props"]["value"] == "main"
    assert "Paid models are not allowed for main" in _text(_by(reg, "paid"))


def test_h6_wp10b_v_switching_a_model_on_is_a_pending_change(core: Core) -> None:
    out = view(
        core,
        clicks=[
            {"target": "state-openrouter/m2:free", "event": "onChange", "arg": {"target": {"value": "auto"}}}
        ],
    )
    change = edits_after(out)["res:state:openrouter/m2:free"]
    assert change["op"] == "module action"
    assert change["args"] == {
        "id": "resources",
        "action": "set_state",
        "args": {"id": "openrouter/m2:free", "state": "auto"},
    }
    assert out["clicks"][0]["fetches"] == []


def test_h6_wp10b_v_pool_order_removal_adding_and_binding_are_pending_changes(core: Core) -> None:
    out = view(
        core,
        clicks=[
            {
                "target": "prio-main-free-openrouter/m2:free",
                "event": "onChange",
                "arg": {"target": {"value": "5"}},
            },
            {"target": "poolrm-main-free-openrouter/m1:free"},
            {
                "target": "pooladd-main-free",
                "event": "onChange",
                "arg": {"target": {"value": "openrouter/m3"}},
            },
            {"target": "bind-main-free", "event": "onChange", "arg": {"target": {"value": ""}}},
        ],
    )
    prio = edits_after(out, 0)["res:pool:main-free:openrouter/m2:free"]
    assert prio["args"]["action"] == "pool_add"
    assert prio["args"]["args"] == {"pool": "main-free", "id": "openrouter/m2:free", "priority": "5"}
    gone = edits_after(out, 1)["res:pool:main-free:openrouter/m1:free"]
    assert gone["args"]["action"] == "pool_remove"
    added = edits_after(out, 2)["res:pool:main-free:openrouter/m3"]
    assert added["args"]["args"] == {"pool": "main-free", "id": "openrouter/m3"}
    unbind = edits_after(out, 3)["res:bind:main"]
    assert unbind["args"] == {"id": "resources", "action": "unbind", "args": {"consumer": "main"}}


def test_h6_wp10b_v_a_new_pool_is_a_pending_change(core: Core) -> None:
    # the name typed into the new-pool field is a draft, as an action form's values are (WP10a)
    state = [
        loaded(screen_of(core)),
        None,
        None,
        {},
        "",
        None,
        {},
        None,
        "",
        None,
        None,
        False,
        {"#pool": {"name": "paid-fallback"}},
    ]
    out = render(view="ModuleScreen", props={"id": "resources"}, state=state, clicks=[{"target": "pool-new"}])
    change = edits_after(out)["res:pool_create:paid-fallback"]
    assert change["args"] == {"id": "resources", "action": "pool_create", "args": {"name": "paid-fallback"}}


def test_h6_wp10b_v_the_paid_card_changes_go_to_the_router(core: Core) -> None:
    out = view(
        core,
        clicks=[
            {"target": "paid-grant", "event": "onChange", "arg": {"target": {"checked": True}}},
            {"target": "paid-rule", "event": "onChange", "arg": {"target": {"value": "T3"}}},
            {"target": "paid-budget", "event": "onChange", "arg": {"target": {"value": "25"}}},
        ],
    )
    grant = edits_after(out, 0)["router:grant"]
    assert grant == {
        "op": "module grant",
        "args": {"id": "router", "capability": "llm.paid"},
        "label": "Let the router use paid models (llm.paid)",
    }
    rule = edits_after(out, 1)["router:rule"]
    assert rule["args"] == {
        "id": "router",
        "action": "rule_add",
        "args": {"consumer": "main", "min_tier": "T3"},
    }
    budget = edits_after(out, 2)["router:budget"]
    assert budget["args"] == {"id": "router", "action": "budget", "args": {"paid_requests_per_day": "25"}}


def test_h6_wp10b_v_a_staged_import_can_be_applied_or_discarded(core: Core) -> None:
    staged = res(core, "import_file", path=str(Path(core.data_dir).parent / "catalog.json"))["import_id"]
    tree = view(core)["tree"]
    assert f"importapply-{staged}" in _markers(tree, "importapply-")
    out = view(core, clicks=[{"target": f"importapply-{staged}"}, {"target": "import-again"}])
    applied = edits_after(out, 0)[f"res:import:{staged}"]
    assert applied["args"] == {"id": "resources", "action": "import_apply", "args": {"import_id": staged}}
    again = edits_after(out, 1)["res:import_preview"]
    assert again["args"] == {"id": "resources", "action": "import_preview", "args": {}}


# --- the route ----------


def test_h6_wp10b_the_resources_screen_route_reads_the_registry_through_the_dashboard_profile(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    import importlib.util
    import sys
    import types

    from hermes_signalbox.api import ControlServer

    class HTTPError(Exception):
        def __init__(self, status_code: int, detail: str = "") -> None:
            super().__init__(detail)
            self.status_code, self.detail = status_code, detail

    class Router:
        def get(self, path: str) -> Any:
            return lambda fn: fn

        def post(self, path: str, dependencies: Any = None) -> Any:
            return lambda fn: fn

    fastapi = types.ModuleType("fastapi")
    fastapi.APIRouter = Router  # type: ignore[attr-defined]
    fastapi.HTTPException = HTTPError  # type: ignore[attr-defined]
    fastapi.Depends = lambda fn: fn  # type: ignore[attr-defined]
    fastapi.Request = object  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fastapi", fastapi)
    monkeypatch.setenv("SIGNALBOX_DATA_DIR", str(core.data_dir))
    server = ControlServer(core, port=0, profile="dashboard")
    try:

        class Client:
            def request(self, noun: str, verb: str, params: dict[str, Any]) -> Any:
                actor = server.actor_for(noun, verb, params)
                assert actor is not None, f"the dashboard profile does not serve '{noun} {verb}'"
                return core.run(noun, verb, params, actor=actor)

        monkeypatch.setattr("hermes_signalbox.api.ApiClient.from_data_dir", lambda d: Client())
        root = Path(__file__).resolve().parents[2]
        spec = importlib.util.spec_from_file_location(
            "sy_dashboard_wp10b", root / "dashboard" / "plugin_api.py"
        )
        assert spec and spec.loader
        api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(api)
        shown = asyncio.run(api.module_screen("resources"))
        conf = next(s for s in shown["sections"] if s["key"] == "configuration")
        assert conf["registry"]["catalog"]["text"] == "3 models in the registry, 1 switched on, in 1 pool."
        assert conf["registry"]["paid"]["consumer"] == "main"
        router = asyncio.run(api.module_screen("router"))
        assert "registry" not in next(s for s in router["sections"] if s["key"] == "configuration")
    finally:
        server._httpd.server_close()
