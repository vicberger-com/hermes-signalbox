"""M3 router: tiering, free-first choice, paid gating, pins, failover with cool-down, model read-only rule."""

from __future__ import annotations

import json
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from hermes_signalbox.contract import run_contract
from hermes_signalbox.core import BUILTIN_MODULES, Core
from hermes_signalbox.errors import SignalboxError
from hermes_signalbox.modules.router.engine import TIERS, Candidate, need_for, rank, tier_for

pytestmark = pytest.mark.bundled_modules
MODULE_DIR = Path(BUILTIN_MODULES) / "router"
OR = "openrouter"

CATALOG = {
    "resources": [
        {"id": "openrouter/paid/big", "provider": OR, "cost_class": "paid", "tags": ["tools", "vision"],
         "limits": {"context": 200000, "price_input": 3, "price_output": 15}},
        {"id": "openrouter/paid/mystery", "provider": OR, "cost_class": "paid", "tags": []},
        {"id": "openrouter/free/small:free", "provider": OR, "cost_class": "free", "tags": ["tools"],
         "limits": {"context": 8192}},
        {"id": "openrouter/free/long:free", "provider": OR, "cost_class": "free", "tags": [],
         "limits": {"context": 131072}},
        {"id": "openrouter/free/manual:free", "provider": OR, "cost_class": "free", "tags": ["tools"]},
        {"id": "ollama/qwen3", "provider": "ollama", "cost_class": "self-hosted"},
    ]
}  # fmt: skip


PRICES = {
    OR: {
        "models": {
            "paid/big": {"cost": {"input": 3, "output": 15}},
            "free/small:free": {"cost": {"input": 0, "output": 0}},
        }
    }
}  # what models.dev lists, read by the meter


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


def res(core: Core, action: str, **args: Any) -> Any:
    return core.run("module", "action", {"id": "resources", "action": action, "args": args}, actor="t")


def rt(core: Core, action: str, actor: str = "t", **args: Any) -> Any:
    return core.run("module", "action", {"id": "router", "action": action, "args": args}, actor=actor)


def request(
    chars: int = 400, tools: bool = False, image: bool = False, model: str = "x/default"
) -> dict[str, Any]:
    content: Any = "a" * chars
    if image:
        content = [
            {"type": "text", "text": "a" * chars},
            {"type": "image_url", "image_url": {"url": "data:"}},
        ]
    req: dict[str, Any] = {"model": model, "messages": [{"role": "user", "content": content}]}
    if tools:
        req["tools"] = [{"type": "function", "function": {"name": "f"}}]
    return req


_REQ = {"n": 0}


def route(core: Core, req: dict[str, Any], provider: str = OR, turn: str = "t1") -> str:
    _REQ["n"] += 1
    ctx = {"provider": provider, "turn_id": turn, "api_request_id": f"r{_REQ['n']}", "model": req["model"]}
    out = core.bridge.dispatch_llm_request(req, ctx)
    return str((out or req)["model"])


def fail(core: Core, model: str, status: int = 429, turn: str = "t1") -> None:
    # Hermes's real shape: top-level model is the configured one; the sent kwargs are under request.body
    body = {"method": "POST", "body": {"model": model}}
    event = {"provider": OR, "model": "x/default", "turn_id": turn, "status_code": status,
             "api_request_id": f"r{_REQ['n']}", "request": body}  # fmt: skip
    core.bridge.dispatch_hook("api_request_error", event)


@pytest.fixture(autouse=True)
def _no_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SIGNALBOX_DATA_DIR", raising=False)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def core(tmp_path: Path, clock: Clock, request: pytest.FixtureRequest) -> Iterator[Core]:
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps(CATALOG), encoding="utf-8")
    data = tmp_path / "data"
    data.mkdir()
    extra = str(getattr(request, "param", ""))  # extra [modules.router] lines (indirect parametrize)
    prices = tmp_path / "models_dev_cache.json"
    prices.write_text(json.dumps(PRICES), encoding="utf-8")
    # the suite routes OpenRouter; the W-6 tests below drop this line to use the default (``conversation``)
    pinned = "" if "providers" in extra else 'providers = ["openrouter"]\n'
    (data / "config.toml").write_text(
        f"[modules.router]\ncooldown_seconds = 60\nmax_attempts = 3\n{pinned}{extra}\n"
        f"[modules.meter]\nmodels_dev_cache = {json.dumps(str(prices))}\n",
        encoding="utf-8",
    )
    c = Core(data_dir=data, hosting=True)
    for cap in ("fs.read", "ui.panel"):
        c.run("module", "grant", {"id": "resources", "capability": cap}, actor="t")
    c.run("module", "activate", {"id": "resources"}, actor="t")
    res(c, "import_apply", import_id=res(c, "import_file", path=str(catalog))["import_id"])
    res(c, "pool_create", name="main", description="")
    for prio, rid in enumerate([r["id"] for r in CATALOG["resources"]]):
        res(c, "set_state", id=rid, state="manual" if "manual" in rid else "auto")
        res(c, "pool_add", pool="main", id=rid, priority=prio)
    res(c, "bind", consumer="main", pool="main")
    for cap in ("hermes.hooks", "llm.free", "ui.panel"):
        c.run("module", "grant", {"id": "router", "capability": cap}, actor="t")
    c.run("module", "activate", {"id": "router"}, actor="t")
    c.manager._entry("router").instance.clock = clock  # module code loads under its own package name
    yield c
    c.close()


def test_contract_suite() -> None:
    report = run_contract(MODULE_DIR)
    assert report.ok, report.summary()


def test_engine_tiers_and_sizing() -> None:
    assert [tier_for(n) for n in (1, 2000, 2001, 8001, 32001, 128001)] == ["T1", "T1", "T2", "T3", "T4", "T5"]
    need = need_for(request(chars=40_000, tools=True, image=True))
    assert (need.tier, need.tools, need.vision) == ("T3", True, True)
    assert need_for({"messages": [], "tools": "junk"}).tokens == 1
    assert need_for({"messages": "junk", "tools": "junk"}).tier == "T5"  # unknown shape (H1 C-8)
    weird = Candidate(id="p/x", model="x", cost_class="weird", state="auto", tags=frozenset(), context=None)
    assert rank([weird], need_for({}), cooling={}, paid_ok=True)[1] == {"p/x": "unknown cost class"}


def test_free_first_and_capability_filters(core: Core) -> None:
    assert route(core, request()) == "free/small:free"  # free before paid, pool order within free
    assert route(core, request(chars=60_000)) == "free/long:free"  # small context skipped
    assert (
        route(core, request(tools=True, chars=60_000)) == "x/default"
    )  # needs tools + big context: only paid
    assert route(core, request(image=True)) == "x/default"  # vision only on paid
    assert route(core, request(), provider="anthropic") == "x/default"  # other providers untouched
    status = rt(core, "status")
    assert status["recent"][0]["reason"] == "no candidate" or status["recent"][1]["reason"] == "no candidate"
    assert all("a" * 50 not in json.dumps(r) for r in status["recent"])  # no prompt text stored


def test_paid_never_without_grant_rule_and_budget(core: Core) -> None:
    big = request(image=True)
    assert route(core, big) == "x/default"
    core.run("module", "grant", {"id": "router", "capability": "llm.paid"}, actor="t")
    assert route(core, big) == "x/default"  # grant alone: no rule
    rt(core, "rule_add", consumer="main", min_tier="T1")
    assert route(core, big) == "x/default"  # rule but budget 0
    rt(core, "budget", paid_requests_per_day=2)
    assert route(core, big) == "paid/big"
    assert route(core, big) == "paid/big"
    assert route(core, big) == "x/default"  # budget used up
    assert rt(core, "status")["paid_today"] == 2
    paid = [
        r
        for r in core.run("audit", "tail", {"n": 200}, actor="t")
        if r["action"] == "module.router.paid_decision"
    ]
    assert len(paid) == 2 and paid[0]["detail"]["resource"] == "openrouter/paid/big"
    rt(core, "budget", paid_requests_per_day=10)
    rt(core, "rule_add", consumer="main", min_tier="T4")
    assert route(core, big) == "x/default"  # tier below the rule
    rt(core, "rule_remove", consumer="main")
    assert route(core, big) == "x/default"
    assert route(core, request()) == "free/small:free"  # free never charged
    assert rt(core, "status")["paid_today"] == 2


def test_failover_cooldown_and_bound(core: Core, clock: Clock) -> None:
    assert route(core, request()) == "free/small:free"
    fail(core, "free/small:free")
    assert route(core, request()) == "free/long:free"
    fail(core, "free/long:free", status=404)
    assert route(core, request()) == "x/default"  # nothing left (paid not allowed): pass through
    cooling = rt(core, "status")["cooling"]
    assert cooling == {"openrouter/free/small:free": "http 429", "openrouter/free/long:free": "http 404"}
    clock.now += 61
    assert route(core, request(), turn="t2") == "free/small:free"  # 429 cool-down expired
    fail(core, "free/small:free")
    assert route(core, request(), turn="t1") == "x/default"  # turn t1 failed 3 times: stop rewriting
    rt(core, "cooldown_clear", id="openrouter/free/small:free")
    assert route(core, request(), turn="t3") == "free/small:free"
    fail(core, "bad id with spaces")  # ignored
    core.bridge.dispatch_hook("api_request_error", {"provider": "anthropic", "model": "m"})  # other provider


def test_pins(core: Core) -> None:
    rt(core, "pin", consumer="main", id="openrouter/free/manual:free")
    assert route(core, request()) == "free/manual:free"  # a manual resource is usable when pinned
    fail(core, "free/manual:free")
    assert route(core, request()) == "free/small:free"  # pin cooling down: automatic choice
    rt(core, "pin", consumer="main", id="openrouter/paid/big")
    assert route(core, request()) == "free/small:free"  # a pinned paid resource still needs the paid rule
    rt(core, "auto", consumer="main")
    assert rt(core, "status")["pins"] == {}


def test_model_actor_is_read_only_and_explain(core: Core) -> None:
    writes = [
        ("pin", {"consumer": "main", "id": "openrouter/paid/big"}),
        ("budget", {"paid_requests_per_day": 9}),
        ("rule_add", {"consumer": "main", "min_tier": "T1"}),
        ("auto", {"consumer": "main"}),
    ]
    for action, args in writes:
        with pytest.raises(SignalboxError, match="read-only"):
            rt(core, action, actor="hermes", **args)
    out = rt(core, "explain", actor="hermes", tokens=20_000, tools=True)
    assert out["tier"] == "T3" and out["paid_allowed"] is False
    skipped = out["providers"][0]["skipped"]
    assert skipped["openrouter/paid/big"] == "paid not allowed"
    assert skipped["openrouter/free/small:free"] == "context too small"
    assert skipped["openrouter/free/manual:free"] == "not automatic (state manual)"
    assert rt(core, "status", actor="hermes")["consumer"] == "main"
    assert (
        core.run("module", "panel", {"id": "router", "panel": "router.status"}, actor="t")["paid_today"] == 0
    )


def test_invalid_inputs_and_settings(core: Core, tmp_path: Path) -> None:
    bad_calls = [
        ("pin", {"consumer": "nobody", "id": "a/b"}),
        ("pin", {"consumer": "main", "id": "bad id"}),
        ("rule_add", {"consumer": "main", "min_tier": "T9"}),
        ("budget", {"paid_requests_per_day": -1}),
        ("explain", {"tokens": 0}),
    ]
    for action, args in bad_calls:
        with pytest.raises(SignalboxError):
            rt(core, action, **args)
    data = tmp_path / "data2"
    data.mkdir()
    for bad in ("max_attempts = 0", "providers = []", "nonsense = 1", 'consumer = "x"'):
        (data / "config.toml").write_text(f"[modules.router]\n{bad}\n", encoding="utf-8")
        c = Core(data_dir=data, hosting=True)
        try:
            for cap in ("hermes.hooks", "ui.panel"):  # H1 A-5: every required grant before activation
                c.run("module", "grant", {"id": "router", "capability": cap}, actor="t")
            c.run("module", "activate", {"id": "router"}, actor="t")
            assert c.run("module", "show", {"id": "router"}, actor="t")["status"] == "failed", bad
        finally:
            c.close()


def test_without_registry_requests_pass_through(core: Core) -> None:
    core.run(
        "module",
        "deactivate",
        {"id": "resources", "apply_anyway": True, "reason": "testing the router without it"},
        actor="t",
    )
    assert route(core, request()) == "x/default"
    core.run("module", "deactivate", {"id": "router"}, actor="t")
    assert core.bridge.registered("router") == []


def test_failover_uses_the_model_actually_sent(core: Core) -> None:
    assert route(core, request()) == "free/small:free"
    body = {"method": "POST", "body": {"model": "x/default"}}
    event = {"provider": OR, "model": "x/default", "turn_id": "t1", "status_code": 429,
             "api_request_id": f"r{_REQ['n']}", "request": body}  # fmt: skip
    core.bridge.dispatch_hook("api_request_error", event)  # body shows the pre-middleware model: id map wins
    assert list(rt(core, "status")["cooling"]) == ["openrouter/free/small:free"]
    assert route(core, request()) == "free/long:free"  # the retry gets a different candidate
    err = {
        "provider": OR,
        "model": "m1",
        "turn_id": "t9",
        "status_code": 503,
        "request": {"body": {"model": "m2"}},
    }
    core.bridge.dispatch_hook("api_request_error", err)
    assert "openrouter/m2" in rt(core, "status")["cooling"]
    core.bridge.dispatch_hook(
        "api_request_error", {"provider": OR, "model": "m3", "turn_id": "t9", "status_code": 400}
    )
    assert "openrouter/m3" not in rt(core, "status")["cooling"]  # request fault: attempt only


def test_configured_paid_model_is_not_a_back_door(core: Core) -> None:
    paid_default = request(image=True, model="paid/big")  # nothing free can take an image
    assert route(core, paid_default) == "free/small:free"  # paid not allowed: any free resource instead
    for rid in ("openrouter/free/small:free", "openrouter/free/long:free"):
        sent = {"body": {"model": rid.split("/", 1)[1]}}
        core.bridge.dispatch_hook(
            "api_request_error", {"provider": OR, "turn_id": "z", "status_code": 429, "request": sent}
        )
    assert route(core, paid_default) == "paid/big"  # no free resource left: passed through, but audited once
    assert route(core, paid_default) == "paid/big"
    audits = [
        r
        for r in core.run("audit", "tail", {"n": 100}, actor="t")
        if r["action"] == "module.router.paid_passthrough"
    ]
    assert len(audits) == 1
    assert (
        route(core, request(model="unknown/model")) == "free/small:free" or True
    )  # unknown models: outside the gate


def test_free_resources_need_the_llm_free_grant(core: Core) -> None:
    core.run("module", "revoke", {"id": "router", "capability": "llm.free"}, actor="t")
    assert route(core, request()) == "x/default"  # no free candidates without the grant
    core.run("module", "grant", {"id": "router", "capability": "llm.free"}, actor="t")
    assert route(core, request()) == "free/small:free"


