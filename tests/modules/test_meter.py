"""M4 meter: exact totals, cost estimate, thresholds once per period, forecast, no text, router reaction."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from hermes_signalbox.contract import run_contract
from hermes_signalbox.core import BUILTIN_MODULES, Core
from hermes_signalbox.errors import SignalboxError

pytestmark = pytest.mark.bundled_modules
MODULE_DIR = Path(BUILTIN_MODULES) / "meter"
OR = "openrouter"
T0 = datetime(2026, 11, 20, 10, 0, tzinfo=UTC).timestamp()

PRICES = {
    OR: {
        "models": {
            "paid/big": {"cost": {"input": 3, "output": 15, "cache_read": 0.3}},
            "free/small:free": {"cost": {"input": 0, "output": 0}},
            "odd": {"cost": {"input": "x", "output": 1}},
            "bad id": {"cost": {"input": 1, "output": 1}},
        }
    },
    "junk": "not an object",
}


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> float:
        return self.now


def mt(core: Core, action: str, actor: str = "t", **args: Any) -> Any:
    return core.run("module", "action", {"id": "meter", "action": action, "args": args}, actor=actor)


def response(core: Core, model: str, usage: Any = None, provider: str = OR, **extra: Any) -> None:
    """Replays Hermes v0.23.2's post_api_request keyword arguments (agent/turn_response_intake.py)."""
    kw = {
        "task_id": "task",
        "turn_id": "turn",
        "api_request_id": "req",
        "session_id": "s",
        "platform": "cli",
        "model": "configured/default",
        "provider": provider,
        "base_url": "https://openrouter.ai/api/v1",
        "api_mode": "chat_completions",
        "api_call_count": 1,
        "api_duration": 1.2,
        "finish_reason": "stop",
        "message_count": 3,
        "response_model": model,
        "response": {"model": model, "assistant_message": {"content": "THE ANSWER TEXT"}},
        "usage": usage,
        "assistant_message": object(),
        "assistant_content_chars": 15,
        "user_message": "THE PROMPT TEXT",
        **extra,
    }
    core.bridge.dispatch_hook("post_api_request", kw)


def usage(inp: int = 1000, out: int = 500, cache_read: int = 0) -> dict[str, int]:
    return {
        "input_tokens": inp,
        "output_tokens": out,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": 0,
        "reasoning_tokens": 0,
        "request_count": 1,
        "prompt_tokens": inp + cache_read,
        "total_tokens": inp + cache_read + out,
    }


@pytest.fixture(autouse=True)
def _no_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SIGNALBOX_DATA_DIR", raising=False)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def core(tmp_path: Path, clock: Clock) -> Iterator[Core]:
    cache = tmp_path / "models_dev_cache.json"
    cache.write_text(json.dumps(PRICES), encoding="utf-8")
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.toml").write_text(
        f"[modules.meter]\nmodels_dev_cache = {json.dumps(str(cache))}\n", encoding="utf-8"
    )
    c = Core(data_dir=data, hosting=True)
    for cap in ("hermes.hooks", "ui.panel", "fs.read"):
        c.run("module", "grant", {"id": "meter", "capability": cap}, actor="t")
    c.run("module", "activate", {"id": "meter"}, actor="t")
    c.manager._entry("meter").instance.clock = clock
    yield c
    c.close()


def test_contract_suite() -> None:
    report = run_contract(MODULE_DIR)
    assert report.ok, report.summary()


def test_totals_equal_reported_usage_and_cost_estimate(core: Core) -> None:
    reported = [usage(1000, 500), usage(2000, 100, cache_read=4000), usage(7, 3)]
    for u in reported:
        response(core, "paid/big", u)
    response(core, "free/small:free", usage(50, 50))
    response(core, "unknown/model", usage(10, 10))
    response(core, "paid/big", None)  # no usage reported
    s = mt(core, "summary", days=1)
    big = next(m for m in s["models"] if m["model"] == "paid/big")
    assert big["requests"] == 4 and big["usage_missing"] == 1
    assert big["input_tokens"] == sum(u["input_tokens"] for u in reported)  # tolerance 0
    assert big["output_tokens"] == sum(u["output_tokens"] for u in reported)
    assert big["cache_read_tokens"] == 4000
    assert big["tokens"] == sum(u["total_tokens"] for u in reported)
    expected_usd = (3007 * 3 + 603 * 15 + 4000 * 0.3) / 1_000_000
    assert big["cost_usd"] == pytest.approx(expected_usd, abs=1e-6)
    unknown = next(m for m in s["models"] if m["model"] == "unknown/model")
    assert unknown["unpriced"] == 1 and unknown["cost_usd"] == 0
    assert s["totals"]["requests"] == 6
    assert mt(core, "prices_reload")["prices"] == 2  # odd/bad entries skipped


def test_meter_stores_no_text(core: Core, tmp_path: Path) -> None:
    response(core, "paid/big", usage())
    core.bridge.dispatch_hook(
        "subagent_stop",
        {
            "child_role": "leaf",
            "child_status": "completed",
            "duration_ms": 900,
            "child_summary": "THE CHILD SUMMARY",
            "tool_call_history": ["x"],
        },
    )
    core.close()
    blob = b"".join(
        p.read_bytes() for p in (tmp_path / "data").rglob("*") if p.is_file() and p.name != "host.lock"
    )
    for text in (b"THE PROMPT TEXT", b"THE ANSWER TEXT", b"THE CHILD SUMMARY"):
        assert text not in blob


def test_hostile_usage_values(core: Core) -> None:
    response(
        core,
        "paid/big",
        {
            "input_tokens": -5,
            "output_tokens": True,
            "cache_read_tokens": 10**12,
            "cache_write_tokens": 1.5,
            "reasoning_tokens": "9",
        },
    )
    response(core, "x" * 500, usage())  # truncated but still a valid key
    response(core, "bad model id", usage())  # ignored
    response(core, "paid/big", usage(), provider=None)  # ignored
    big = next(m for m in mt(core, "summary")["models"] if m["model"] == "paid/big")
    # 1.5 cache-write tokens round to 2 (H1 C-10); every other hostile value counts 0 and flags the row
    assert big["tokens"] == 2 and big["usage_missing"] == 1 and big["requests"] == 1


def test_threshold_fires_once_per_period(core: Core, clock: Clock) -> None:
    events: list[Any] = []
    core.bus.subscribe("test", "meter.*", events.append)
    mt(
        core,
        "quota_add",
        name="or-day",
        scope=f"provider:{OR}",
        metric="requests",
        period="day",
        limit="4",
        thresholds="50,100",
    )
    for _ in range(6):
        response(core, "paid/big", usage())
    kinds = [(e.type, e.data["percent"]) for e in events]
    assert kinds == [("meter.threshold", 50), ("meter.threshold", 100), ("meter.exhausted", 100)]
    assert events[-1].data["period_end"] == "2026-11-21T00:00:00Z"
    clock.now += 86_400  # next day: fires again, once
    for _ in range(3):
        response(core, "paid/big", usage())
    assert [e.data["percent"] for e in events[3:]] == [50]
    audited = [
        r for r in core.run("audit", "tail", {"n": 200}, actor="t") if r["action"] == "module.meter.threshold"
    ]
    assert len(audited) == 3
    q = mt(core, "quotas")["quotas"][0]
    assert q["used"] == 3 and q["percent"] == 75.0


def test_forecast_and_scopes(core: Core, clock: Clock) -> None:
    mt(
        core,
        "quota_add",
        name="big-cost",
        scope=f"{OR}/paid/big",
        metric="cost_usd",
        period="month",
        limit="1",
    )
    mt(core, "quota_add", name="all-tokens", scope="all", metric="tokens", period="day", limit="100000")
    for _ in range(5):
        response(core, "paid/big", usage(10_000, 1_000))  # $0.045 each
        clock.now += 3600
    fc = mt(core, "forecast", name="big-cost")
    assert fc["used"] == pytest.approx(0.225) and fc["rate_per_hour"] == pytest.approx(
        0.225 / 24
    )  # 24 h window
    assert fc["exhausted_at"] is not None and fc["period_end"] == "2026-12-01T00:00:00Z"
    tokens = mt(core, "forecast", name="all-tokens")
    assert tokens["used"] == 55_000
    with pytest.raises(SignalboxError, match="no quota"):
        mt(core, "forecast", name="nope")
    mt(core, "quota_remove", name="big-cost")
    assert [q["name"] for q in mt(core, "quotas")["quotas"]] == ["all-tokens"]
    day = mt(core, "usage", day="2026-11-20", provider=OR)
    assert day["models"][0]["requests"] == 5