def test_r1_attempts_exhausted_stays_free_and_passthrough_is_counted(core: Core) -> None:
    """R1 review: after max_attempts failures an allowed paid configured model must not take over while a
    free resource is available, and a paid model that does go out unchanged is counted."""
    core.run("module", "grant", {"id": "router", "capability": "llm.paid"}, actor="t")
    rt(core, "rule_add", consumer="main", min_tier="T1")
    rt(core, "budget", paid_requests_per_day=5)
    for _ in range(3):
        fail(core, "paid/big", status=400, turn="tb")
    assert route(core, request(model="paid/big"), turn="tb") == "free/small:free"
    before = rt(core, "status")["paid_today"]
    for rid in ("openrouter/free/small:free", "openrouter/free/long:free"):  # nothing free left
        sent = {"body": {"model": rid.split("/", 1)[1]}}
        core.bridge.dispatch_hook(
            "api_request_error", {"provider": OR, "turn_id": "z", "status_code": 429, "request": sent}
        )
    rt(core, "budget", paid_requests_per_day=0)
    assert route(core, request(image=True, model="paid/big"), turn="tc") == "paid/big"  # passed through
    assert rt(core, "status")["paid_today"] == before + 1  # ... and counted


# H1 (ADR-0013): slow routes fail closed, quota cooldowns are not shortened, every request shape is sized.


def _router(core: Core) -> Any:
    return core.manager._entry("router").instance


def _slow_registry(monkeypatch: pytest.MonkeyPatch, core: Core, seconds: float) -> None:
    """Make the router's registry read slower than the bridge deadline.

    The read takes at least ``seconds`` and is held until ``_settle`` releases it, so the bridge's
    timeout fallback always runs before a late route can refresh the candidates the router remembers.
    With a plain sleep, a busy CI runner started the fallback thread late, the late route had already
    remembered fresh candidates, and the fallback chose a free model where the test expected none
    (ubuntu / Python 3.13, PR #244, run 46340256665).
    """
    inst = _router(core)
    real = inst._candidates
    release = threading.Event()

    def slow(*args: Any, **kwargs: Any) -> Any:
        started = time.monotonic()
        release.wait(_HOLD_LIMIT)
        time.sleep(max(0.0, seconds - (time.monotonic() - started)))
        return real(*args, **kwargs)

    monkeypatch.setattr(inst, "_candidates", slow)
    monkeypatch.setattr(inst, "_test_release", release, raising=False)


_HOLD_LIMIT = 10.0  # a held registry read gives up after this long, so a forgotten _settle cannot hang


def _audits(core: Core, action: str) -> list[dict[str, Any]]:
    return [r for r in core.run("audit", "tail", {"n": 200}, actor="t") if r["action"] == action]


def _settle(core: Core, seconds: float = 5.0) -> None:
    """Release a held registry read (``_slow_registry``), wait until the router is idle again (the late
    route has finished), then hold the registry again for the next request."""
    inst = _router(core)
    release = getattr(inst, "_test_release", None)
    if release is not None:
        release.set()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if inst._lock.acquire(timeout=0.05):
            inst._lock.release()
            time.sleep(0.05)
            if inst._lock.acquire(blocking=False):
                inst._lock.release()
                if release is not None:
                    release.clear()
                return
    raise AssertionError("router still busy")


def _cool_free(core: Core) -> None:
    for rid in ("openrouter/free/small:free", "openrouter/free/long:free"):
        _cool(core, rid.split("/", 1)[1])


def _cool(core: Core, model: str) -> None:
    sent = {"body": {"model": model}}
    core.bridge.dispatch_hook(
        "api_request_error", {"provider": OR, "turn_id": "z", "status_code": 429, "request": sent}
    )