def test_errors_subagents_and_retention(core: Core, clock: Clock) -> None:
    core.bridge.dispatch_hook(
        "api_request_error",
        {
            "provider": OR,
            "model": "configured/default",
            "status_code": 429,
            "request": {"method": "POST", "body": {"model": "paid/big"}},
            "error": {"type": "RateLimit", "message": "m"},
        },
    )
    core.bridge.dispatch_hook(
        "subagent_stop", {"child_role": "leaf", "child_status": "completed", "duration_ms": 900}
    )
    core.bridge.dispatch_hook(
        "subagent_stop", {"child_role": "leaf", "child_status": "completed", "duration_ms": 100}
    )
    today = mt(core, "usage")
    assert today["models"][0]["errors"] == 1 and today["models"][0]["model"] == "paid/big"
    assert today["subagents"] == [{"role": "leaf", "status": "completed", "runs": 2, "duration_ms": 1000}]
    clock.now += 100 * 86_400
    response(core, "paid/big", usage())  # new hour: prunes rows older than retention
    assert mt(core, "usage", day="2026-11-20")["models"] == []


def test_model_cannot_change_quotas_and_bad_inputs(core: Core) -> None:
    with pytest.raises(SignalboxError, match="read-only"):
        mt(
            core,
            "quota_add",
            actor="hermes",
            name="q",
            scope="all",
            metric="requests",
            period="day",
            limit="1",
        )
    with pytest.raises(SignalboxError, match="read-only"):
        mt(core, "quota_remove", actor="hermes", name="q")
    assert mt(core, "summary", actor="hermes")["totals"]["requests"] == 0
    bad = [
        {"name": "Bad Name"},
        {"scope": "bad scope!"},
        {"metric": "joules"},
        {"period": "week"},
        {"limit": "0"},
        {"limit": "nan"},
        {"limit": "abc"},
        {"thresholds": "a,b"},
        {"thresholds": "0,150"},
    ]
    base = {"name": "q", "scope": "all", "metric": "requests", "period": "day", "limit": "1"}
    for override in bad:
        with pytest.raises(SignalboxError):
            mt(core, "quota_add", **{**base, **override})
    for action, args in [
        ("summary", {"days": 0}),
        ("usage", {"day": "today"}),
        ("quota_remove", {"name": "X Y"}),
    ]:
        with pytest.raises(SignalboxError):
            mt(core, action, **args)
    assert core.run("module", "panel", {"id": "meter", "panel": "meter.status"}, actor="t")["prices"] == 2


def test_settings_and_optional_fs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "no-hermes"))
    data = tmp_path / "data"
    data.mkdir()
    for bad in ("retention_days = 1", "nonsense = 1", 'models_dev_cache = "relative.json"'):
        (data / "config.toml").write_text(f"[modules.meter]\n{bad}\n", encoding="utf-8")
        c = Core(data_dir=data, hosting=True)
        try:
            for cap in ("hermes.hooks", "ui.panel"):  # every required grant: the bad setting is what fails
                c.run("module", "grant", {"id": "meter", "capability": cap}, actor="t")
            c.run("module", "activate", {"id": "meter"}, actor="t")
            assert c.run("module", "show", {"id": "meter"}, actor="t")["status"] == "failed", bad
        finally:
            c.close()
    (data / "config.toml").write_text("", encoding="utf-8")
    c = Core(data_dir=data, hosting=True)
    try:
        for cap in ("hermes.hooks", "ui.panel"):  # fs.read is optional: auto-start does not wait for it
            c.run("module", "grant", {"id": "meter", "capability": cap}, actor="t")
        c.manager.start_auto(actor="t")
        assert c.run("module", "show", {"id": "meter"}, actor="t")["status"] == "active"
        assert c.run("module", "panel", {"id": "meter", "panel": "meter.status"}, actor="t")["prices"] == 0
        c.run("module", "grant", {"id": "meter", "capability": "fs.read"}, actor="t")
        assert (
            c.run("module", "action", {"id": "meter", "action": "prices_reload", "args": {}}, actor="t")[
                "prices"
            ]
            == 0
        )
    finally:
        c.close()


def test_router_cools_down_an_exhausted_quota_scope(core: Core, tmp_path: Path, clock: Clock) -> None:
    catalog = tmp_path / "catalog.json"
    catalog.write_text(
        json.dumps(
            {
                "resources": [
                    {"id": f"{OR}/free/a:free", "provider": OR, "cost_class": "free"},
                    {"id": f"{OR}/free/b:free", "provider": OR, "cost_class": "free"},
                ]
            }
        ),
        encoding="utf-8",
    )
    for cap in ("fs.read", "ui.panel"):
        core.run("module", "grant", {"id": "resources", "capability": cap}, actor="t")
    core.run("module", "activate", {"id": "resources"}, actor="t")

    def res(action: str, **args: Any) -> Any:
        return core.run("module", "action", {"id": "resources", "action": action, "args": args}, actor="t")

    res("import_apply", import_id=res("import_file", path=str(catalog))["import_id"])
    res("pool_create", name="main", description="")
    for i, rid in enumerate((f"{OR}/free/a:free", f"{OR}/free/b:free")):
        res("set_state", id=rid, state="auto")
        res("pool_add", pool="main", id=rid, priority=i)
    res("bind", consumer="main", pool="main")
    for cap in ("hermes.hooks", "ui.panel", "llm.free"):
        core.run("module", "grant", {"id": "router", "capability": cap}, actor="t")
    core.run("module", "activate", {"id": "router"}, actor="t")
    core.manager._entry("router").instance.clock = clock

    def route() -> str:
        req = {"model": "x/default", "messages": [{"role": "user", "content": "hi"}]}
        out = core.bridge.dispatch_llm_request(req, {"provider": OR, "turn_id": "t", "api_request_id": "r"})
        return str((out or req)["model"])

    assert route() == "free/a:free"
    mt(
        core,
        "quota_add",
        name="a-day",
        scope=f"{OR}/free/a:free",
        metric="requests",
        period="day",
        limit="1",
        thresholds="100",
    )
    response(core, "free/a:free", usage())
    assert route() == "free/b:free"
    mt(
        core,
        "quota_add",
        name="or-day",
        scope=f"provider:{OR}",
        metric="requests",
        period="day",
        limit="1",
        thresholds="100",
    )
    response(core, "free/b:free", usage())
    assert route() == "x/default"  # whole provider exhausted: pass through, audited once
    assert route() == "x/default"
    passthrough = [r for r in core.run("audit", "tail", {"n": 200}, actor="t")
                   if r["action"] == "module.router.quota_passthrough"]  # fmt: skip
    assert len(passthrough) == 1
    configured_free = {"model": "free/a:free", "messages": [{"role": "user", "content": "hi"}]}
    out = core.bridge.dispatch_llm_request(
        configured_free, {"provider": OR, "turn_id": "t", "api_request_id": "r2"}
    )
    assert out is None  # configured model also inside the exhausted scope: nothing else to send, audited
    clock.now += 86_400
    assert route() == "free/a:free"  # cool-downs end with the quota period


def test_summary_totals_cover_every_row(core: Core) -> None:
    for i in range(205):
        response(core, f"m/{i}", usage(1, 1))
    s = mt(core, "summary", days=1)
    assert s["truncated"] is True and len(s["models"]) == 200
    assert s["totals"]["requests"] == 205 and s["totals"]["tokens"] == 410


def test_r1_quota_always_exhausts_and_cost_needs_prices(core: Core, tmp_path: Path) -> None:
    mt(
        core,
        "quota_add",
        name="warn",
        scope="all",
        metric="requests",
        period="day",
        limit="10",
        thresholds="80",
    )
    (q,) = [q for q in mt(core, "quotas")["quotas"] if q["name"] == "warn"]
    assert q["thresholds"] == [80, 100]  # 100 always fires meter.exhausted
    (tmp_path / "models_dev_cache.json").write_text("{}", encoding="utf-8")
    mt(core, "prices_reload")
    with pytest.raises(SignalboxError, match="no model prices"):
        mt(core, "quota_add", name="usd", scope="all", metric="cost_usd", period="day", limit="1")


# H1 WP8 -----------------------------------------------------------------------------------------------


def test_h1_c5_routed_model_is_charged_not_the_served_alias(core: Core) -> None:
    for rid in ("req", "r2"):  # the request goes out with paid/big (the bridge remembers it per request id)
        core.bridge.dispatch_llm_request({"model": "paid/big"}, {"provider": OR, "api_request_id": rid})
    response(core, "paid/big-2024-08-06", usage(1000, 0), sent_model="spoofed/by-hermes-kwargs")
    response(core, "", usage(1000, 0), api_request_id="r2")  # no served model
    rows = {m["model"]: m for m in mt(core, "summary", days=1)["models"]}
    assert rows["paid/big"]["requests"] == 2 and rows["paid/big"]["unpriced"] == 0
    assert "configured/default" not in rows and "paid/big-2024-08-06" not in rows