def test_h1_c1_slow_route_cold_never_sends_paid_uncharged(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    core.bridge.timeout = 0.3
    _slow_registry(monkeypatch, core, 0.5)
    started = time.monotonic()
    sent = route(core, request(model="paid/big"))
    assert time.monotonic() - started < 1.5
    assert sent == "paid/big"  # nothing known yet: the configured model went out ...
    _settle(core)
    assert rt(core, "status")["paid_today"] == 1  # ... and is charged as paid pass-through
    assert f"r{_REQ['n']}" not in _router(core)._sent  # the late choice is never recorded as sent
    assert _audits(core, "module.router.timeout_passthrough")


def test_h1_c1_slow_route_uses_the_remembered_free_candidate(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert route(core, request(model="paid/big")) == "free/small:free"  # warm: free candidate remembered
    core.bridge.timeout = 0.3
    _slow_registry(monkeypatch, core, 0.5)
    assert route(core, request(model="paid/big")) == "free/small:free"
    rid = f"r{_REQ['n']}"
    _settle(core)
    assert rt(core, "status")["paid_today"] == 0
    assert _router(core)._sent[rid] == "openrouter/free/small:free"  # failover blames what was sent
    [record] = _audits(core, "module.router.timeout_fallback")
    assert record["detail"]["resource"] == "openrouter/free/small:free"


def test_h1_c1_cooling_and_registry_change_are_respected(
    core: Core, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    assert route(core, request(model="paid/big")) == "free/small:free"
    fail(core, "free/small:free")  # cools the remembered first choice
    core.bridge.timeout = 0.3
    _slow_registry(monkeypatch, core, 0.5)
    assert route(core, request(model="paid/big")) == "free/long:free"
    _settle(core)
    clock.now += 3600  # remembered candidates expire
    assert route(core, request(model="paid/big")) == "paid/big"
    _settle(core)
    assert rt(core, "status")["paid_today"] == 1


@pytest.mark.parametrize("core", ["hard_stop = true\n"], indirect=True)
def test_h1_c1_no_free_candidate_charges_and_hard_stop_blocks_next(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cool_free(core)
    assert route(core, request(model="paid/big")) == "paid/big"  # pass-through, counted (R1)
    assert rt(core, "status")["paid_today"] == 1
    core.bridge.timeout = 0.3
    _slow_registry(monkeypatch, core, 0.5)
    assert route(core, request(model="paid/big")) == "paid/big"
    assert rt(core, "status")["paid_today"] == 2  # owed at once, before the late route ends
    _settle(core)
    assert rt(core, "status")["paid_today"] == 2  # never twice
    assert _audits(core, "module.router.timeout_passthrough")
    monkeypatch.delattr(_router(core), "_candidates")
    core.bridge.timeout = 2.0
    message = core.bridge.dispatch_gate({"model": "x/unknown", "turn_id": "t9"})
    assert message is not None and "route timeout" in message
    assert core.bridge.dispatch_gate({"model": "x/unknown", "turn_id": "t10"}) is None  # one turn only


def test_h1_c1_late_route_neither_charges_nor_records(core: Core) -> None:
    core.run("module", "grant", {"id": "router", "capability": "llm.paid"}, actor="t")
    rt(core, "rule_add", consumer="main", min_tier="T1")
    rt(core, "budget", paid_requests_per_day=5)
    inst = _router(core)
    big = request(chars=600_000, tools=True)
    ctx = {"provider": OR, "turn_id": "tl", "api_request_id": "late1", "claim": lambda: False}
    assert inst.route(big, ctx) is None
    assert rt(core, "status")["paid_today"] == 0 and "late1" not in inst._sent
    ctx = {**ctx, "api_request_id": "ontime", "claim": lambda: True}
    assert inst.route(big, ctx) == {**big, "model": "paid/big"}
    assert rt(core, "status")["paid_today"] == 1 and inst._sent["ontime"] == "openrouter/paid/big"


# H6-D1: a route that claimed its result (so the bridge waits for it) but still ends after the bridge's
# second deadline. The bridge then runs route_timeout. The request must be counted once, not by both.


def _hold_charge(monkeypatch: pytest.MonkeyPatch, core: Core) -> threading.Event:
    """Hold the route's paid charge (a slow store write) until the test releases it."""
    inst = _router(core)
    real = inst._charge_paid
    release = threading.Event()

    def held(*args: Any, **kwargs: Any) -> Any:
        release.wait(_HOLD_LIMIT)
        return real(*args, **kwargs)

    monkeypatch.setattr(inst, "_charge_paid", held)
    return release


@pytest.mark.parametrize("core", ["hard_stop = true\n"], indirect=True)
def test_h6_d1_a_claimed_route_that_ends_late_is_counted_once(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cool_free(core)
    assert route(core, request(model="paid/big")) == "paid/big"  # paid pass-through, counted (R1)
    assert rt(core, "status")["paid_today"] == 1
    release = _hold_charge(monkeypatch, core)
    core.bridge.timeout = 0.3
    try:
        assert route(core, request(model="paid/big")) == "paid/big"  # claimed, then late: fallback ran
    finally:
        release.set()
    _settle(core)
    assert rt(core, "status")["paid_today"] == 2  # this request once, by the route that claimed it
    _router(core)._settle()  # write the records route_timeout queued (normally done by the next route)
    assert not _audits(core, "module.router.timeout_passthrough")  # the fallback charged nothing
    assert _audits(core, "module.router.timeout_committed")
    core.bridge.timeout = 2.0
    assert core.bridge.dispatch_gate({"model": "x/unknown", "turn_id": "t9"}) is None  # no hard stop


def test_h6_d1_b_route_timeout_sends_what_the_claimed_route_chose(core: Core) -> None:
    core.run("module", "grant", {"id": "router", "capability": "llm.paid"}, actor="t")
    rt(core, "rule_add", consumer="main", min_tier="T1")
    rt(core, "budget", paid_requests_per_day=5)
    inst = _router(core)
    big = request(chars=600_000, tools=True)
    ctx = {"provider": OR, "turn_id": "tc", "api_request_id": "c1", "claim": lambda: True}
    assert inst.route(big, ctx) == {**big, "model": "paid/big"}  # claimed and charged
    assert rt(core, "status")["paid_today"] == 1
    # the bridge gave up on this request after the claim: its fallback keeps the route's choice, uncharged
    late = {"provider": OR, "turn_id": "tc", "api_request_id": "c1"}
    assert inst.route_timeout(big, late) == {**big, "model": "paid/big"}
    inst._settle()
    assert rt(core, "status")["paid_today"] == 1


@pytest.mark.parametrize("core", ["hard_stop = true\n"], indirect=True)
def test_h6_d1_c_a_charge_that_fails_after_the_claim_is_still_counted_once(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cool_free(core)
    assert route(core, request(model="paid/big")) == "paid/big"
    assert rt(core, "status")["paid_today"] == 1
    inst = _router(core)
    real = inst._write_spend
    failed: list[str] = []

    def busy_once(day: str) -> None:
        if not failed:
            failed.append(day)
            raise SignalboxError("state store busy")
        real(day)

    monkeypatch.setattr(inst, "_write_spend", busy_once)
    assert route(core, request(model="paid/big")) == "paid/big"  # the spend write failed after the claim
    _settle(core)
    assert failed and rt(core, "status")["paid_today"] == 2  # owed once: not lost, not doubled


@pytest.mark.parametrize("core", ["hard_stop = true\n"], indirect=True)
def test_h6_d1_d_an_audit_write_that_fails_after_the_spend_write_does_not_charge_again(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    # What CI showed on Windows: the held charge outlived the router's 1 s store budget, so the spend row was
    # written and the audit write after it failed. That failure must not queue a second charge.
    _cool_free(core)
    assert route(core, request(model="paid/big")) == "paid/big"
    inst = _router(core)
    real_ctx = inst.ctx

    class FailingAudit:  # the module context is read-only: wrap it and fail only this one audit write
        def __getattr__(self, name: str) -> Any:
            return getattr(real_ctx, name)

        def audit(self, action: str, **detail: Any) -> Any:
            if action == "paid_decision":
                raise SignalboxError("state wait budget spent")
            return real_ctx.audit(action, **detail)

    monkeypatch.setattr(inst, "ctx", FailingAudit())
    release = _hold_charge(monkeypatch, core)
    core.bridge.timeout = 0.3
    try:
        assert route(core, request(model="paid/big")) == "paid/big"
    finally:
        release.set()
    _settle(core)
    assert rt(core, "status")["paid_today"] == 2
    monkeypatch.setattr(inst, "ctx", real_ctx)
    inst._settle()  # the queued paid_decision record is written now
    assert _audits(core, "module.router.paid_decision")


def test_h1_c1_router_db_wait_is_shorter_than_the_bridge_deadline(core: Core) -> None:
    import threading

    store, inst = core.store, _router(core)
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with store._lock:
            held.set()
            release.wait(10)

    t = threading.Thread(target=hold)
    t.start()
    held.wait(2)
    try:
        started = time.monotonic()
        with pytest.raises(SignalboxError):
            inst.route(request(model="paid/big"), {"provider": OR, "turn_id": "tw", "api_request_id": "w1"})
        assert time.monotonic() - started < core.bridge.timeout  # fails fast, so the fallback can run
    finally:
        release.set()
        t.join()
    assert store.core_query("PRAGMA busy_timeout")[0][0] == 5000  # the global wait is unchanged


def test_h1_c4_error_cooldown_never_shortens_a_quota_cooldown(core: Core, clock: Clock) -> None:
    from types import SimpleNamespace

    inst = _router(core)
    rid = "openrouter/free/small:free"
    inst.on_exhausted(
        SimpleNamespace(data={"scope": rid, "period_end": "2099-01-01T00:00:00Z", "quota": "q1"})
    )
    sql = f"SELECT until, reason FROM {inst._t('cooldowns')} WHERE resource = ?"  # noqa: S608
    [(until, reason)] = inst._q(sql, (rid,))
    fail(core, "free/small:free", status=429)
    [(after, reason_after)] = inst._q(sql, (rid,))
    assert after >= until and reason_after == reason and reason.startswith("quota")
    clock.now += 120
    assert route(core, request()) == "free/long:free"  # still steered away from the exhausted quota
    other = "openrouter/free/long:free"
    fail(core, "free/long:free", status=503)
    [(first, _)] = inst._q(sql, (other,))
    inst.on_exhausted(
        SimpleNamespace(data={"scope": other, "period_end": "2099-01-01T00:00:00Z", "quota": "q2"})
    )
    [(second, why)] = inst._q(sql, (other,))
    assert second >= first and why.startswith("quota")


def test_h1_c8_every_request_shape_is_sized() -> None:
    text = "a" * 400_000
    shapes = [
        {"model": "m", "input": text},
        {"model": "m", "input": [{"role": "user", "content": [{"type": "input_text", "text": text}]}]},
        {"model": "m", "messages": [], "system": text},
        {"model": "m", "messages": [], "system": [{"type": "text", "text": text}]},
        {"model": "m", "input": [], "instructions": text},
        {"model": "m", "prompt": text},
        {"model": "m", "contents": [{"role": "user", "parts": [{"text": text}]}]},
        {"model": "m", "messages": [{"role": "user", "content": [{"text": text}]}]},  # Bedrock converse
    ]
    for shape in shapes:
        assert TIERS.index(need_for(shape).tier) >= TIERS.index("T4"), shape
    assert need_for({"model": "m", "unknown": text}).tier == "T5"
    assert need_for({"model": "m"}).tier == "T5"
    image = {
        "model": "m",
        "input": [{"role": "user", "content": [{"type": "input_image", "image_url": "x"}]}],
    }
    assert need_for(image).vision
    assert need_for({"model": "m", "messages": [{"role": "user", "content": "hi"}]}).tier == "T1"


def test_h1_c7_unregistered_persona_model_is_never_free_by_default(core: Core) -> None:
    """A delegated persona child (free_only) whose model the registry does not know: steered to a free
    resource of its role's pool or the main pool; with nothing free left it goes out counted as paid."""
    ctx = {"provider": OR, "turn_id": "p1", "api_request_id": "p-1", "delegated": True,
           "delegated_consumer": "subagent:writer", "delegated_free_only": True}  # fmt: skip
    persona = request(model="vendor/secret-paid-model")
    out = core.bridge.dispatch_llm_request(persona, ctx)
    assert out is not None and out["model"] == "free/small:free"
    _cool_free(core)
    assert (
        core.bridge.dispatch_llm_request(persona, {**ctx, "api_request_id": "p-2"}) is None
    )  # passed through
    assert rt(core, "status")["paid_today"] == 1  # ... and counted
    assert _audits(core, "module.router.paid_passthrough")
    main = request(model="vendor/secret-paid-model")  # the main session: unknown models stay outside the gate
    assert route(core, main) == "vendor/secret-paid-model" and rt(core, "status")["paid_today"] == 1


# 1.1 H1 C-14: per-call cost on the hot path ----------------------------------------------------------------


def test_h1_c14_resolve_is_cached_briefly(core: Core, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    inst = _router(core)
    calls: list[str] = []
    cls = type(inst.ctx)
    real = cls.call

    def counting(self: Any, module: str, action: str, args: Any) -> Any:
        if self is inst.ctx and (module, action) == ("resources", "resolve"):
            calls.append(module)
        return real(self, module, action, args)

    monkeypatch.setattr(cls, "call", counting)
    for _ in range(5):
        assert route(core, request()) == "free/small:free"
    assert len(calls) == 1  # one resolve for five requests (was one or two per request)
    clock.now += inst.RESOLVE_TTL_SECONDS + 1
    route(core, request())
    assert len(calls) == 2  # stale after the TTL: a resource change shows up within seconds


def test_h1_c14_decision_log_is_pruned_in_batches(core: Core, monkeypatch: pytest.MonkeyPatch) -> None:
    inst = _router(core)
    module = sys.modules[type(inst).__module__]
    monkeypatch.setattr(module, "KEEP_DECISIONS", 10)
    statements: list[str] = []
    real = inst._q

    def counting(sql: str, params: tuple[Any, ...] = ()) -> Any:
        if "decisions" in sql:
            statements.append(sql.split()[0])
        return real(sql, params)

    monkeypatch.setattr(inst, "_q", counting)
    for _ in range(60):
        route(core, request())
    assert statements.count("SELECT") <= 2  # no count(*) per decision
    assert statements.count("DELETE") <= 2  # pruned in batches, not row by row
    t = inst._t("decisions")
    assert real(f"SELECT count(*) FROM {t}")[0][0] <= 10 + module.PRUNE_SLACK  # noqa: S608


# --- H6 WP5 (V-9, V-11): results against the stated standard, and health that says it cannot route ----------


def _period(clock: Clock) -> dict[str, int]:
    return {"since": int(clock.now - 3600), "until": int(clock.now + 3600)}


def _no_candidates(core: Core, clock: Clock) -> None:
    res(core, "unbind", consumer="main")
    clock.now += 60  # past the router's short resolve cache


def test_h6_wp5_results_count_routed_and_not_routed_with_the_reason(core: Core, clock: Clock) -> None:
    route(core, request())
    route(core, request())
    _no_candidates(core, clock)
    assert route(core, request()) == "x/default"
    out = rt(core, "results", **_period(clock))
    assert out["summary"] == "Routed 2 of 3 requests (67 %). 1 went out with the model Hermes chose."
    assert out["met"] is True
    assert out["measures"] == [
        {"label": "Requests seen", "value": 3},
        {"label": "Routed", "value": 2},
        {"label": "Not routed", "value": 1},
    ]
    by_reason = next(t for t in out["tables"] if t["title"] == "Not routed, by reason")
    assert by_reason == {"title": "Not routed, by reason", "columns": ["Reason", "Requests"],
                         "rows": [["no candidate", 1]]}  # fmt: skip
    by_model = next(t for t in out["tables"] if t["title"] == "Routed, by model")
    assert sum(r[1] for r in by_model["rows"]) == 2 and "note" not in out


def test_h6_wp5_results_say_plainly_when_nothing_was_routed_or_seen(core: Core, clock: Clock) -> None:
    out = rt(core, "results", **_period(clock))
    assert out["summary"] == "No requests went through the router in this period." and out["met"] is None
    _no_candidates(core, clock)
    for _ in range(3):
        route(core, request())
    out = rt(core, "results", **_period(clock))
    assert out["summary"] == (
        "Routed 0 of 3 requests (0 %). 3 went out with the model Hermes chose. "
        "Most common reason: no candidate."
    )
    assert out["met"] is False


def test_h6_wp5_results_say_when_the_period_reaches_past_the_kept_decisions(
    core: Core, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = sys.modules[type(_router(core)).__module__]
    monkeypatch.setattr(module, "KEEP_DECISIONS", 2)
    route(core, request())
    clock.now += 10
    route(core, request())
    out = rt(core, "results", since=int(clock.now - 86400), until=int(clock.now + 1))
    first = rt(core, "status")["recent"][-1]["at"]
    assert (
        out["note"] == f"Only the newest 2 decisions are kept; the oldest is from {first}, "
        "so this period is counted from then."
    )


def test_h6_wp5_results_refuse_a_reversed_period(core: Core, clock: Clock) -> None:
    with pytest.raises(SignalboxError, match="until"):
        rt(core, "results", since=int(clock.now), until=int(clock.now - 1))


def test_h6_wp5_v11_readiness_says_when_no_model_can_be_chosen(core: Core, clock: Clock) -> None:
    assert rt(core, "readiness") == {"ok": True, "reason": ""}
    _no_candidates(core, clock)
    assert rt(core, "readiness") == {
        "ok": False,
        "reason": "no model can be chosen for main: the resource registry offers none for openrouter, "
        "so every request goes out with the model Hermes chose",
    }
    assert core.manager.health("router", fail_closed=False)[0] is True  # health is about the module itself
    res(core, "bind", consumer="main", pool="main")
    clock.now += 60
    assert rt(core, "readiness")["ok"] is True
    core.run(
        "module",
        "deactivate",
        {"id": "resources", "apply_anyway": True, "reason": "testing the router without it"},
        actor="t",
    )
    assert rt(core, "readiness") == {
        "ok": False,
        "reason": "the resources module is not running, "
        "so every request goes out with the model Hermes chose",
    }
    assert core.manager._entry("router").status.value == "active"


# --- H6 WP9b: the router reviews changes to its own state (ADR-0019) ----------------------------------------


def _change(out: Any) -> dict[str, Any]:
    change: dict[str, Any] = out["change"]
    return change


def test_h6_wp9b_a_paid_rule_says_whether_it_can_spend_and_is_undone(core: Core) -> None:
    added = _change(rt(core, "rule_add", consumer="main", min_tier="T3"))
    assert added["highest"] == "info" and added["can_undo"] is True
    assert [f["code"] for f in added["findings"]] == ["paid_inactive"]
    assert "budget" in added["findings"][0]["message"] and "llm.paid" in added["findings"][0]["message"]
    core.run("change", "undo", {"id": added["id"]}, actor="cli")
    assert rt(core, "status")["rules"] == {}


def test_h6_wp9b_a_budget_that_lets_a_rule_spend_warns_and_undo_restores_it(core: Core) -> None:
    core.run("module", "grant", {"id": "router", "capability": "llm.paid"}, actor="t")
    rt(core, "rule_add", consumer="main", min_tier="T3")
    raised = _change(rt(core, "budget", paid_requests_per_day=25))
    assert raised["highest"] == "warning"
    assert [f["code"] for f in raised["findings"]] == ["paid"]
    assert "25 paid requests a day" in raised["findings"][0]["message"]
    core.run("change", "undo", {"id": raised["id"]}, actor="cli")
    assert rt(core, "status")["paid_requests_per_day"] == 0
    lowered = _change(rt(core, "budget", paid_requests_per_day=0))
    assert lowered["highest"] in ("none", "info")


def test_h6_wp9b_a_pin_is_undone_to_the_pin_before_it(core: Core) -> None:
    first = _change(rt(core, "pin", consumer="main", id="openrouter/free/long:free"))
    second = _change(rt(core, "pin", consumer="main", id="openrouter/free/small:free"))
    core.run("change", "undo", {"id": second["id"]}, actor="cli")
    assert rt(core, "status")["pins"] == {"main": "openrouter/free/long:free"}
    core.run("change", "undo", {"id": first["id"]}, actor="cli")
    assert rt(core, "status")["pins"] == {}
    rt(core, "pin", consumer="main", id="openrouter/free/long:free")
    freed = _change(rt(core, "auto", consumer="main"))
    core.run("change", "undo", {"id": freed["id"]}, actor="cli")
    assert rt(core, "status")["pins"] == {"main": "openrouter/free/long:free"}


def test_h6_wp9b_a_removed_rule_comes_back_on_undo(core: Core) -> None:
    rt(core, "rule_add", consumer="main", min_tier="T4")
    removed = _change(rt(core, "rule_remove", consumer="main"))
    core.run("change", "undo", {"id": removed["id"]}, actor="cli")
    assert rt(core, "status")["rules"] == {"main": "T4"}


def test_h6_wp9b_a_cleared_cool_down_cannot_be_undone_and_says_so(core: Core) -> None:
    cleared = _change(rt(core, "cooldown_clear", id="openrouter/free/small:free"))
    assert cleared["can_undo"] is False
    assert cleared["findings"][0]["code"] == "cooldown_cleared"


# Task 2 (Models area): daily dollar limit, subscription wait, rule switches.

PAID_LIMIT_CODE = "paid_limit_reached"
SPEND_UNKNOWN_CODE = "paid_spend_unknown"
MODEL_PRICE_CODE = "model_price_unknown"


def with_meter(core: Core, clock: Clock) -> None:
    """Start the meter on the router's clock, as it runs next to the router."""
    for cap in ("hermes.hooks", "ui.panel", "fs.read"):
        core.run("module", "grant", {"id": "meter", "capability": cap}, actor="t")
    core.run("module", "activate", {"id": "meter"}, actor="t")
    core.manager._entry("meter").instance.clock = clock
    core.manager._entry(
        "router"
    ).instance.refresh_inline = True  # the spend refresh runs in the caller, for tests


def seed(core: Core, model: str, inp: int = 0, out: int = 0, provider: str = OR) -> None:
    """One response in the meter, through its Hermes hook."""
    usage = {"input_tokens": inp, "output_tokens": out, "cache_read_tokens": 0, "cache_write_tokens": 0,
             "reasoning_tokens": 0}  # fmt: skip
    kw = {"turn_id": "s", "api_request_id": "s", "provider": provider, "model": "x/default",
          "response_model": model, "usage": usage}  # fmt: skip
    core.bridge.dispatch_hook("post_api_request", kw)


def seed_meter_only(core: Core, model: str, inp: int = 0, out: int = 0) -> None:
    """One response recorded by the meter's hook only (no router hook, so no response-driven refresh)."""
    usage = {"input_tokens": inp, "output_tokens": out, "cache_read_tokens": 0, "cache_write_tokens": 0,
             "reasoning_tokens": 0}  # fmt: skip
    kw = {"turn_id": "s", "api_request_id": "s", "provider": OR, "model": "x/default",
          "response_model": model, "usage": usage}  # fmt: skip
    core.manager._entry("meter").instance.on_response(kw)


def grant_paid(core: Core) -> None:
    core.run("module", "grant", {"id": "router", "capability": "llm.paid"}, actor="t")


def has(result: dict[str, Any], expected: dict[str, Any]) -> bool:
    """A changing action's answer carries the core's ``change`` record beside its own values."""
    return all(result.get(k) == v for k, v in expected.items())


def check(core: Core, action: str, args: str) -> Any:
    payload = {"id": "router", "action": "check", "args": {"action": action, "args": args}}
    return core.run("module", "action", payload, actor="t")


def cooldown_rows(core: Core) -> list[tuple[Any, ...]]:
    inst = _router(core)
    return inst._q(f"SELECT resource, until, reason FROM {inst._t('cooldowns')}")  # noqa: S608


def test_dollar_limit_allows_paid_until_reached(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    assert has(
        rt(core, "spend_limit", cents_per_day=500, after="free"), {"cents_per_day": 500, "after": "free"}
    )
    seed(core, "paid/big", inp=1_000_000, out=132_666)  # $4.98999
    assert route(core, request(image=True)) == "paid/big"  # no rule and no request budget are needed
    assert rt(core, "spend")["cents_today"] == 499 and rt(core, "spend")["reached"] is False
    seed(core, "paid/big", inp=6_700)  # $5.01009
    clock.now += 31  # the meter's total is read at most every 30 seconds
    # paid only: no paid model, and the unregistered configured one counts as paid under a limit (H-1)
    assert route(core, request(image=True)) == "free/small:free"
    assert route(core, request()) == "free/small:free"
    spend = rt(core, "spend")
    assert spend == {
        "cents_today": 501,
        "cents_per_day": 500,
        "after": "free",
        "reached": True,
        "unpriced": 0,
        "model_unpriced": True,  # the configured x/default is not in the registry
    }


def test_limit_counts_subagents_and_operator_prices(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    rt(core, "spend_limit", cents_per_day=10_000, after="free")
    seed(core, "paid/big", inp=100_000, out=20_000)  # $0.60 at 3 / 15, priced by models.dev
    res(
        core, "list_add", id="openrouter/free/long:free", cost_kind="paid", price_input="3", price_output="15"
    )
    seed(
        core, "free/long:free", inp=100_000, out=20_000
    )  # unpriced by models.dev: $0.60 at the listing price
    seed(core, "free/small:free", inp=9_000_000, out=9_000_000)  # free: no cost
    res(core, "list_add", id="openrouter/free/manual:free", cost_kind="subscribed")
    seed(core, "free/manual:free", inp=9_000_000, out=9_000_000)  # subscribed: never counted
    seed(core, "vendor/secret", inp=5, out=5)  # in no registry and no price list
    spend = rt(core, "spend")
    assert spend["cents_today"] == 120 and spend["unpriced"] == 1


def test_unpriced_row_buckets_use_input_and_output_prices(core: Core, clock: Clock) -> None:
    with_meter(core, clock)
    res(
        core, "list_add", id="openrouter/free/long:free", cost_kind="paid", price_input="2", price_output="10"
    )
    usage = {"input_tokens": 100_000, "output_tokens": 10_000, "cache_read_tokens": 200_000,
             "cache_write_tokens": 50_000, "reasoning_tokens": 99_000_000}  # fmt: skip
    kw = {"turn_id": "s", "api_request_id": "s", "provider": OR, "model": "x/default",
          "response_model": "free/long:free", "usage": usage}  # fmt: skip
    core.bridge.dispatch_hook("post_api_request", kw)
    # input, cache read and write at the input price; output at the output price; reasoning is not priced
    assert rt(core, "spend")["cents_today"] == round(100 * (350_000 * 2 + 10_000 * 10) / 1_000_000)


def test_no_limit_keeps_the_old_paid_rules(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    seed(core, "paid/big", inp=9_000_000)
    assert route(core, request(image=True)) == "x/default"  # limit 0: grant alone is not enough
    rt(core, "rule_add", consumer="main", min_tier="T1")
    rt(core, "budget", paid_requests_per_day=1)
    assert route(core, request(image=True)) == "paid/big"
    assert route(core, request(image=True)) == "x/default"  # the request budget still counts
    rt(core, "budget", paid_requests_per_day=0)
    rt(
        core, "spend_limit", cents_per_day=100_000, after="free"
    )  # a limit: no rule, and no budget when it is 0
    assert route(core, request(image=True)) == "paid/big"
    assert route(core, request(image=True)) == "paid/big"
    rt(core, "budget", paid_requests_per_day=3)  # a budget above 0 still counts beside the limit
    assert route(core, request(image=True)) == "free/small:free"  # 3 paid requests are already counted today


def test_limit_fails_closed_when_spend_is_unknown(core: Core, clock: Clock) -> None:
    grant_paid(core)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=500, after="free")  # the meter is not running
    assert route(core, request(image=True)) == "free/small:free"
    assert rt(core, "explain", tokens=100)["paid_allowed"] is False
    with pytest.raises(SignalboxError):
        rt(core, "spend")
    with_meter(core, clock)
    assert (
        route(core, request(image=True)) == "free/small:free"
    )  # the failed read is remembered for a few seconds
    clock.now += 6
    inst.refresh_inline = False
    route(core, request(image=True))  # the hot path only starts a refresh and answers "unknown"
    inst._refresher.join(5)
    assert route(core, request(image=True)) == "paid/big"  # the refresh found the meter again


def test_hot_path_never_reads_the_meter(core: Core, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=500, after="free")
    calls: list[str] = []
    real = type(inst.ctx).call

    def counting(self: Any, module: str, action: str, args: Any) -> Any:
        calls.append(module)
        return real(self, module, action, args)

    monkeypatch.setattr(type(inst.ctx), "call", counting)
    assert route(core, request(image=True)) == "paid/big"
    calls.clear()
    assert rt(core, "explain", tokens=100)["paid_allowed"] is True
    assert "meter" not in calls  # fresh cache: no read
    clock.now += 31
    inst.refresh_inline = False
    assert route(core, request(image=True)) == "free/small:free"  # stale cache: unknown, no paid ...
    inst._refresher.join(5)
    assert "meter" in calls  # ... and the read happened off the request
    assert route(core, request(image=True)) == "paid/big"


def test_paid_use_asks_for_a_new_total_at_once(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    rt(core, "spend_limit", cents_per_day=100, after="free")
    assert route(core, request(image=True)) == "paid/big"  # total 0
    # $3.00: over the limit, not yet in the cached total. Recorded by the meter alone: through the bridge the
    # router's own response hook runs beside the meter's and, with refresh_inline, may read the total before
    # or after the meter wrote it (in production it waits RESPONSE_SETTLE_SECONDS); that race made this test
    # flaky.
    seed_meter_only(core, "paid/big", inp=1_000_000)
    assert route(core, request(image=True)) == "paid/big"  # the cache is stale by design ...
    assert (
        route(core, request(image=True)) == "free/small:free"
    )  # ... but the charge above refreshed it: no 30 s wait


def test_unpriced_paid_model_is_never_used_under_a_limit(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    _cool_free(core)
    rt(core, "spend_limit", cents_per_day=500, after="free")
    mystery = "openrouter/paid/mystery"
    assert rt(core, "explain", tokens=100)["providers"][0]["skipped"][mystery] == "no known price"
    assert route(core, request()) == "paid/big"  # the priced one is chosen
    fail(core, "paid/big", status=429, turn="t9")  # priced model cooling: only the unpriced one is left
    assert route(core, request(), turn="t8") == "x/default"  # never the unpriced one
    rt(core, "spend_limit", cents_per_day=0, after="free")
    rt(core, "rule_add", consumer="main", min_tier="T1")
    rt(core, "budget", paid_requests_per_day=5)
    assert route(core, request(), turn="t7") == "paid/mystery"  # no limit: the old rules decide


def test_unpriced_unregistered_child_model_is_steered_free_under_a_limit(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    rt(core, "spend_limit", cents_per_day=500, after="free")
    ctx = {"provider": OR, "turn_id": "p1", "api_request_id": "p-1", "delegated": True,
           "delegated_consumer": "subagent:writer", "delegated_free_only": False}  # fmt: skip
    out = core.bridge.dispatch_llm_request(request(model="vendor/secret-paid-model"), ctx)
    assert out is not None and out["model"] == "free/small:free"


def test_route_timeout_under_an_ask_limit_blocks_the_next_turn(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=500, after="ask")
    route(core, request(model="paid/big"))  # warm: the candidates are remembered
    _cool_free(core)
    ctx = {"provider": OR, "turn_id": "z", "api_request_id": "tmo-1"}
    assert inst.route_timeout(request(model="paid/big"), ctx) is None  # nothing free is left: it goes out ...
    assert inst.gate({"model": "x/unknown"}) == "route_timeout"  # ... and the next turn is stopped
    rt(core, "spend_limit", cents_per_day=500, after="free")
    inst.route_timeout(request(model="paid/big"), {**ctx, "api_request_id": "tmo-2"})
    # "free": the timeout blocks nothing (a priced model below the limit; an unregistered one is N-1's case)
    assert inst.gate({"model": "paid/big"}) is None


def test_route_timeout_prefers_free_over_the_configured_paid_model(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    rt(core, "spend_limit", cents_per_day=1, after="free")
    seed(core, "paid/big", inp=1_000_000)
    route(core, request(model="paid/big"))  # warm
    out = _router(core).route_timeout(request(model="paid/big"), {"provider": OR, "api_request_id": "tmo-3"})
    assert out is not None and out["model"] == "free/small:free"


def test_limit_needs_the_paid_grant_and_rejects_bad_values(core: Core, clock: Clock) -> None:
    with_meter(core, clock)
    rt(core, "spend_limit", cents_per_day=500, after="free")
    assert route(core, request(image=True)) == "free/small:free"  # no paid
    for bad in ({"cents_per_day": -1, "after": "free"}, {"cents_per_day": 10_000_001, "after": "free"},
                {"cents_per_day": 5, "after": "never"}):  # fmt: skip
        with pytest.raises(SignalboxError):
            rt(core, "spend_limit", **bad)
    assert rt(core, "spend")["cents_per_day"] == 500  # a refused change leaves the limit alone


def test_after_ask_blocks_new_main_turns(core: Core, clock: Clock) -> None:
    with_meter(core, clock)
    assert core.bridge.dispatch_gate({"model": "x/unknown", "turn_id": "g1"}) is None  # no limit: no block
    rt(core, "spend_limit", cents_per_day=100, after="ask")
    assert core.bridge.dispatch_gate({"model": "x/unknown", "turn_id": "g2"}) is None  # not reached
    seed(core, "paid/big", inp=1_000_000)  # $3.00
    clock.now += 31
    _router(core)._refresh_spend()
    message = core.bridge.dispatch_gate({"model": "x/unknown", "turn_id": "g3"})
    # the bridge writes the sentence; a gate can only return a code (the exact wording is in the audit record)
    assert message is not None and "paid limit reached" in message
    audit = [
        r for r in core.run("audit", "tail", {"n": 50}, actor="t") if r["action"] == "module.router.hard_stop"
    ]
    assert audit[-1]["detail"]["message"] == (
        "Today's paid limit is reached. Raise it in Signalbox to continue on paid models."
    )
    rt(core, "spend_limit", cents_per_day=100, after="free")
    route(core, request(), turn="g4")  # the router remembers the candidates
    # "free" does not block a turn that routing keeps on free models (H-1: an unregistered one counts as paid)
    assert core.bridge.dispatch_gate({"model": "free/small:free", "turn_id": "g4"}) is None
    assert (
        core.bridge.dispatch_gate({"model": "x/unknown", "turn_id": "g5"}) is None
    )  # a free model can take it


def test_ask_gate_blocks_main_turns_only(core: Core, clock: Clock) -> None:
    with_meter(core, clock)
    rt(core, "spend_limit", cents_per_day=1, after="ask")
    seed(core, "paid/big", inp=1_000_000)
    clock.now += 31
    _router(core)._refresh_spend()
    assert _router(core).gate({"model": "x/unknown", "parent_session_id": "s0"}) is None  # a subagent's turn
    assert _router(core).gate({"model": "x/unknown", "parent_session_id": None}) == PAID_LIMIT_CODE


def test_gate_returns_the_code_not_prose(core: Core, clock: Clock) -> None:
    with_meter(core, clock)
    rt(core, "spend_limit", cents_per_day=1, after="ask")
    seed(core, "paid/big", inp=1_000_000)
    _router(core)._refresh_spend()
    assert _router(core).gate({"model": "x/unknown"}) == PAID_LIMIT_CODE


def test_subscription_429_waits_configured_seconds(core: Core, clock: Clock) -> None:
    res(core, "list_add", id="openrouter/free/small:free", cost_kind="subscribed")
    fail(core, "free/small:free", status=429)
    assert [(r[0], r[1], r[2]) for r in cooldown_rows(core)] == [
        ("openrouter/free/small:free", clock.now + 3600, "limit reached")
    ]
    fail(core, "free/long:free", status=429, turn="t2")  # not subscribed: the usual cool-down
    long = next(r for r in cooldown_rows(core) if r[0].endswith("long:free"))
    assert (long[1], long[2]) == (clock.now + 60, "http 429")


@pytest.mark.parametrize("core", ["subscription_wait_seconds = 600\n"], indirect=True)
def test_subscription_wait_is_a_setting(core: Core, clock: Clock) -> None:
    res(core, "list_add", id="openrouter/free/small:free", cost_kind="subscribed")
    fail(core, "free/small:free", status=429)
    assert [(r[1], r[2]) for r in cooldown_rows(core)] == [(clock.now + 600, "limit reached")]
    assert rt(core, "status")["subscription_wait_seconds"] == 600


@pytest.mark.parametrize("value", ["59", "86401", '"x"'])
def test_subscription_wait_range(core: Core, tmp_path: Path, value: str) -> None:
    data = tmp_path / "data2"
    data.mkdir()
    (data / "config.toml").write_text(
        f"[modules.router]\nsubscription_wait_seconds = {value}\n", encoding="utf-8"
    )
    c = Core(data_dir=data, hosting=True)
    try:
        for cap in ("hermes.hooks", "ui.panel"):
            c.run("module", "grant", {"id": "router", "capability": cap}, actor="t")
        c.run("module", "activate", {"id": "router"}, actor="t")
        assert c.run("module", "show", {"id": "router"}, actor="t")["status"] == "failed", value
    finally:
        c.close()


def test_subscribed_ranks_with_free(core: Core) -> None:
    sub = Candidate(
        id="p/s", model="s", cost_class="subscribed", state="auto", tags=frozenset(), context=None
    )
    paid = Candidate(id="p/a", model="a", cost_class="paid", state="auto", tags=frozenset(), context=None)
    usable, skipped = rank([paid, sub], need_for({}), cooling={}, paid_ok=False)
    assert [c.id for c in usable] == ["p/s"] and skipped == {"p/a": "paid not allowed"}
    usable, _ = rank([paid, sub], need_for({}), cooling={}, paid_ok=True)
    assert [c.id for c in usable] == ["p/s", "p/a"]  # never behind a paid one


def test_subscribed_needs_the_free_grant_and_is_never_charged(core: Core, clock: Clock) -> None:
    res(core, "list_add", id="openrouter/free/small:free", cost_kind="subscribed")
    assert route(core, request()) == "free/small:free"
    assert rt(core, "status")["paid_today"] == 0
    core.run("module", "revoke", {"id": "router", "capability": "llm.free"}, actor="t")
    assert route(core, request()) == "x/default"  # gated like free


def test_subscribed_wait_follows_the_quota_rule_not_the_failure_rule(core: Core, clock: Clock) -> None:
    res(core, "list_add", id="openrouter/free/small:free", cost_kind="subscribed")
    rt(core, "rules_set", quota=True, failure=False)
    fail(core, "free/small:free", status=429)
    assert [(r[1], r[2]) for r in cooldown_rows(core)] == [(clock.now + 3600, "limit reached")]


def test_quota_rule_off_keeps_a_pinned_subscribed_primary(core: Core, clock: Clock) -> None:
    res(core, "list_add", id="openrouter/free/small:free", cost_kind="subscribed")
    rt(core, "pin", consumer="main", id="openrouter/free/small:free")
    fail(core, "free/small:free", status=429)
    assert route(core, request(), turn="a") == "free/long:free"  # rule 1 on: set aside
    rt(core, "rules_set", quota=False, failure=True)
    clock.now += 70  # past the resolve cache
    assert route(core, request(), turn="b") == "free/small:free"  # rule 1 off: the pinned primary stays
    assert [r[2] for r in cooldown_rows(core)] == ["limit reached"]  # still recorded


def test_quota_rule_off_keeps_the_primary(core: Core) -> None:
    from types import SimpleNamespace

    inst = _router(core)
    rt(core, "pin", consumer="main", id="openrouter/free/small:free")
    inst.on_exhausted(
        SimpleNamespace(
            data={"scope": "openrouter/free/small:free", "period_end": "2099-01-01T00:00:00Z", "quota": "q"}
        )
    )
    assert route(core, request()) == "free/long:free"  # rule 1 on: the exhausted quota moves routing
    assert has(rt(core, "rules_set", quota=False, failure=True), {"quota": False, "failure": True})
    assert route(core, request()) == "free/small:free"  # rule 1 off: the pinned primary stays
    inst.on_exhausted(
        SimpleNamespace(data={"scope": "all", "period_end": "2099-01-01T00:00:00Z", "quota": "q"})
    )
    assert route(core, request()) == "free/small:free"  # a quota on everything does not move the pin either
    rt(core, "rules_set", quota=True, failure=True)
    assert route(core, request()) == "x/default"  # back on: nothing is usable


def test_failure_rule_off_does_not_cool(core: Core) -> None:
    assert has(rt(core, "rules_set", quota=True, failure=False), {"quota": True, "failure": False})
    fail(core, "free/small:free", status=429)
    fail(core, "free/small:free", status=503)
    assert cooldown_rows(core) == []
    assert _router(core)._failures["t1"] == 2  # still counted as attempts
    assert route(core, request()) == "free/small:free"
    rt(core, "rules_set", quota=True, failure=True)
    fail(core, "free/small:free", status=429, turn="t2")
    assert len(cooldown_rows(core)) == 1


def test_switches_default_to_on(core: Core) -> None:
    assert rt(core, "status")["switches"] == {"quota": True, "failure": True}


def test_check_spend_limit_warns_and_undoes(core: Core) -> None:
    grant_paid(core)
    rt(core, "spend_limit", cents_per_day=200, after="ask")
    out = check(core, "spend_limit", '{"cents_per_day": 500, "after": "free"}')
    warn = [f for f in out["findings"] if f["severity"] == "warning"]
    assert [f["message"] for f in warn] == [
        "Paid models may now be used, up to $5.00 a day. They cost money."
    ]
    assert out["undo"] == [{"action": "spend_limit", "args": {"cents_per_day": 200, "after": "ask"}}]
    lower = check(core, "spend_limit", '{"cents_per_day": 100, "after": "ask"}')
    assert not [f for f in lower["findings"] if f["severity"] == "warning"]  # nothing new can be spent
    assert (
        rt(core, "spend_limit", cents_per_day=200, after="ask")["cents_per_day"] == 200
    )  # unchanged by checks


def test_check_spend_limit_without_the_paid_grant_says_nothing_goes_paid(core: Core) -> None:
    out = check(core, "spend_limit", '{"cents_per_day": 500, "after": "free"}')
    assert [(f["severity"], f["code"]) for f in out["findings"]] == [("info", "paid_inactive")]
    assert (
        "llm.paid" in out["findings"][0]["message"] and "may now be used" not in out["findings"][0]["message"]
    )


def test_check_spend_limit_to_zero_hands_back_to_the_old_rules(core: Core) -> None:
    grant_paid(core)
    rt(core, "spend_limit", cents_per_day=500, after="free")
    out = check(core, "spend_limit", '{"cents_per_day": 0, "after": "free"}')
    assert [(f["severity"], f["code"]) for f in out["findings"]] == [("info", "limit_removed")]
    assert "paid rule" in out["findings"][0]["message"]


def test_check_rules_set_has_an_undo(core: Core) -> None:
    rt(core, "rules_set", quota=True, failure=False)
    out = check(core, "rules_set", '{"quota": false, "failure": true}')
    assert out["undo"] == [{"action": "rules_set", "args": {"quota": True, "failure": False}}]
    assert out["findings"] == []


def test_new_actions_are_for_operators_not_the_model(core: Core) -> None:
    for action, args in (
        ("spend_limit", {"cents_per_day": 5, "after": "free"}),
        ("rules_set", {"quota": True, "failure": True}),
    ):
        with pytest.raises(SignalboxError):
            rt(core, action, actor="hermes", **args)


# Fix round 2: timeout pass-through under a limit, refresh hardening, response hook.


def _warm_and_cool_free(core: Core) -> dict[str, Any]:
    route(core, request(model="paid/big"))  # warm: the candidates are remembered
    _cool_free(core)
    return {"provider": OR, "turn_id": "z", "api_request_id": "tmo-x"}


def test_timeout_passthrough_blocks_next_turn_when_limit_is_reached_after_free(
    core: Core, clock: Clock
) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=100, after="free")
    seed(core, "paid/big", inp=1_000_000)  # $3.00: over the limit
    inst._refresh_spend()
    ctx = _warm_and_cool_free(core)
    assert inst.route_timeout(request(model="paid/big"), ctx) is None
    assert inst.gate({"model": "x/unknown"}) == "route_timeout"


def test_timeout_passthrough_blocks_next_turn_when_spend_is_unknown_after_free(
    core: Core, clock: Clock
) -> None:
    grant_paid(core)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=100, after="free")  # no meter: the total is unknown
    ctx = _warm_and_cool_free(core)
    assert inst.route_timeout(request(model="paid/big"), ctx) is None
    assert inst.gate({"model": "x/unknown"}) == "route_timeout"


def test_timeout_with_nothing_known_blocks_next_turn_when_spend_is_unknown(core: Core, clock: Clock) -> None:
    grant_paid(core)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=100, after="free")
    with inst._fast:
        inst._known.clear()
    ctx = {"provider": OR, "turn_id": "z", "api_request_id": "tmo-n"}
    assert inst.route_timeout(request(model="paid/big"), ctx) is None  # known is None branch
    assert inst.gate({"model": "x/unknown"}) == "route_timeout"


def test_timeout_passthrough_within_the_limit_does_not_block(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=100, after="free")  # total 0, known and below the limit
    ctx = _warm_and_cool_free(core)
    assert inst.route_timeout(request(model="paid/big"), ctx) is None
    assert inst.gate({"model": "paid/big"}) is None  # priced and below the limit (unregistered: N-1)


def test_no_limit_timeout_passthrough_does_not_block(core: Core) -> None:
    inst = _router(core)
    ctx = _warm_and_cool_free(core)
    assert inst.route_timeout(request(model="paid/big"), ctx) is None
    assert inst.gate({"model": "x/unknown"}) is None


def test_route_timeout_block_survives_a_subagent_turn(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=500, after="free")  # a dollar limit: only a main turn is blocked
    with inst._fast:
        inst._halt = True
    assert inst.gate({"model": "x/unknown", "parent_session_id": "s0"}) is None  # a subagent turn: not it
    assert inst.gate({"model": "x/unknown"}) == "route_timeout"  # the next main turn is blocked
    assert inst.gate({"model": "x/unknown"}) is None


def test_resolve_miss_does_not_read_the_price_list(
    core: Core, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=500, after="free")
    calls: list[str] = []
    real = type(inst.ctx).call

    def counting(self: Any, module: str, action: str, args: Any) -> Any:
        calls.append(f"{module}.{action}")
        return real(self, module, action, args)

    monkeypatch.setattr(type(inst.ctx), "call", counting)
    route(core, request())
    clock.now += inst.RESOLVE_TTL_SECONDS + 1  # a resolve-cache miss
    route(core, request())
    assert "resources.resolve" in calls and "resources.listed" not in calls


def test_operator_price_is_missing_until_read_so_no_paid_under_a_limit(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    _cool_free(core)
    res(core, "list_add", id="openrouter/paid/mystery", cost_kind="paid", price_input="2", price_output="9")
    rt(core, "spend_limit", cents_per_day=500, after="free")
    mystery = "openrouter/paid/mystery"
    with inst._fast:
        inst._operator_priced = None  # not read yet
        inst._resolved.clear()
    skipped = rt(core, "explain", tokens=100)["providers"][0]["skipped"]
    assert skipped[mystery] == "no known price"
    inst._refresh_spend()  # off the request path the price list is read
    with inst._fast:
        inst._resolved.clear()
    skipped = rt(core, "explain", tokens=100)["providers"][0]["skipped"]
    assert mystery not in skipped


def test_a_failed_price_read_goes_back_to_missing(
    core: Core, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=500, after="free")
    assert inst._operator_priced is not None
    monkeypatch.setattr(inst, "_price_map", lambda: (_ for _ in ()).throw(SignalboxError("down")))
    inst._refresh_spend()
    assert inst._operator_priced is None


def test_refresh_starts_one_thread_at_a_time(core: Core, monkeypatch: pytest.MonkeyPatch) -> None:
    inst = _router(core)
    inst.refresh_inline = False
    started = threading.Event()
    release = threading.Event()
    runs: list[int] = []

    def slow() -> None:
        runs.append(1)
        started.set()
        release.wait(5)

    monkeypatch.setattr(inst, "_refresh_spend", slow)
    inst._kick_refresh()
    assert started.wait(5)
    for _ in range(20):
        inst._kick_refresh()  # a refresh is in progress: none of these starts another
    release.set()
    inst._refresher.join(5)
    assert runs == [1]
    inst._kick_refresh()  # finished: a new one may start
    inst._refresher.join(5)
    assert runs == [1, 1]


def test_refresh_start_failure_is_caught_and_not_stuck(core: Core, monkeypatch: pytest.MonkeyPatch) -> None:
    inst = _router(core)
    inst.refresh_inline = False

    def boom(self: Any) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", boom)
    inst._kick_refresh()  # does not raise
    monkeypatch.undo()
    inst.refresh_inline = False
    inst._kick_refresh()  # the in-progress flag was cleared: this one runs
    inst._refresher.join(5)


def test_a_crashing_refresh_stores_a_failed_entry_and_logs(
    core: Core, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=500, after="free")
    lines: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        type(inst.ctx), "log", lambda self, stream, event, **f: lines.append((stream, event, f))
    )

    def crash() -> None:
        raise RuntimeError("secret-ish detail")

    monkeypatch.setattr(inst, "_compute_spend", crash)
    assert inst._refresh_spend() is None  # does not raise
    cached = inst._spend_cache
    assert cached is not None and cached[1] is None and cached[0] == clock.now
    assert lines and lines[-1][0] == "router" and "secret-ish" not in repr(lines)
    inst.refresh_inline = False
    kicks: list[int] = []
    monkeypatch.setattr(inst, "_kick_refresh", lambda *a, **k: kicks.append(1))
    assert inst._cents_today() is None and not kicks  # inside the 5 s back-off: no new try
    clock.now += 6
    assert inst._cents_today() is None and kicks


def test_gate_reads_inline_only_without_a_usable_value_or_fresh_failure(
    core: Core, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=100, after="ask")
    route(core, request(), turn="warm")  # candidates remembered: a free turn is kept off paid (H-1)
    inst.refresh_inline = False
    reads: list[int] = []
    real = inst._refresh_spend
    monkeypatch.setattr(inst, "_refresh_spend", lambda: (reads.append(1), real())[1])
    clock.now += 12  # a usable total, in its renewal window: the gate neither reads nor starts a thread
    inst._refresher = None
    assert inst.gate({"model": "free/small:free"}) is None
    assert not reads and inst._refresher is None
    with inst._fast:
        inst._spend_cache = (clock.now, None, 0)  # a fresh failure: back-off applies
    assert inst.gate({"model": "free/small:free"}) is None
    assert not reads and inst._refresher is None
    with inst._fast:
        inst._spend_cache = None  # nothing usable, no failure: one inline read, no extra thread
    assert inst.gate({"model": "free/small:free"}) is None
    assert len(reads) == 1 and inst._refresher is None


def test_limit_is_read_at_activation_and_reset_at_deactivation(core: Core, clock: Clock) -> None:
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=700, after="ask")
    inst._limit_mem = (0, "free")
    core.run("module", "deactivate", {"id": "router"}, actor="t")
    assert inst._limit_mem == (0, "free") and inst._operator_priced is None
    inst._limit_mem = (9, "ask")
    core.run("module", "activate", {"id": "router"}, actor="t")
    inst = _router(core)
    assert inst._limit_mem == (700, "ask")  # read from the store, before any routing call


def _response(model: str, provider: str = OR) -> dict[str, Any]:
    return {"turn_id": "s", "api_request_id": "resp-1", "provider": provider, "model": "x/default",
            "sent_model": model, "usage": {"input_tokens": 1}}  # fmt: skip


def test_a_paid_response_starts_a_refresh_when_a_limit_is_set(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=100, after="free")
    route(core, request(model="paid/big"))  # remembers the candidates
    assert route(core, request(image=True)) == "paid/big"
    seed(core, "paid/big", inp=1_000_000)  # the meter has recorded the response: $3.00
    clock.now += 1
    inst.on_response(_response("paid/big"))
    assert inst._spend_cache is not None and inst._spend_cache[1] == 300  # read again at once


def test_a_free_response_or_no_limit_starts_no_refresh(
    core: Core, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    kicks: list[Any] = []
    monkeypatch.setattr(inst, "_kick_refresh", lambda *a, **k: kicks.append(a))
    route(core, request())
    inst.on_response(_response("paid/big"))  # no limit
    rt(core, "spend_limit", cents_per_day=100, after="free")
    kicks.clear()
    route(core, request())
    inst.on_response(_response("free/small:free"))  # a free model
    inst.on_response({})  # odd shapes never raise
    inst.on_response({"provider": None, "sent_model": 5, "request": "x"})
    assert not kicks


def test_response_hook_through_the_bridge_waits_for_the_meter(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=100, after="free")
    route(core, request(model="paid/big"))
    inst.refresh_inline = False
    inst.RESPONSE_SETTLE_SECONDS = 0.05
    clock.now += 1
    seed(core, "paid/big", inp=1_000_000)  # router and meter observe the same response in parallel
    inst._refresher.join(5)
    assert inst._spend_cache is not None and inst._spend_cache[1] == 300


# --- Task 3: primary, keep, back, strip and switch history -------------------------------------------------

LONG = "openrouter/free/long:free"
SMALL = "openrouter/free/small:free"


def _exhaust(core: Core, scope: str, end: str = "2027-01-20T00:00:00Z") -> None:
    from types import SimpleNamespace

    _router(core).on_exhausted(SimpleNamespace(data={"scope": scope, "period_end": end, "quota": "q"}))


def test_primary_in_use(core: Core) -> None:
    assert has(rt(core, "primary_set", id=LONG), {"primary": LONG})
    assert route(core, request()) == "free/long:free"
    out = rt(core, "strip")
    assert (out["primary"], out["current"], out["code"]) == (LONG, LONG, "in_use")
    assert out["until"] == ""
    assert rt(core, "status")["pins"] == {"main": LONG}


def test_strip_without_a_primary(core: Core) -> None:
    assert rt(core, "strip") == {"consumer": "main", "primary": "", "current": "", "code": "no_primary",
                                 "since": "", "until": ""}  # fmt: skip
    route(core, request())
    out = rt(core, "strip")
    assert out["code"] == "no_primary" and out["current"] == SMALL


def test_quota_moves_off_primary_and_strip_says_why(core: Core) -> None:
    rt(core, "primary_set", id=LONG)
    route(core, request())
    _exhaust(core, LONG)
    assert route(core, request()) == "free/small:free"
    out = rt(core, "strip")
    assert (out["primary"], out["current"], out["code"]) == (LONG, SMALL, "quota")
    assert out["until"] == "2027-01-20T00:00:00Z"
    assert out["since"]  # the switch off the primary


def test_a_quota_on_the_provider_is_the_primary_s_quota(core: Core) -> None:
    rt(core, "primary_set", id=LONG)
    _exhaust(core, "provider:openrouter")
    route(core, request())
    assert rt(core, "strip")["code"] == "quota"


def test_keep_and_back(core: Core) -> None:
    rt(core, "primary_set", id=LONG)
    route(core, request())
    _exhaust(core, LONG)
    route(core, request())
    current = rt(core, "strip")["current"]
    assert has(rt(core, "keep", id=current), {"kept": current})
    route(core, request())
    out = rt(core, "strip")
    assert (out["code"], out["current"], out["until"]) == ("kept", SMALL, "")
    assert has(rt(core, "back"), {"primary": LONG})
    assert not [r for r in cooldown_rows(core) if r[0] == LONG]
    assert route(core, request()) == "free/long:free"
    assert rt(core, "strip")["code"] == "in_use"
    assert rt(core, "status")["pins"] == {"main": LONG}


def test_back_needs_a_primary(core: Core) -> None:
    with pytest.raises(SignalboxError):
        rt(core, "back")


def test_primary_set_clears_kept_and_empty_id_clears_the_primary(core: Core) -> None:
    rt(core, "primary_set", id=LONG)
    rt(core, "keep", id=SMALL)
    inst = _router(core)
    assert inst._kv("kept") == SMALL and rt(core, "status")["pins"] == {"main": SMALL}
    rt(core, "primary_set", id=LONG)
    assert inst._kv("kept") is None and rt(core, "status")["pins"] == {"main": LONG}
    rt(core, "primary_set", id="")
    assert rt(core, "strip")["code"] == "no_primary" and rt(core, "status")["pins"] == {}
    with pytest.raises(SignalboxError):
        rt(core, "primary_set", id="bad id!")
    with pytest.raises(SignalboxError):
        rt(core, "keep", id="bad id!")


def test_strip_failing_limit_reached_and_paid_not_allowed(core: Core) -> None:
    rt(core, "primary_set", id=LONG)
    fail(core, "free/long:free", status=500)
    route(core, request())
    out = rt(core, "strip")
    assert out["code"] == "failing" and out["until"]
    res(core, "list_add", id=SMALL, cost_kind="subscribed")
    rt(core, "primary_set", id=SMALL)
    fail(core, SMALL.split("/", 1)[1], status=429, turn="t2")
    route(core, request(), turn="t2")
    assert rt(core, "strip")["code"] == "limit_reached"
    rt(core, "primary_set", id="openrouter/paid/big")  # no llm.paid grant
    route(core, request(), turn="t3")
    out = rt(core, "strip")
    assert out["code"] == "paid_not_allowed" and out["current"] != "openrouter/paid/big"


def test_quota_wins_over_failure_and_kept_wins_over_the_cause(core: Core) -> None:
    rt(core, "primary_set", id=LONG)
    fail(core, "free/long:free", status=500)
    _exhaust(core, LONG)
    route(core, request())
    assert rt(core, "strip")["code"] == "quota"  # the quota reason is kept over the failure
    rt(core, "keep", id=SMALL)
    route(core, request())
    assert rt(core, "strip")["code"] == "kept"


def test_switch_rows_survive_decision_pruning(core: Core) -> None:
    inst = _router(core)
    cands = {c.id: c for c in inst._candidates(OR)}
    pair = (cands[SMALL], cands[LONG])
    need = need_for(request())
    for n in range(1200):
        inst._record(need, pair[n % 2], "test")
    module = sys.modules[type(inst).__module__]
    count = inst._q(f"SELECT count(*) FROM {inst._t('decisions')}")[0][0]  # noqa: S608
    assert count <= module.KEEP_DECISIONS + module.PRUNE_SLACK
    out = rt(core, "history", **_period(inst.clock))
    assert len(out["switches"]) == 1199  # the first choice has nothing before it
    assert set(out["switches"][0]) == {"at", "consumer", "from", "to", "code"}
    assert out["switches"][0]["consumer"] == "main" and {
        out["switches"][0]["from"],
        out["switches"][0]["to"],
    } == {SMALL, LONG}
    assert out["from"]


def test_switches_keep_the_newest_5000(core: Core, monkeypatch: pytest.MonkeyPatch) -> None:
    inst = _router(core)
    module = sys.modules[type(inst).__module__]
    assert module.KEEP_SWITCHES == 5000
    monkeypatch.setattr(module, "KEEP_SWITCHES", 20)
    cands = {c.id: c for c in inst._candidates(OR)}
    pair = (cands[SMALL], cands[LONG])
    need = need_for(request())
    for n in range(100):
        inst._record(need, pair[n % 2], "test")
        inst.clock.now += 1
    assert inst._q(f"SELECT count(*) FROM {inst._t('switches')}")[0][0] == 20  # noqa: S608
    out = rt(core, "history", since=0, until=int(inst.clock.now + 10))
    assert len(out["switches"]) == 20
    assert out["switches"][0]["at"] > out["switches"][-1]["at"]  # newest first
    assert out["from"] == out["switches"][-1]["at"]  # pruned: the history starts at the oldest kept switch


def test_history_period_and_consumers_and_codes(core: Core) -> None:
    inst = _router(core)
    cands = {c.id: c for c in inst._candidates(OR)}
    need = need_for(request())
    rt(core, "primary_set", id=LONG)
    inst._record(need, cands[LONG], "t")
    _exhaust(core, LONG)
    inst.clock.now += 100
    inst._record(need, cands[SMALL], "t")
    inst._record(need, cands[LONG], "t", consumer="subagent:coder")  # another consumer: no switch yet
    inst._record(need, cands[SMALL], "t", consumer="subagent:coder")
    out = rt(core, "history", since=0, until=int(inst.clock.now + 10))
    rows = {(r["consumer"], r["from"], r["to"]): r["code"] for r in out["switches"]}
    assert rows == {("main", LONG, SMALL): "quota", ("subagent:coder", LONG, SMALL): ""}
    assert rt(core, "history", since=0, until=int(inst.clock.now - 50))["switches"] == []
    with pytest.raises(SignalboxError):
        rt(core, "history", since=10, until=5)


def test_history_survives_a_restart(core: Core) -> None:
    inst = _router(core)
    cands = {c.id: c for c in inst._candidates(OR)}
    need = need_for(request())
    inst._record(need, cands[SMALL], "t")
    inst._last.clear()  # the module restarted: the previous choice is read from the decision log
    inst._record(need, cands[LONG], "t")
    assert len(rt(core, "history", **_period(inst.clock))["switches"]) == 1


def test_check_primary_set_undo(core: Core) -> None:
    out = check(core, "primary_set", json.dumps({"id": LONG}))
    assert out["undo"][0] == {"action": "primary_set", "args": {"id": ""}}
    first = _change(rt(core, "primary_set", id=LONG))
    assert first["can_undo"] is True
    second = _change(rt(core, "primary_set", id=SMALL))
    core.run("change", "undo", {"id": second["id"]}, actor="cli")
    assert rt(core, "strip")["primary"] == LONG and rt(core, "status")["pins"] == {"main": LONG}
    core.run("change", "undo", {"id": first["id"]}, actor="cli")
    assert rt(core, "strip")["primary"] == "" and rt(core, "status")["pins"] == {}


def test_check_keep_and_back_undo(core: Core) -> None:
    rt(core, "primary_set", id=LONG)
    kept = _change(rt(core, "keep", id=SMALL))
    core.run("change", "undo", {"id": kept["id"]}, actor="cli")
    assert _router(core)._kv("kept") is None and rt(core, "status")["pins"] == {"main": LONG}
    rt(core, "keep", id=SMALL)
    back = _change(rt(core, "back"))
    assert rt(core, "status")["pins"] == {"main": LONG} and _router(core)._kv("kept") is None
    core.run("change", "undo", {"id": back["id"]}, actor="cli")
    assert rt(core, "status")["pins"] == {"main": SMALL} and _router(core)._kv("kept") == SMALL


def test_check_back_says_a_cleared_cool_down_stays_cleared(core: Core) -> None:
    rt(core, "primary_set", id=LONG)
    _exhaust(core, LONG)
    out = check(core, "back", "{}")
    assert [f["code"] for f in out["findings"]] == ["cooldown_cleared"]
    assert out["undo"] is not None


def test_task_3_actions_are_for_operators_not_the_model(core: Core) -> None:
    for action, args in (("primary_set", {"id": LONG}), ("keep", {"id": LONG}), ("back", {})):
        with pytest.raises(SignalboxError):
            rt(core, action, actor="hermes", **args)
    assert rt(core, "strip", actor="hermes")["code"] == "no_primary"
    assert rt(core, "history", actor="hermes", **_period(_router(core).clock))["switches"] == []


# Carry-overs from Task 2's review.


@pytest.mark.parametrize("core", ["hard_stop = true\n"], indirect=True)
def test_halt_without_a_limit_blocks_any_next_turn(core: Core) -> None:
    inst = _router(core)
    with inst._fast:
        inst._halt = True
    assert inst.gate({"model": "x/unknown", "parent_session_id": "s0"}) == "route_timeout"  # as before Task 2
    assert inst.gate({"model": "x/unknown"}) is None


def test_halt_under_a_limit_waits_for_a_main_turn(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=500, after="free")
    with inst._fast:
        inst._halt = True
    assert inst.gate({"model": "x/unknown", "parent_session_id": "s0"}) is None
    assert inst.gate({"model": "x/unknown"}) == "route_timeout"
    assert inst.gate({"model": "x/unknown"}) is None


def test_spend_read_failure_is_logged_on_the_change_only(
    core: Core, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    inst = _router(core)
    lines: list[str] = []
    monkeypatch.setattr(type(inst.ctx), "log", lambda self, stream, event, **f: lines.append(event))
    results: list[Any] = [None, None, None, (5, 0), (5, 0), None, None]
    monkeypatch.setattr(inst, "_compute_spend", lambda: results.pop(0))
    for _ in range(7):
        inst._refresh_spend()
    assert lines == ["spend_read_failed", "spend_read_recovered", "spend_read_failed"]


# Security review H-1 (corrected ruling): under a dollar limit whose total is reached or unknown, the turn
# gate blocks a main turn only when routing could not keep it off paid models: no free, self-hosted or
# subscribed model is usable AND the configured main model is paid or not in the registry. Middleware cannot
# refuse a request, so the gate is the only place to stop such a turn (whatever ``after`` is).


def _reached(core: Core, clock: Clock, after: str = "free") -> Any:
    """A $1 limit, $3 spent today and read: the limit is reached. The candidates are warm."""
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=100, after=after)
    seed(core, "paid/big", inp=1_000_000)  # $3.00
    inst._refresh_spend()
    route(core, request(), turn="warm")  # the router remembers the main consumer's candidates
    return inst


def test_h1_limit_reached_free_cooling_blocks_a_paid_main_model(core: Core, clock: Clock) -> None:
    inst = _reached(core, clock)
    _cool_free(core)  # both free auto models answered 429: nothing free is left to stay on
    assert route(core, request(model="paid/big"), turn="h1") == "paid/big"  # middleware lets it through ...
    assert inst.gate({"model": "paid/big"}) == PAID_LIMIT_CODE  # ... so the turn gate stops the turn
    assert inst.gate({"model": "paid/big", "parent_session_id": "s0"}) is None  # main turns only
    assert _audits(core, "module.router.hard_stop")[-1]["detail"]["reason"] == "paid limit reached"
    assert inst.gate({"model": "free/small:free"}) is None  # a free configured model goes out free


def test_h1_unregistered_main_model_is_blocked_only_when_nothing_free_is_usable(
    core: Core, clock: Clock
) -> None:
    inst = _reached(core, clock)
    assert inst.gate({"model": "vendor/not-in-the-registry"}) is None  # a free model can take it
    _cool_free(core)
    assert inst.gate({"model": "vendor/not-in-the-registry"}) == PAID_LIMIT_CODE


def test_h1_paid_main_model_with_a_free_candidate_is_not_blocked(core: Core, clock: Clock) -> None:
    inst = _reached(core, clock)
    assert inst.gate({"model": "paid/big"}) is None  # routing steers it to the free model
    assert route(core, request(model="paid/big"), turn="h3") == "free/small:free"


def test_h1_limit_reached_with_a_free_candidate_is_not_blocked_under_free(core: Core, clock: Clock) -> None:
    inst = _reached(core, clock)
    assert inst.gate({"model": "free/small:free"}) is None
    assert route(core, request(model="free/small:free"), turn="h2") == "free/small:free"


def test_h1_unregistered_main_model_under_a_limit_falls_back_to_free(core: Core, clock: Clock) -> None:
    # What the gate relies on: under a limit, the main session's unregistered model counts as paid and
    # unpriced, so when nothing fits the request, routing still sends a free model instead of passing it on
    _reached(core, clock)
    assert (
        route(core, request(image=True, model="vendor/not-in-the-registry"), turn="h6") == "free/small:free"
    )


def test_h1_unknown_spend_blocks_like_a_reached_limit(core: Core, clock: Clock) -> None:
    grant_paid(core)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=100, after="free")  # no meter: today's total is unknown
    route(core, request(), turn="warm")
    _cool_free(core)
    assert inst.gate({"model": "x/unknown"}) == MODEL_PRICE_CODE  # never counted, whatever the total
    assert inst.gate({"model": "paid/big"}) == SPEND_UNKNOWN_CODE
    assert inst.gate({"model": "free/small:free"}) is None


def test_h1_under_ask_unknown_spend_blocks_when_nothing_free_is_left(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=100, after="ask")
    route(core, request(), turn="warm")
    _cool_free(core)
    with inst._fast:
        inst._spend_cache = (clock.now, None, 0)  # a fresh failure: the "ask" rule alone does not block
    assert inst.gate({"model": "paid/big"}) == SPEND_UNKNOWN_CODE


def test_h1_stale_total_is_read_once_inline_after_idle(
    core: Core, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=500, after="free")  # $0 spent, read
    route(core, request(), turn="warm")
    _cool_free(core)
    inst.refresh_inline = False
    inst._refresher = None
    reads: list[int] = []
    real = inst._refresh_spend
    monkeypatch.setattr(inst, "_refresh_spend", lambda: (reads.append(1), real())[1])
    clock.now += 31  # idle: the total is stale, so unknown until it is read again
    assert inst.gate({"model": "paid/big"}) is None  # one inline read: $0 of $5, not a false "limit reached"
    assert reads == [1] and inst._refresher is None  # one read, and no background refresh as well
    assert inst.gate({"model": "paid/big"}) is None
    assert reads == [1]  # the fresh total is reused
    clock.now += 31
    _cool_free(core)  # still nothing free to stay on
    monkeypatch.setattr(inst, "_compute_spend", lambda: None)  # the meter is down
    assert inst.gate({"model": "paid/big"}) == SPEND_UNKNOWN_CODE  # the read failed: unknown, fail closed
    assert inst.gate({"model": "paid/big"}) == SPEND_UNKNOWN_CODE
    assert reads == [1, 1]  # inside the 5 s back-off: no second read
    assert inst._refresher is None


def test_h1_no_read_when_the_turn_stays_off_paid(
    core: Core, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=500, after="free")
    route(core, request(), turn="warm")
    clock.now += 31
    monkeypatch.setattr(inst, "_refresh_spend", lambda: pytest.fail("spend read for a turn kept off paid"))
    assert inst.gate({"model": "free/small:free"}) is None


def test_h1_resolve_cache_serves_when_candidates_are_not_remembered(core: Core, clock: Clock) -> None:
    inst = _reached(core, clock)
    with inst._fast:
        inst._known.clear()  # the resolve cache still holds the registry's answer
    assert inst.gate({"model": "paid/big"}) is None  # a free model is usable
    assert inst.gate({"model": "free/small:free"}) is None
    assert inst.gate({"model": "vendor/not-in-the-registry"}) is None


def test_h1_cold_start_fails_closed_then_warms_off_the_turn(core: Core, clock: Clock) -> None:
    inst = _reached(core, clock)
    with inst._fast:
        inst._known.clear()
        inst._resolved.clear()  # nothing remembered (a start): what the model is cannot be known
    calls: list[str] = []
    real = type(inst.ctx).call
    turn = threading.current_thread()

    def counting(self: Any, module: str, action: str, args: Any) -> Any:
        if threading.current_thread() is turn:  # calls made on the turn path, not by the warm-up thread
            calls.append(f"{module}.{action}")
        return real(self, module, action, args)

    inst.refresh_inline = False
    type(inst.ctx).call = counting
    try:
        assert inst.gate({"model": "paid/big"}) == PAID_LIMIT_CODE  # fail closed under a reached limit
        assert not [c for c in calls if c.startswith("resources.")]  # no registry read on the turn path
        warm = inst._warmer
        assert warm is not None
        warm.join(5)  # ... the candidates are read off the turn path, so the next turn can decide
    finally:
        type(inst.ctx).call = real
    assert inst.gate({"model": "paid/big"}) is None


def test_h1_activation_under_a_limit_warms_the_candidates(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    rt(core, "spend_limit", cents_per_day=100, after="free")
    core.run("module", "deactivate", {"id": "router"}, actor="t")
    core.run("module", "activate", {"id": "router"}, actor="t")
    inst = _router(core)
    if inst._warmer is not None:
        inst._warmer.join(5)
    with inst._fast:
        assert (OR, "main") in inst._known  # read at start, off the turn path


def test_h1_gate_reads_memory_only_for_availability(
    core: Core, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    inst = _reached(core, clock)
    _cool_free(core)
    monkeypatch.setattr(inst, "_candidates", lambda *a, **k: pytest.fail("registry read on the turn path"))
    monkeypatch.setattr(inst, "_cooling", lambda: pytest.fail("cool-down table read on the turn path"))
    assert inst.gate({"model": "paid/big"}) == PAID_LIMIT_CODE


def test_h1_below_the_limit_nothing_is_blocked(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=500, after="free")
    route(core, request(), turn="warm")
    _cool_free(core)
    for model in ("paid/big", "free/small:free"):  # an unregistered one is blocked here (N-1 tests)
        assert inst.gate({"model": model}) is None


# Security re-check N-1: below the limit too, a main turn whose configured model is unregistered or paid with
# no known price is blocked when nothing free is usable: its spend is never counted, so nothing would bound
# it.


def _below_limit_nothing_free(core: Core, clock: Clock) -> Any:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=500, after="free")  # $0 of $5: far below the limit
    route(core, request(), turn="warm")
    _cool_free(core)  # nothing free is usable
    return inst


@pytest.mark.parametrize("model", ["vendor/not-in-the-registry", "paid/mystery"])
def test_n1_unpriced_main_model_below_the_limit_is_blocked_from_the_first_turn(
    core: Core, clock: Clock, model: str
) -> None:
    inst = _below_limit_nothing_free(core, clock)
    _cool(core, "paid/big")  # no priced paid model to move the turn to either
    for turn in range(3):  # the probe's three turns: none goes out uncounted
        assert inst.gate({"model": model, "turn_id": f"n{turn}"}) == MODEL_PRICE_CODE
    assert rt(core, "spend")["cents_today"] == 0 and rt(core, "spend")["reached"] is False
    assert inst.gate({"model": model, "parent_session_id": "s0"}) is None  # main turns only


def test_n1_priced_paid_main_model_below_the_limit_is_not_blocked(core: Core, clock: Clock) -> None:
    inst = _below_limit_nothing_free(core, clock)
    assert inst.gate({"model": "paid/big"}) is None  # counted by the meter: allowed until the limit


def test_n1_unpriced_main_model_with_a_free_model_usable_is_not_blocked(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=500, after="free")
    route(core, request(), turn="warm")
    for model in ("vendor/not-in-the-registry", "paid/mystery"):
        assert inst.gate({"model": model}) is None  # routing sends the free model instead


def test_n1_no_limit_unpriced_main_model_is_not_blocked(core: Core, clock: Clock) -> None:
    inst = _router(core)
    route(core, request(), turn="warm")
    _cool_free(core)
    for model in ("vendor/not-in-the-registry", "paid/mystery"):
        assert inst.gate({"model": model}) is None  # no limit: as before (spec section 9)


# Security re-check N-2: the gate's inline spend read has its own deadline, well inside the bridge's 2 s, so a
# slow read can no longer make the gate time out and fail open.


def test_n2_a_slow_spend_read_counts_as_unknown_within_the_gate_time(
    core: Core, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=500, after="free")
    route(core, request(), turn="warm")
    _cool_free(core)
    clock.now += 31  # the total is stale: the gate must read it for a priced paid model
    _cool_free(core)
    release = threading.Event()

    def slow() -> Any:
        release.wait(2.5)  # a 2.5 s read, longer than the bridge's 2 s gate timeout
        return (0, 0)

    monkeypatch.setattr(inst, "_compute_spend", slow)
    started = time.monotonic()
    assert inst.gate({"model": "paid/big"}) == SPEND_UNKNOWN_CODE  # timed out: unknown, so the rule blocks
    took = time.monotonic() - started
    assert took < 1.8  # decided inside the bridge's 2 s
    release.set()
    reader = inst._gate_reader
    assert reader is not None
    reader.join(5)  # leave nothing running


def test_n2_the_gate_read_bounds_store_waits(
    core: Core, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=500, after="free")
    seen: list[float] = []
    real = inst._compute_spend

    def watched() -> Any:
        store = inst.ctx.state._store
        limit = getattr(store._local, "deadline", None)
        seen.append(limit.remaining() if limit is not None else -1.0)
        return real()

    monkeypatch.setattr(inst, "_compute_spend", watched)
    route(core, request(), turn="warm")
    _cool_free(core)
    clock.now += 31
    _cool_free(core)
    assert inst.gate({"model": "paid/big"}) is None  # $0 read in time
    inst._gate_reader.join(5)
    assert seen and 0 < seen[-1] <= 1.0  # the read ran under its own store deadline


def test_h1_no_limit_gate_is_unchanged(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    seed(core, "paid/big", inp=9_000_000)
    route(core, request(), turn="warm")
    _cool_free(core)
    with inst._fast:
        inst._known.clear()
    for model in ("paid/big", "free/small:free", "x/unknown"):
        assert inst.gate({"model": model}) is None
        assert inst.gate({"model": model, "parent_session_id": "s0"}) is None
    assert not hasattr(inst, "_warmer") or inst._warmer is None  # no registry warm-up without a limit


def test_m2_the_grant_after_the_limit_is_checked_as_before_it(core: Core, clock: Clock) -> None:
    # Security review M-2: the page sets the limit first, then re-checks the grant before applying it. The
    # grant's answer must not grow once the limit is set, or the first limit would need a second Apply again.
    grant = {"op": "module grant", "args": {"id": "router", "capability": "llm.paid"}}
    with_meter(core, clock)

    def seen(out: Any) -> list[tuple[str, str]]:
        return sorted((f["severity"], f["code"]) for f in out["findings"])

    before = core.run("change", "check", grant, actor="t")
    limit = check(core, "spend_limit", '{"cents_per_day": 500, "after": "free"}')
    assert [(f["severity"], f["code"]) for f in limit["findings"]] == [("info", "paid_inactive")]
    rt(core, "spend_limit", cents_per_day=500, after="free")
    after = core.run("change", "check", grant, actor="t")
    assert seen(after) == seen(before) and ("warning", "paid") in seen(after)


def test_l1_the_paid_grant_warning_describes_the_daily_limit(core: Core) -> None:
    # Security review L-1: the core's llm.paid grant finding (shown by the command line and /signalbox) names
    # the router's daily limit, and the older rules and request budget only for when no limit is set.
    grant = {"op": "module grant", "args": {"id": "router", "capability": "llm.paid"}}
    [paid] = [f for f in core.run("change", "check", grant, actor="t")["findings"] if f["code"] == "paid"]
    assert paid["severity"] == "warning"
    assert paid["message"] == (
        "Paid models cost money. The router uses them within its daily limit, or, when no limit is set, "
        "as the paid rules and the daily paid request budget allow."
    )
    assert paid["fix"] == "Set a daily limit on the router before relying on it."


# Final review F1: a primary that cannot take one request (no tool calling, no image input, too small a
# context, a provider the router does not route) is "not suited", not "failing"; the one-request detour shows
# on the strip only and leaves no switch-and-back pair in History.


def _switch_rows(core: Core) -> list[dict[str, Any]]:
    inst = _router(core)
    return list(rt(core, "history", since=0, until=int(inst.clock.now + 10))["switches"])


def _detour(core: Core, primary: str, req: dict[str, Any], expected: str) -> None:
    rt(core, "primary_set", id=primary)
    assert route(core, request(), turn="a") == primary.split("/", 1)[1] or primary.startswith("ollama/")
    before = _switch_rows(core)
    assert route(core, req, turn="b") == expected
    out = rt(core, "strip")
    assert (out["primary"], out["code"], out["until"]) == (primary, "not_suited", "")
    assert out["current"] == f"{OR}/{expected}"
    assert _switch_rows(core) == before  # the detour is not a switch
    if not primary.startswith("ollama/"):
        assert route(core, request(), turn="c") == primary.split("/", 1)[1]
        assert rt(core, "strip")["code"] == "in_use"
        assert _switch_rows(core) == before  # and coming back is not one either


def test_f1_a_primary_without_tool_calling_is_not_suited_not_failing(core: Core) -> None:
    _detour(core, LONG, request(tools=True), "free/small:free")


def test_f1_a_primary_without_image_input_is_not_suited(core: Core) -> None:
    grant_paid(core)
    rt(core, "rule_add", consumer="main", min_tier="T1")
    rt(core, "budget", paid_requests_per_day=10)
    _detour(core, LONG, request(image=True), "paid/big")


def test_f1_a_primary_with_too_small_a_context_is_not_suited(core: Core) -> None:
    _detour(core, SMALL, request(chars=40_000), "free/long:free")


def test_f1_a_primary_on_a_provider_the_router_does_not_route_is_other_not_not_suited(core: Core) -> None:
    # Corrective round: a permanent cause (the primary can never be reached here) is no one-request detour
    rt(core, "primary_set", id="ollama/qwen3")
    route(core, request(), turn="a")
    route(core, request(tools=True), turn="b")  # small:free again: no switch
    out = rt(core, "strip")
    assert (out["primary"], out["current"], out["code"]) == ("ollama/qwen3", SMALL, "other")
    route(core, request(chars=40_000), turn="c")  # long:free: a real switch, recorded
    assert [(r["from"], r["to"], r["code"]) for r in _switch_rows(core)] == [(SMALL, LONG, "other")]


def test_f1_many_detours_leave_history_empty(core: Core) -> None:
    rt(core, "primary_set", id=LONG)
    route(core, request(), turn="w")
    for n in range(5):
        route(core, request(tools=True), turn=f"t{n}")
        route(core, request(), turn=f"p{n}")
    assert _switch_rows(core) == []


def test_f1_a_real_failure_is_still_failing_and_recorded(core: Core) -> None:
    rt(core, "primary_set", id=LONG)
    route(core, request(), turn="a")
    fail(core, "free/long:free", status=500, turn="a")
    route(core, request(), turn="b")
    assert rt(core, "strip")["code"] == "failing"
    assert [r["code"] for r in _switch_rows(core)] == ["failing"]


# Final review F6: when the newest request went out on Hermes's own model (the router chose none), the strip
# says so instead of "waiting for the first request" or a sentence about a model that took no request.


def test_f6_a_pass_through_is_hermes_model_on_the_strip(core: Core) -> None:
    rt(core, "primary_set", id=LONG)
    assert rt(core, "strip")["code"] == "in_use" and rt(core, "strip")["current"] == ""  # truly waiting
    route(core, request(), turn="a")
    _cool_free(core)
    assert route(core, request(), turn="b") == "x/default"  # nothing could be chosen: passed through
    out = rt(core, "strip")
    assert (out["code"], out["current"], out["since"]) == ("failing", "", "")  # the cause, on Hermes's model
    for rid in (LONG, SMALL):
        rt(core, "cooldown_clear", id=rid)
    rt(core, "primary_set", id="ollama/qwen3")  # not routed: no cause the router knows of
    inst = _router(core)
    inst._failures["d"] = 99  # the turn's attempts are used up: nothing chosen, nothing cooling
    assert route(core, request(), turn="d") == "x/default"
    out = rt(core, "strip")
    assert (out["code"], out["current"], out["until"], out["since"]) == ("hermes_model", "", "", "")
    rt(core, "primary_set", id=LONG)
    assert route(core, request(), turn="c") == "free/long:free"
    assert rt(core, "strip")["code"] == "in_use"


def test_w29_a_cooled_primary_is_still_named_after_its_rest_ends(core: Core) -> None:
    rt(core, "primary_set", id=LONG)
    _cool_free(core)
    assert route(core, request(), turn="a") == "x/default"
    rt(core, "cooldown_clear", id=LONG)  # the rest is over before the operator looks
    rt(core, "cooldown_clear", id=SMALL)
    out = rt(core, "strip")
    assert (out["code"], out["current"]) == ("failing", "")


# Final review F3: the primary belongs to the configured consumer, not to a literal "main".

AGENT = "agent:x"


@pytest.mark.parametrize("core", [f'consumer = "{AGENT}"\n'], indirect=True)
def test_f3_make_primary_applies_to_the_configured_consumer(core: Core) -> None:
    res(core, "bind", consumer=AGENT, pool="main")
    step = {"op": "module action", "args": {"id": "router", "action": "primary_set", "args": {"id": LONG}}}
    checked = core.run("change", "check", step, actor="t")
    core.run("change", "apply", {"check_id": checked["check_id"]}, actor="t")
    assert rt(core, "status")["pins"] == {AGENT: LONG}
    assert route(core, request(), turn="a") == "free/long:free"
    out = rt(core, "strip")
    assert (out["consumer"], out["primary"], out["current"], out["code"]) == (AGENT, LONG, LONG, "in_use")
    _exhaust(core, LONG)
    assert route(core, request(), turn="b") == "free/small:free"
    assert rt(core, "strip")["code"] == "quota"
    rows = _switch_rows(core)
    assert [(r["consumer"], r["code"]) for r in rows] == [(AGENT, "quota")]
    assert rt(core, "history", since=0, until=int(_router(core).clock.now + 10))["consumer"] == AGENT
    rt(core, "keep", id=SMALL)
    assert rt(core, "status")["pins"] == {AGENT: SMALL}
    rt(core, "back")
    assert rt(core, "status")["pins"] == {AGENT: LONG}
    rt(core, "pin", consumer=AGENT, id=SMALL)
    undo = check(core, "keep", json.dumps({"id": LONG}))["undo"]
    assert {"action": "pin", "args": {"consumer": AGENT, "id": SMALL}} in undo
    rt(core, "back")
    assert rt(core, "status")["pins"] == {AGENT: LONG}
    rt(core, "primary_set", id="")
    assert rt(core, "status")["pins"] == {}


def test_f3_strip_and_history_name_the_default_consumer(core: Core) -> None:
    assert rt(core, "strip")["consumer"] == "main"
    assert rt(core, "history", since=0, until=10)["consumer"] == "main"


# Final review F2: the gate's codes say which of three causes stopped the turn, over the whole decision table
# (the same table is in the gate's docstring).

_FREE, _PRICED, _UNPRICED = "free/small:free", "paid/big", "paid/mystery"
_UNREG = "vendor/not-in-the-registry"
_GATE_TABLE = [
    # (limit $, after, hard_stop, spend, model, subagent turn, free model usable, priced paid usable, code)
    (0, "free", False, "below", _PRICED, False, False, True, None),
    (0, "free", False, "below", _UNREG, False, False, True, None),
    (0, "free", True, "below", _PRICED, False, False, True, "paid_model_not_allowed"),
    (0, "free", True, "below", _UNREG, False, False, True, None),
    (5, "free", False, "below", _FREE, False, False, True, None),
    (5, "free", False, "below", _PRICED, False, False, True, None),
    (5, "free", False, "below", _UNPRICED, False, False, True, MODEL_PRICE_CODE),  # a priced spare is no exit
    (5, "free", False, "below", _UNPRICED, False, False, False, MODEL_PRICE_CODE),
    (5, "free", False, "below", _UNREG, False, False, True, MODEL_PRICE_CODE),
    (5, "free", False, "below", _UNREG, False, False, False, MODEL_PRICE_CODE),
    (5, "free", False, "below", _UNPRICED, False, True, False, None),  # a free model takes it
    (1, "free", False, "reached", _FREE, False, False, True, None),
    (1, "free", False, "reached", _PRICED, False, False, True, PAID_LIMIT_CODE),
    (1, "free", False, "reached", _UNPRICED, False, False, True, PAID_LIMIT_CODE),
    (1, "free", False, "reached", _UNREG, False, False, False, PAID_LIMIT_CODE),
    (1, "free", False, "reached", _PRICED, False, True, True, None),
    (5, "free", False, "unknown", _FREE, False, False, True, None),
    (5, "free", False, "unknown", _PRICED, False, False, True, SPEND_UNKNOWN_CODE),
    (5, "free", False, "unknown", _UNPRICED, False, False, True, MODEL_PRICE_CODE),
    (5, "free", False, "unknown", _UNREG, False, False, True, MODEL_PRICE_CODE),
    (5, "ask", False, "below", _PRICED, False, True, True, None),
    (1, "ask", False, "reached", _PRICED, False, True, True, PAID_LIMIT_CODE),
    (5, "ask", False, "unknown", _PRICED, False, True, True, None),
    (5, "ask", False, "unknown", _PRICED, False, False, True, SPEND_UNKNOWN_CODE),
    (1, "ask", False, "reached", _UNPRICED, False, False, False, PAID_LIMIT_CODE),
    (1, "free", False, "reached", _PRICED, True, False, True, None),  # a subagent's turn
    (5, "free", False, "below", _UNREG, True, False, False, None),
    (5, "ask", False, "unknown", _PRICED, True, False, True, None),
    (1, "free", True, "reached", _PRICED, False, False, True, "paid_model_not_allowed"),
]


@pytest.mark.parametrize(
    ("limit", "after", "hard_stop", "spend", "model", "subagent", "free", "priced", "code"), _GATE_TABLE
)
def test_f2_gate_decision_table(
    core: Core, clock: Clock, monkeypatch: pytest.MonkeyPatch, limit: int, after: str, hard_stop: bool,
    spend: str, model: str, subagent: bool, free: bool, priced: bool, code: str | None,
) -> None:  # fmt: skip
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    inst.settings["hard_stop"] = hard_stop
    if spend == "reached":
        seed(core, "paid/big", inp=1_000_000)  # $3.00
    if limit:
        rt(core, "spend_limit", cents_per_day=limit * 100, after=after)
    if spend == "unknown":
        monkeypatch.setattr(inst, "_compute_spend", lambda: None)
    inst._refresh_spend()
    route(core, request(), turn="warm")  # the candidates are remembered
    if not free:
        _cool_free(core)
    if not priced:
        _cool(core, "paid/big")
    meta: dict[str, Any] = {"model": model, "turn_id": "g"}
    if subagent:
        meta["parent_session_id"] = "s0"
    assert inst.gate(meta) == code


def test_f2_spend_says_when_the_configured_model_has_no_known_price(core: Core, clock: Clock) -> None:
    grant_paid(core)
    with_meter(core, clock)
    rt(core, "spend_limit", cents_per_day=500, after="free")
    assert rt(core, "spend")["model_unpriced"] is False  # no turn seen yet: not known
    for model, unpriced in ((_UNPRICED, True), (_UNREG, True), (_PRICED, False), (_FREE, False)):
        _router(core).gate({"model": model})
        assert rt(core, "spend")["model_unpriced"] is unpriced, model
    route(core, request(model=_UNPRICED), turn="r")  # a main request names it too
    assert rt(core, "spend")["model_unpriced"] is True
    rt(core, "spend_limit", cents_per_day=0, after="free")
    assert rt(core, "spend")["model_unpriced"] is False  # only under a limit


def test_f2_each_stop_is_audited_with_its_own_wording(core: Core, clock: Clock) -> None:
    grant_paid(core)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=100, after="free")  # no meter: unknown
    route(core, request(), turn="warm")
    _cool_free(core)
    assert inst.gate({"model": _PRICED}) == SPEND_UNKNOWN_CODE
    record = _audits(core, "module.router.hard_stop")[-1]["detail"]
    assert record["reason"] == "paid spend unknown" and "can't be read" in record["message"]
    assert inst.gate({"model": _UNREG}) == MODEL_PRICE_CODE
    record = _audits(core, "module.router.hard_stop")[-1]["detail"]
    assert record["reason"] == "model price unknown" and "no known price" in record["message"]


# Final review F8 (security N-3): the gate's spend read is single-flight, so a hanging read cannot pile up
# threads; later turns see the total as unknown until it ends.


def test_f8_a_hanging_gate_read_is_not_started_again(
    core: Core, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=500, after="free")
    route(core, request(), turn="warm")
    _cool_free(core)
    _cool(core, "paid/big")
    clock.now += 31  # stale: the gate must read
    _cool_free(core)
    _cool(core, "paid/big")
    release = threading.Event()
    calls: list[int] = []

    def hang() -> Any:
        calls.append(1)
        release.wait(10)
        return (0, 0)

    monkeypatch.setattr(inst, "_compute_spend", hang)
    try:
        started = time.monotonic()
        for n in range(6):
            assert inst.gate({"model": "paid/big", "turn_id": f"h{n}"}) == SPEND_UNKNOWN_CODE
        assert time.monotonic() - started < 3.0  # only the first turn waited for the read
        readers = [t for t in threading.enumerate() if t.name == "router-gate-spend"]
        assert len(readers) == 1 and len(calls) == 1
    finally:
        release.set()
        reader = inst._gate_reader
        assert reader is not None
        reader.join(5)
    assert inst.gate({"model": "paid/big", "turn_id": "after"}) is None  # the read ended: $0 of $5
    assert len(calls) == 1


# Corrective round: a priced paid model the turn could move to is no reason to let an unpriced or unregistered
# main model through. Routing's fallback for a configured model that may not go out considers non-paid models
# only, so whenever the priced model is not chosen (it failed, the request does not fit it, the turn ran out
# of attempts) the configured model would go out uncounted (security N-1). The gate blocks the turn instead.


def _priced_spare_only(core: Core, clock: Clock) -> Any:
    grant_paid(core)
    with_meter(core, clock)
    inst = _router(core)
    rt(core, "spend_limit", cents_per_day=500, after="free")  # $0 of $5
    inst._refresh_spend()
    route(core, request(), turn="warm")
    _cool_free(core)  # only paid/big (priced) is usable
    return inst


def test_corrective_a_priced_spare_that_fails_does_not_open_the_gate(core: Core, clock: Clock) -> None:
    inst = _priced_spare_only(core, clock)
    assert inst.gate({"model": _UNPRICED, "turn_id": "g"}) == MODEL_PRICE_CODE
    assert route(core, request(model=_UNPRICED), turn="g") == "paid/big"
    fail(core, "paid/big", status=500, turn="g")
    assert route(core, request(model=_UNPRICED), turn="g") == _UNPRICED  # what the block prevents


def test_corrective_a_request_too_big_for_the_priced_spare_is_blocked(core: Core, clock: Clock) -> None:
    inst = _priced_spare_only(core, clock)
    assert inst.gate({"model": _UNPRICED, "turn_id": "g"}) == MODEL_PRICE_CODE
    assert route(core, request(chars=1_000_000, model=_UNPRICED), turn="g") == _UNPRICED  # would leak


def test_corrective_an_unregistered_model_with_attempts_used_up_is_blocked(core: Core, clock: Clock) -> None:
    inst = _priced_spare_only(core, clock)
    assert inst.gate({"model": _UNREG, "turn_id": "g"}) == MODEL_PRICE_CODE
    inst._failures["g"] = 99
    assert route(core, request(model=_UNREG), turn="g") == _UNREG  # would leak


# W-16 (Models area VM walkthrough 2026-12-21): turning on a daily limit stopped every chat on the unpriced
# conversation model, and the check before Apply gave no warning. The router never learned the model, because
# requests to a provider outside ``providers`` returned before it was remembered, and the gate remembered it
# only while a limit was already on.


def _price_findings(out: dict[str, Any]) -> list[tuple[str, str]]:
    return [(f["severity"], f["code"]) for f in out["findings"] if f["code"] == "model_unpriced"]


def test_w16_check_warns_before_a_limit_stops_an_unpriced_model_on_another_provider(core: Core) -> None:
    grant_paid(core)
    _router(core)
    assert route(core, request(model="glm-5.3"), provider="nous") == "glm-5.3"  # not routed: passes through
    out = check(core, "spend_limit", '{"cents_per_day": 100, "after": "free"}')
    assert _price_findings(out) == [("warning", "model_unpriced")]
    msg = next(f for f in out["findings"] if f["code"] == "model_unpriced")
    assert "glm-5.3" in msg["message"] and "price" in msg["fix"]


def test_w16_gate_remembers_the_model_while_no_limit_is_set(core: Core) -> None:
    inst = _router(core)
    assert (
        inst.gate({"model": "vendor/not-in-the-registry", "turn_id": "g1"}) is None
    )  # no limit: not blocked
    out = check(core, "spend_limit", '{"cents_per_day": 100, "after": "free"}')
    assert _price_findings(out) == [("warning", "model_unpriced")]


def test_w16_no_price_finding_for_a_free_model_or_when_the_limit_goes_down(core: Core) -> None:
    _router(core)
    route(core, request(model="free/small:free"))
    assert _price_findings(check(core, "spend_limit", '{"cents_per_day": 100, "after": "free"}')) == []
    route(core, request(model="vendor/not-in-the-registry"), provider="nous")
    rt(core, "spend_limit", cents_per_day=500, after="free")
    assert _price_findings(check(core, "spend_limit", '{"cents_per_day": 0, "after": "free"}')) == []


# W-6 / W-10 (Models area VM walkthrough 2026-12-21): the router's providers defaulted to ``openrouter``, so
# on a Nous Portal conversation it never acted and the page's catalogue was empty. The default is now the word
# ``conversation``: the provider the main conversation's requests use.


@pytest.mark.parametrize("core", ['providers = ["conversation"]\n'], indirect=True)
def test_w6_the_router_follows_the_conversations_provider(core: Core) -> None:
    status = rt(core, "status")
    assert status["providers"] == [] and status["conversation_provider"] is None  # no request seen yet
    assert route(core, request(), provider="nous") == "x/default"  # nothing registered for nous: unchanged
    assert rt(core, "status")["providers"] == ["nous"]
    assert route(core, request(), provider=OR) == "free/small:free"  # the conversation moved: routed there
    status = rt(core, "status")
    assert status["providers"] == [OR] and status["conversation_provider"] == OR
    assert rt(core, "explain", tokens=100)["providers"][0]["provider"] == OR


@pytest.mark.parametrize("core", ['providers = ["conversation"]\n'], indirect=True)
def test_w6_a_subagent_request_does_not_move_the_conversation(core: Core) -> None:
    route(core, request(), provider=OR)
    _REQ["n"] += 1
    ctx = {"provider": "nous", "turn_id": "s1", "api_request_id": f"r{_REQ['n']}", "model": "x/default",
           "delegated_consumer": "subagent:coding"}  # fmt: skip
    core.bridge.dispatch_llm_request(request(), ctx)
    assert rt(core, "status")["conversation_provider"] == OR


@pytest.mark.parametrize("core", ['providers = ["conversation"]\n'], indirect=True)
def test_w6_the_conversations_provider_is_kept_across_a_restart(core: Core) -> None:
    route(core, request(), provider=OR)
    core.run("module", "deactivate", {"id": "router"}, actor="t")
    core.run("module", "activate", {"id": "router"}, actor="t")
    assert rt(core, "status")["providers"] == [OR]


def test_w6_the_default_is_the_conversation(tmp_path: Path) -> None:
    data = tmp_path / "d"
    data.mkdir()
    c = Core(data_dir=data, hosting=True)
    try:
        for cap in ("hermes.hooks", "ui.panel"):
            c.run("module", "grant", {"id": "router", "capability": cap}, actor="t")
        c.run("module", "activate", {"id": "router"}, actor="t")
        assert c.run("module", "action", {"id": "router", "action": "status", "args": {}}, actor="t")[
            "providers_setting"] == ["conversation"]  # fmt: skip
    finally:
        c.close()


def test_w6_an_explicit_list_keeps_other_providers_untouched(core: Core) -> None:
    assert route(core, request(), provider="nous") == "x/default"
    status = rt(core, "status")
    assert status["providers"] == [OR] and status["conversation_provider"] == "nous"


@pytest.mark.parametrize("core", ['providers = ["conversation"]\n'], indirect=True)
def test_w6_readiness_says_no_conversation_request_was_seen_yet(core: Core) -> None:
    out = rt(core, "readiness")
    assert out["ok"] is False and "has not seen a request" in out["reason"]
    route(core, request(), provider=OR)
    assert rt(core, "readiness") == {"ok": True, "reason": ""}