def test_h1_c10_integral_float_counts_are_kept() -> None:
    from hermes_signalbox.modules.meter.meter_module import _count

    assert _count(12.0) == (12, False)
    assert _count(12.4) == (12, False)
    assert _count(float("nan")) == (0, True)
    assert _count(-1.0) == (0, True)


def test_h1_c14_no_quota_queries_per_response_without_quotas(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    inst = core.manager._entry("meter").instance
    response(core, "paid/big", usage())  # warm up (first call may read the quota list)
    statements: list[str] = []
    real = inst._q

    def counting(sql: str, params: tuple[Any, ...] = ()) -> Any:
        statements.append(sql)
        return real(sql, params)

    monkeypatch.setattr(inst, "_q", counting)
    for _ in range(5):
        response(core, "paid/big", usage())
    assert not [s for s in statements if "quotas" in s or "sum(" in s.lower()]  # no quota work at all
    assert len(statements) == 10  # the two upserts per response, nothing else


def test_h1_c14_a_quota_added_in_another_process_is_seen_within_the_ttl(core: Core, clock: Clock) -> None:
    inst = core.manager._entry("meter").instance
    events: list[Any] = []
    core.bus.subscribe("test", "meter.*", events.append)
    response(core, "paid/big", usage())  # caches "no quotas"
    t = inst._t("quotas")
    inst._q(  # what quota_add in another process leaves behind: a row this process has not cached
        f"INSERT INTO {t} (name, scope, metric, period, limit_value, thresholds) VALUES (?, ?, ?, ?, ?, ?)",  # noqa: S608
        ("x", "all", "requests", "day", 1, "100"),
    )
    response(core, "paid/big", usage())
    assert events == []  # still cached
    clock.now += inst.QUOTA_CACHE_SECONDS + 1
    response(core, "paid/big", usage())
    assert [e.type for e in events] == ["meter.threshold", "meter.exhausted"]


def test_h6_wp4b_thresholds_and_api_errors_are_logged(core: Core) -> None:
    from sy_testing import log_events

    mt(core, "quota_add", name="or-day", scope=f"provider:{OR}", metric="requests", period="day", limit="2",
       thresholds="50,100")  # fmt: skip
    for _ in range(2):
        response(core, "paid/big", usage())
    error = {"type": "RateLimit", "message": "m"}
    core.bridge.dispatch_hook(
        "api_request_error",
        {"provider": OR, "model": "configured/default", "status_code": 429,
         "request": {"method": "POST", "body": {"model": "paid/big"}}, "error": error},
    )  # fmt: skip
    events = log_events(core, "meter")
    thresholds = [f for e, f in events if e == "threshold"]
    assert [(f["quota"], f["percent"], f["exhausted"]) for f in thresholds] == [
        ("or-day", 50, False),
        ("or-day", 100, True),
    ]
    assert ("api_error", {"provider": OR, "model": "paid/big", "status": 429}) in events


# --- H6 WP5 (V-9; #223 idea 1a): results against the stated standard, cache use per model and day ----------


def _cached(inp: int, out: int, read: int, write: int) -> dict[str, int]:
    return {
        **usage(inp, out, cache_read=read),
        "cache_write_tokens": write,
        "prompt_tokens": inp + read + write,
    }


def test_h6_wp5_results_count_responses_cost_and_cache_use_per_model_and_day(
    core: Core, clock: Clock
) -> None:
    response(core, "paid/big", _cached(1000, 100, 3000, 1000))
    response(core, "free/small:free", usage(100, 10))
    clock.now += 86400
    response(core, "paid/big", _cached(1000, 100, 1000, 0))
    out = mt(core, "results", since=int(T0 - 3600), until=int(clock.now + 3600))
    assert out["summary"] == (
        "Counted 3 responses: 7,310 tokens, about $0.0132. 56 % of prompt tokens were read from the cache."
    )
    assert out["met"] is True
    assert out["measures"] == [
        {"label": "Responses", "value": 3},
        {"label": "Tokens", "value": 7310},
        {"label": "Estimated cost", "value": 0.0132, "unit": "USD"},
        {"label": "Prompt tokens read from the cache", "value": 56, "unit": "%"},
        {"label": "Without a known price", "value": 0},
        {"label": "Without usage numbers", "value": 0},
        {"label": "API errors", "value": 0},
    ]
    [cache] = out["tables"]
    assert cache["title"] == "Cache use by model and day"
    assert cache["columns"] == ["Day", "Provider", "Model", "Responses", "From cache", "Cache read",
                                "Cache written", "Cache-write cost (USD)"]  # fmt: skip
    assert cache["rows"] == [
        ["2026-11-20", OR, "free/small:free", 1, "0 %", 0, 0, 0.0],
        ["2026-11-20", OR, "paid/big", 1, "60 %", 3000, 1000, 0.003],
        ["2026-11-21", OR, "paid/big", 1, "50 %", 1000, 0, 0.0],
    ]
    assert out["note"] == (
        "Counted by whole days in UTC. Cache writes are priced at the model's listed cache-write rate, "
        "or its input rate when none is listed; a one-hour cache write can cost more."
    )


def test_h6_wp5_results_fall_short_when_a_response_has_no_price_or_no_usage(core: Core, clock: Clock) -> None:
    out = mt(core, "results", since=int(T0 - 3600), until=int(T0 + 3600))
    assert out["summary"] == "No responses were counted in this period." and out["met"] is None
    response(core, "paid/big", usage())
    response(core, "unknown/model", usage(10, 10))
    out = mt(core, "results", since=int(T0 - 3600), until=int(T0 + 3600))
    assert out["met"] is False
    assert out["summary"].endswith("1 response had no known price, so the cost is incomplete.")
    with pytest.raises(SignalboxError, match="until"):
        mt(core, "results", since=int(T0), until=int(T0 - 1))


# W-22 (Models area VM walkthrough 2026-12-21): a quota set from the Models area never reached History, and
# could not be undone: the meter had no check, so its change records read "meter: quota_add." with no undo.


def _check(core: Core, action: str, args: dict[str, Any]) -> Any:
    payload = {"id": "meter", "action": "check", "args": {"action": action, "args": json.dumps(args)}}
    return core.run("module", "action", payload, actor="t")


def test_w22_check_names_the_quota_and_undoes_a_new_one(core: Core) -> None:
    scope = "openrouter/z-ai/glm-5.3:free"
    args = {"name": "q1", "scope": scope, "metric": "requests", "period": "day", "limit": "1"}
    out = _check(core, "quota_add", args)
    assert out["summary"] == "Limit openrouter/z-ai/glm-5.3:free to 1 request a day."
    assert out["undo"] == [{"action": "quota_remove", "args": {"name": "q1"}}]
    assert out["findings"] == []
    assert mt(core, "quotas")["quotas"] == []  # a check changes nothing


def test_w22_check_puts_a_replaced_or_removed_quota_back(core: Core) -> None:
    mt(
        core,
        "quota_add",
        name="q1",
        scope="all",
        metric="tokens",
        period="month",
        limit="5000",
        thresholds="50",
    )
    old = {"name": "q1", "scope": "all", "metric": "tokens", "period": "month", "limit": "5000.0",
           "thresholds": "50,100"}  # fmt: skip
    out = _check(core, "quota_add", {"name": "q1", "scope": "all", "metric": "tokens", "period": "month",
                                     "limit": "20"})  # fmt: skip
    assert out["summary"] == "Limit all models to 20 tokens a month."
    assert out["undo"] == [{"action": "quota_add", "args": old}]
    gone = _check(core, "quota_remove", {"name": "q1"})
    assert gone["summary"] == "Remove the quota q1 (all models, 5000 tokens a month)."
    assert gone["undo"] == [{"action": "quota_add", "args": old}]
    assert _check(core, "quota_remove", {"name": "nope"})["undo"] == []


def test_w22_a_quota_change_through_the_core_is_recorded_with_an_undo(core: Core) -> None:
    args = {
        "name": "q2",
        "scope": "provider:openrouter",
        "metric": "cost_usd",
        "period": "day",
        "limit": "2.5",
    }
    rec = mt(core, "quota_add", **args)["change"]
    assert rec["summary"] == "Limit provider openrouter to $2.50 a day." and rec["can_undo"] is True
