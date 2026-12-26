"""The Models area's view-model: sentences, lights, rules and history, with no command text."""

import json
import re
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from hermes_signalbox.errors import SignalboxError
from hermes_signalbox.hermes.models_view import T, models_area, models_history, period_start

NOW = datetime(2026, 12, 7, 11, 30, tzinfo=UTC)
TZ = timezone(timedelta(hours=5))  # 12:00 UTC reads as 17:00 here
API_OFF = "Signalbox API is off: set [api] enabled = true"

FLASH = "google/gemini-2.5-flash"
DEEPSEEK = "openrouter/deepseek/deepseek-chat-v3:free"
SONNET = "anthropic/claude-sonnet-4-5"
OLD = "openrouter/old/model:free"
OFF = "openrouter/qwen/qwen3-coder:free"
LITE = "google/gemini-2.0-flash-lite"


def _model(rid: str, name: str, provider: str, kind: str, **more: Any) -> dict[str, Any]:
    row = {"id": rid, "provider": provider, "name": name, "good_at": "reasoning", "cost_kind": kind,
           "state": "auto", "stale": False, "price": None, "limits": {}}  # fmt: skip
    return {**row, **more}


def _listed() -> dict[str, Any]:
    models = [
        _model(FLASH, "Gemini 2.5 Flash", "google", "free"),
        _model(DEEPSEEK, "DeepSeek V3 (free)", "openrouter", "free"),
        _model(SONNET, "Claude Sonnet 4.5", "anthropic", "subscribed", good_at="research"),
        _model(LITE, "Gemini Flash Lite", "google", "free"),
        _model(OLD, "Old Model", "openrouter", "free", stale=True),
        _model(OFF, "", "openrouter", "free", state="disabled"),
    ]
    return {"models": models, "count": len(models), "max": 20}


def _strip(
    code: str = "in_use", current: str = FLASH, until: str = "", since: str = "", primary: str = FLASH
) -> dict[str, Any]:
    return {"consumer": "main", "primary": primary, "current": current, "code": code, "since": since,
            "until": until}  # fmt: skip


def _spend(**more: Any) -> dict[str, Any]:
    return {"cents_today": 120, "cents_per_day": 500, "after": "free", "reached": False, "unpriced": 0} | more


def _quotas(*rows: dict[str, Any]) -> dict[str, Any]:
    return {"quotas": list(rows)}


def _quota(scope: str, percent: float) -> dict[str, Any]:
    return {"name": "q", "scope": scope, "metric": "requests", "period": "day", "limit": 100,
            "thresholds": [80], "used": percent, "percent": percent}  # fmt: skip


def _roles() -> dict[str, Any]:
    role = {"description": "Looks things up", "profile": None, "tier": "T5", "max_minutes": 60, "paid": False}
    return {"roles": [{"name": "research", **role}, {"name": "graphics", **role, "profile": "art"}]}


def _pools() -> dict[str, Any]:
    return {"pools": [{"name": "role-research", "description": "", "members": 1,
                       "consumers": ["subagent:research"],
                       "models": [{"id": SONNET, "priority": 0}]}]}  # fmt: skip


def _running(*runs: dict[str, Any]) -> dict[str, Any]:
    return {"runs": list(runs)}


def _router(**more: Any) -> dict[str, Any]:
    base = {"rules": {"main": "T3"}, "paid_requests_per_day": 100, "cooldown_seconds": 60,
            "subscription_wait_seconds": 3600, "switches": {"quota": True, "failure": True},
            "spend_limit": {"cents_per_day": 500, "after": "free"}}  # fmt: skip
    return base | more


def _area(**over: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "listed": _listed(), "strip": _strip(), "spend": _spend(), "quotas": _quotas(),
        "roles": _roles(), "running": _running(), "pools": _pools(), "now": NOW, "tz": TZ,
        "router": _router(), "paid_granted": True,
    }  # fmt: skip
    return models_area(**(args | over))


def _errors() -> dict[str, Any]:
    err = SignalboxError(API_OFF)
    return dict.fromkeys(("listed", "strip", "spend", "quotas", "roles", "running", "pools"), err)


def _row(area: dict[str, Any], rid: str) -> dict[str, Any]:
    return next(m for m in area["models"] if m["id"] == rid)


def test_strip_sentences() -> None:
    assert _area()["strip"]["sentence"] == "your primary · in use"
    quota = _area(strip=_strip("quota", DEEPSEEK, "2026-12-07T12:00:00Z"))["strip"]
    assert quota["sentence"] == "Gemini 2.5 Flash quota used up, on DeepSeek V3 (free) until 17:00"
    assert [a["id"] for a in quota["actions"]] == ["back_now", "keep"]
    failing = _area(strip=_strip("failing", DEEPSEEK, "2026-12-07T11:31:00Z"))["strip"]
    assert failing["sentence"] == "Gemini 2.5 Flash failing, on DeepSeek V3 (free) for 1 min"
    limit = _area(strip=_strip("limit_reached", DEEPSEEK, "2026-12-07T12:30:00Z", primary=SONNET))["strip"]
    assert limit["sentence"] == "Claude subscription limit reached, on DeepSeek V3 (free) for now"
    kept = _area(strip=_strip("kept", DEEPSEEK))["strip"]
    assert kept["sentence"] == "kept by you"
    assert [a["id"] for a in kept["actions"]] == ["back_now"]
    assert _area()["strip"]["actions"] == []


def test_strip_subagent_line_has_no_actions() -> None:
    started = (NOW - timedelta(minutes=4)).timestamp()
    run = {"child": "c1", "role": "research", "target": SONNET, "started_at": started,
           "ended_at": None, "status": "running", "duration_ms": None}  # fmt: skip
    strip = _area(running=_running(run))["strip"]
    assert strip["second_lines"] == [
        {"text": "Research subagent working on Claude Sonnet 4.5 · 4 min", "actions": []}
    ]
    assert _area()["strip"]["second_lines"] == []


def test_lights() -> None:
    area = _area(quotas=_quotas(_quota(DEEPSEEK, 85)))
    assert (_row(area, FLASH)["light"], _row(area, FLASH)["light_word"]) == ("green", "working")
    assert (_row(area, DEEPSEEK)["light"], _row(area, DEEPSEEK)["light_word"]) == (
        "amber",
        "85% of quota used",
    )
    assert _row(area, DEEPSEEK)["today"] == "85% of quota"
    assert (_row(area, OLD)["light"], _row(area, OLD)["light_word"]) == (
        "amber", "no longer offered by openrouter")  # fmt: skip
    assert _row(area, OFF)["light"] == "grey"
    assert _row(area, OFF)["name"] == OFF  # no name: the id stands in
    cooling = _area(strip=_strip("quota", DEEPSEEK, "2026-12-07T11:34:00Z"))
    assert (_row(cooling, FLASH)["light"], _row(cooling, FLASH)["light_word"]) == ("red", "retry in 4 min")
    assert _row(cooling, FLASH)["today"] == "retry in 4 min"


def test_model_rows() -> None:
    area = _area()
    flash, sonnet = _row(area, FLASH), _row(area, SONNET)
    assert flash["primary"] is True and sonnet["primary"] is False
    assert flash["provider"] == "Google" and _row(area, DEEPSEEK)["provider"] == "OpenRouter"
    assert sonnet["provider"] == "Claude" and sonnet["cost"] == "subscription"
    assert flash["uses"] == ["primary"]
    assert sonnet["uses"] == ["subagent:research"]
    assert sonnet["uses_text"] == ["the Research subagent"]
    assert flash["good_at"] == "reasoning"


def test_subagents_section() -> None:
    subs = {s["name"]: s for s in _area()["subagents"]}
    assert subs["research"]["model"] == "Claude Sonnet 4.5" and subs["research"]["cost"] == "subscription"
    assert subs["research"]["label"] == "Research"
    assert subs["graphics"]["model"] == "uses the profile art"


def test_the_area_lists_the_pools_that_exist() -> None:
    # Add a subagent needs every pool by name, also one that is empty or bound to nothing
    pools = {"pools": [*_pools()["pools"], {"name": "role-spare", "description": "", "members": 0,
                                            "consumers": [], "models": []}]}  # fmt: skip
    assert _area(pools=pools)["pool_names"] == ["role-research", "role-spare"]
    failed = _area(pools=SignalboxError("x"))
    assert failed["pool_names"] is None and T["note_pools"] in failed["notes"]


def test_rules_blocked_by_in_words() -> None:
    rules = _area()["rules"]
    assert list(rules) == ["quota", "deep_work", "failure", "spending"]
    assert rules["quota"]["blocked_by"] == "Your primary has no quota set, so this rule can't act."
    ok = _area(quotas=_quotas(_quota(FLASH, 10)))["rules"]["quota"]
    assert ok["blocked_by"] == "" and ok["on"] is True
    assert ok["parts"]["fallback"] == "Gemini Flash Lite"
    no_lite = {"models": [m for m in _listed()["models"] if m["id"] != LITE]}
    nowhere = _area(quotas=_quotas(_quota(FLASH, 10)), listed=no_lite)["rules"]["quota"]
    assert nowhere["blocked_by"] == (
        "No free model from the same provider is on your list, so this rule has nowhere to go."
    )
    stopped = SignalboxError(API_OFF)
    assert _area(spend=stopped)["rules"]["spending"]["blocked_by"] == (
        "The meter is stopped, so today's spend is unknown."
    )
    assert _area()["rules"]["spending"]["blocked_by"] == ""
    assert _area()["rules"]["failure"]["parts"] == {"cooldown": "1 minute"}
    assert _area()["rules"]["deep_work"]["parts"]["subagent"] == "Research subagent"
    assert _area()["rules"]["deep_work"]["parts"]["model"] == "Claude Sonnet 4.5"
    assert "Hermes decides when to hand research off" in " ".join(_area()["rules"]["deep_work"]["help"])


def test_rules_last_acted_and_switches() -> None:
    switches = {"switches": [{"at": "2026-12-07T10:00:00Z", "consumer": "main", "from": FLASH, "to": DEEPSEEK,
                              "code": "quota"}], "from": ""}  # fmt: skip
    rules = _area(history=switches)["rules"]
    assert rules["quota"]["last_acted"] == "15:00"
    assert rules["failure"]["last_acted"] == ""
    off = _area(router=_router(switches={"quota": False, "failure": True}))["rules"]
    assert off["quota"]["on"] is False and off["failure"]["on"] is True


def test_spending_rule_starts_from_what_is_in_effect() -> None:
    none = {"cents_per_day": 0, "after": "free"}
    base = _spend(cents_per_day=0, reached=False)
    for router, granted in (
        (_router(spend_limit=none), False),  # no grant
        (_router(spend_limit=none, rules={}), True),  # no rule
        (_router(spend_limit=none, paid_requests_per_day=0), True),  # a request budget of 0
    ):
        rule = _area(spend=base, router=router, paid_granted=granted)["rules"]["spending"]
        assert rule["on"] is False and rule["parts"]["amount"] == "$0"
    rule = _area(spend=base, router=_router(spend_limit=none), paid_granted=True)["rules"]["spending"]
    assert rule["on"] is True and rule["parts"]["amount"] == ""
    assert rule["blocked_by"] == (
        "Paid models are allowed, but no daily limit is set yet. Enter a daily amount to apply this rule."
    )
    both = _area()["rules"]["spending"]
    assert both["on"] is True and both["parts"]["amount"] == "$5" and both["parts"]["today"] == "$1.20"
    assert "A limit on paid requests set earlier also still applies." in both["help"]
    fresh = _area(router=_router(paid_requests_per_day=0))["rules"]["spending"]
    assert "A limit on paid requests set earlier also still applies." not in fresh["help"]
    ask = _area(spend=_spend(after="ask"))["rules"]["spending"]
    assert ask["parts"]["after"] == "stop and ask me"


def test_rules_carry_the_stored_values_the_page_edits() -> None:
    # Task 7: the page's editors and change sets need the values as stored, beside the words it shows
    area = _area()
    spending = area["rules"]["spending"]
    assert (spending["cents_per_day"], spending["after_key"], spending["paid_granted"]) == (500, "free", True)
    assert area["rules"]["failure"]["seconds"] == 60
    assert "wait_seconds" not in area["rules"]["quota"]  # only a subscribed primary waits
    sub = _area(strip=_strip(primary=SONNET, current=SONNET), router=_router(subscription_wait_seconds=7200))
    quota = sub["rules"]["quota"]
    assert quota["wait_seconds"] == 7200 and quota["parts"]["wait"] == "2 hours"
    assert _area(paid_granted=None)["rules"]["spending"]["paid_granted"] is None
    ask = _area(spend=_spend(after="ask"))["rules"]["spending"]
    assert ask["after_key"] == "ask"
    assert area["rules"]["deep_work"]["help"] == [
        "Hermes decides when to hand research off; Signalbox will decide from a later release."
    ]


def test_api_off_shows_words() -> None:
    area = models_area(**_errors(), now=NOW, tz=TZ)
    assert area["notes"] == ["Signalbox isn't reachable right now, so this page can't show your models."]
    assert area["models"] == [] and area["subagents"] == []
    assert API_OFF not in json.dumps(area)


def test_one_failed_read_gets_its_own_sentence() -> None:
    area = _area(listed=SignalboxError("secret detail"), pools=SignalboxError("x"))
    assert area["models"] == []
    assert "secret detail" not in json.dumps(area)
    assert area["notes"]
    assert all(n.endswith(".") for n in area["notes"])


def test_history_rows() -> None:
    switches = {"switches": [
        {"at": "2026-12-07T11:00:00Z", "consumer": "main", "from": DEEPSEEK, "to": FLASH, "code": "in_use"},
        {"at": "2026-12-07T10:00:00Z", "consumer": "main", "from": FLASH, "to": DEEPSEEK, "code": "quota"},
    ], "from": ""}  # fmt: skip
    changes = {"changes": [
        {"id": "c2", "at": datetime(2026, 12, 7, 10, 30, tzinfo=UTC).timestamp(), "op": "module action",
         "module": "router", "summary": f"Make {FLASH} the primary model.", "can_undo": True,
         "undone": False},
        {"id": "c3", "at": datetime(2026, 12, 7, 10, 40, tzinfo=UTC).timestamp(), "op": "config set",
         "module": "meter", "summary": "Other area.", "can_undo": True, "undone": False},
        {"id": "c1", "at": datetime(2026, 12, 7, 9, 0, tzinfo=UTC).timestamp(), "op": "module action",
         "module": "resources", "summary": "resources: list_add.", "can_undo": False, "undone": False},
    ]}  # fmt: skip
    rows = models_history(history=switches, changes=changes, period="7d", now=NOW, tz=TZ, listed=_listed())[
        "rows"
    ]
    assert [r["kind"] for r in rows] == ["switch", "change", "switch", "change"]
    first, change, second, bare = rows
    assert first["what"] == "DeepSeek V3 (free) → Gemini 2.5 Flash"
    assert first["why"] == "back on your primary"
    assert first["lasted"] == "still in use"
    assert first["when"] == "16:00"
    assert second["what"] == "Gemini 2.5 Flash → DeepSeek V3 (free)"
    assert second["why"] == "Gemini 2.5 Flash quota used up"
    assert second["lasted"] == "1 h"
    assert change["what"] == "Made Gemini 2.5 Flash your primary model" and change["undo_id"] == "c2"
    assert bare["undo_id"] == "" and bare["what"] == "A change to your models."


def test_history_errors_and_periods() -> None:
    err = SignalboxError(API_OFF)
    rows = models_history(history=err, changes=err, period="24h", now=NOW, tz=TZ)
    assert rows["rows"] == [] and rows["notes"] == [
        "Signalbox isn't reachable right now, so this page can't show your models."
    ]
    start = period_start("24h", NOW, TZ)
    assert datetime.fromtimestamp(start, TZ) == NOW.astimezone(TZ) - timedelta(hours=24)
    assert period_start("7d", NOW, TZ) < period_start("24h", NOW, TZ) < NOW.timestamp()
    assert period_start("30d", NOW, TZ) < period_start("7d", NOW, TZ)
    with pytest.raises(ValueError, match=r"Choose 24 hours, 7 days or 30 days\."):
        period_start("today", NOW, TZ)
    with pytest.raises(ValueError, match=r"Choose 24 hours, 7 days or 30 days\."):
        period_start("year", NOW, TZ)


def _all_texts() -> list[str]:
    run = {"child": "c1", "role": "research", "target": SONNET, "started_at": NOW.timestamp() - 240,
           "ended_at": None, "status": "running", "duration_ms": None}  # fmt: skip
    rich = [
        _area(quotas=_quotas(_quota(FLASH, 90)), running=_running(run), history={"switches": [], "from": ""}),
        _area(strip=_strip("quota", DEEPSEEK, "2026-12-07T12:00:00Z")),
        _area(strip=_strip("failing", DEEPSEEK, "2026-12-07T11:31:00Z")),
        _area(strip=_strip("limit_reached", DEEPSEEK, "2026-12-07T12:30:00Z", primary=SONNET)),
        _area(strip=_strip("paid_not_allowed", DEEPSEEK)),
        _area(strip=_strip("not_suited", DEEPSEEK)),
        _area(strip=_strip("hermes_model", "")),
        _area(strip=_strip("no_primary", "")),
        _area(spend=SignalboxError(API_OFF), quotas=SignalboxError(API_OFF)),
        _area(spend=_spend(cents_per_day=0), router=_router(spend_limit={"cents_per_day": 0})),
        _area(spend=_spend(after="ask", reached=True, cents_today=700)),
        _area(spend=_spend(model_unpriced=True)),
        models_area(**_errors(), now=NOW, tz=TZ),
    ]  # fmt: skip
    change = {
        "id": "c1",
        "at": NOW.timestamp() - 60,
        "op": "module action",
        "module": "router",
        "summary": f"Make {FLASH} the primary model.",
        "can_undo": True,
        "undone": False,
    }
    codes = ("", "quota", "kept", "failing", "limit_reached", "paid_not_allowed", "in_use", "not_suited")
    sw = {"switches": [{"at": "2026-12-07T10:00:00Z", "consumer": c, "from": FLASH, "to": DEEPSEEK, "code": k}
                       for c in ("main", "subagent:research") for k in codes], "from": ""}  # fmt: skip
    err = SignalboxError(API_OFF)
    hist = [
        models_history(
            history=sw, changes={"changes": [change]}, period="30d", now=NOW, tz=TZ, listed=_listed()
        ),
        models_history(history=err, changes=err, period="24h", now=NOW, tz=TZ),
    ]
    return [json.dumps(x, ensure_ascii=False) for x in (*rich, *hist)]


def _assert_plain(text: str, data: tuple[str, ...] = ()) -> None:
    # Action names are checked as whole words (a plain substring "pin" would hit "spinning" or "spending");
    # everything else is a substring check. The substrings are case-sensitive, as written: the sentence
    # "Signalbox isn't reachable ..." is the required wording and starts with a capital. Names of models
    # are data and are shown as given, so any in ``data`` are taken out before the check.
    for name in data:
        text = text.replace(name, "")
    for word in ("pin", "budget", "rule_add"):
        assert not re.search(rf"{word}", text, re.IGNORECASE), word
    for part in ("hermes ", "signalbox ", "/signalbox", "--", "llm.paid", "llm.free", "[api]"):
        assert part not in text, part


def test_no_command_text_anywhere() -> None:
    for text in _all_texts():
        _assert_plain(text)


def test_no_command_text_with_odd_model_names() -> None:
    odd = _model("openrouter/hermes/x", "hermes x", "openrouter", "free", stale=True)
    listed = {"models": [*_listed()["models"], odd], "count": 7, "max": 20}
    text = json.dumps(_area(listed=listed), ensure_ascii=False)
    assert "hermes x" in text  # a name is data: it is shown, not filtered out
    _assert_plain(text, data=("hermes x",))


REAL_SUMMARIES = [
    ("module grant", "router", "Grant router use paid models (llm.paid).", "Allowed paid models"),
    ("module revoke", "router", "Revoke llm.paid from router.", "Stopped allowing paid models"),
    ("module action", "router", "Allow paid models for main from size class T3.",
     "Allowed paid models for some requests"),
    ("module action", "router", "Set the paid budget from 0 to 100 requests a day.",
     "Set the daily limit on paid requests to 100"),
    ("module action", "router", "Set the daily paid limit from $0.00 to $5.00.",
     "Set the daily spending limit to $5.00"),
    ("module action", "router", f"Make {FLASH} the primary model.",
     "Made Gemini 2.5 Flash your primary model"),
    ("module action", "resources", "Create pool role-coding.", "Added the Coding subagent"),
    ("module action", "resources", f"Add {DEEPSEEK} to pool role-coding.",
     "Added DeepSeek V3 (free) to the Coding subagent"),
    ("module action", "resources", "Bind subagent:coding to pool role-coding.", "Set up the Coding subagent"),
    ("module action", "resources", f"Take {OLD} off the list.", "Removed Old Model from your list"),
    ("module action", "resources", "Set openrouter/x:free from auto to disabled.",
     "A change to your models."),
    ("module action", "workers", "workers: role_set.", "A change to your models."),
]  # fmt: skip


def test_history_never_shows_core_summary_text() -> None:
    records = [{"id": f"c{i}", "at": NOW.timestamp() - 60 * i, "op": op, "module": mod, "summary": text,
                "can_undo": True, "undone": False}
               for i, (op, mod, text, _) in enumerate(REAL_SUMMARIES)]  # fmt: skip
    out = models_history(history={"switches": []}, changes={"changes": records}, period="24h", now=NOW,
                         tz=TZ, listed=_listed())  # fmt: skip
    assert [r["what"] for r in out["rows"]] == [want for *_, want in REAL_SUMMARIES]
    _assert_plain(json.dumps(out, ensure_ascii=False))


def test_missing_paid_settings_are_not_read_as_off() -> None:
    base = _spend(cents_per_day=0)
    unreadable = "Your earlier paid-use settings can't be read, so this rule can't be shown."
    for router, granted in ((None, True), (SignalboxError(API_OFF), True), (_router(), None),
                            (_router(), SignalboxError(API_OFF))):  # fmt: skip
        area = _area(spend=base, router=router, paid_granted=granted)
        rule = area["rules"]["spending"]
        assert rule["blocked_by"] == unreadable
        assert rule["on"] is not False and rule["parts"]["amount"] != "$0"
        assert (
            "Your earlier paid-use settings can't be read, so this page can't show the spending rule."
            in area["notes"]
        )
        assert API_OFF not in json.dumps(area)


NOT_ALLOWED = "Paid models are not allowed yet. Apply the change again to allow them within this limit."
PAUSES = (
    "When the limit is reached and no free model can take over, Signalbox pauses your conversation "
    "instead of "
    "using a paid model."
)


def test_a_limit_without_the_paid_grant_says_paid_is_not_allowed_yet() -> None:
    # Security review fix round: a set that stopped after the limit step shows "on" with no permission
    rule = _area(paid_granted=False)["rules"]["spending"]
    assert rule["on"] is True and NOT_ALLOWED in rule["help"]
    assert NOT_ALLOWED not in _area(paid_granted=True)["rules"]["spending"]["help"]
    none = {"cents_per_day": 0, "after": "free"}
    off = _area(spend=_spend(cents_per_day=0), router=_router(spend_limit=none), paid_granted=False)
    assert NOT_ALLOWED not in off["rules"]["spending"]["help"]  # no limit: nothing to allow within


def test_the_spending_help_says_the_conversation_pauses_rather_than_paying() -> None:
    assert PAUSES in _area()["rules"]["spending"]["help"]
    assert PAUSES in _area(spend=_spend(after="ask"))["rules"]["spending"]["help"]


def test_f1_not_suited_says_the_primary_could_not_take_the_request() -> None:
    strip = _area(strip=_strip("not_suited", DEEPSEEK))["strip"]
    assert strip["sentence"] == "Gemini 2.5 Flash can't take this kind of request, on DeepSeek V3 (free)"
    assert strip["light"] == "amber" and strip["actions"] == []
    assert "failing" not in strip["sentence"]
    assert _row(_area(strip=_strip("not_suited", DEEPSEEK)), FLASH)["light"] == "green"  # no cool-down
    sw = {"switches": [{"at": "2026-12-07T10:00:00Z", "consumer": "main", "from": FLASH, "to": DEEPSEEK,
                        "code": "not_suited"}], "from": ""}  # fmt: skip
    [row] = models_history(history=sw, changes={"changes": []}, period="24h", now=NOW, tz=TZ,
                           listed=_listed())["rows"]  # fmt: skip
    assert row["why"] == "Gemini 2.5 Flash can't take this kind of request"
    other = _area(strip=_strip("other", DEEPSEEK))["strip"]
    assert other["sentence"] == "on DeepSeek V3 (free)"


def test_f6_hermes_model_says_hermes_chose_the_last_request() -> None:
    strip = _area(strip=_strip("hermes_model", ""))["strip"]
    assert strip["sentence"] == (
        "Signalbox couldn't choose a model for the last request, so Hermes's own model took it"
    )
    assert strip["light"] == "amber" and strip["actions"] == []
    waiting = _area(strip=_strip("in_use", ""))["strip"]["sentence"]
    assert waiting == "your primary · waiting for the first request"


def test_f6_a_cause_with_no_model_chosen_names_hermes_own_model() -> None:
    quota = _area(strip=_strip("quota", "", "2026-12-07T12:00:00Z"))["strip"]
    assert quota["sentence"] == "Gemini 2.5 Flash quota used up, on Hermes's own model until 17:00"


def test_f3_the_routed_consumer_is_the_one_the_router_names() -> None:
    sw = {"switches": [{"at": "2026-12-07T10:00:00Z", "consumer": "agent:x", "from": FLASH, "to": DEEPSEEK,
                        "code": "quota"}], "from": "", "consumer": "agent:x"}  # fmt: skip
    agent = _strip() | {"consumer": "agent:x"}
    assert _area(history=sw, strip=agent)["rules"]["quota"]["last_acted"] == "15:00"
    [row] = models_history(history=sw, changes={"changes": []}, period="24h", now=NOW, tz=TZ,
                           listed=_listed())["rows"]  # fmt: skip
    assert row["what"] == "Gemini 2.5 Flash → DeepSeek V3 (free)"
    assert row["why"] == "Gemini 2.5 Flash quota used up"
    main = {"switches": [dict(sw["switches"][0], consumer="main")], "from": "", "consumer": "agent:x"}
    [other] = models_history(history=main, changes={"changes": []}, period="24h", now=NOW, tz=TZ,
                             listed=_listed())["rows"]  # fmt: skip
    assert other["why"] != "Gemini 2.5 Flash quota used up"  # "main" is not the routed consumer here
    assert _area(history=main)["rules"]["quota"]["last_acted"] == "15:00"  # the strip names "main" here
    assert _area(history=main, strip=_strip() | {"consumer": "agent:x"})["rules"]["quota"]["last_acted"] == ""


def test_f2_spending_rule_says_the_conversation_model_has_no_known_price() -> None:
    line = (
        "Your conversation's model has no known price, so Hermes won't use it while a daily limit is set. "
        "To keep using it, turn the limit off, or add it to your list with a price if Add a model offers it."
    )
    assert line in _area(spend=_spend(model_unpriced=True))["rules"]["spending"]["help"]
    assert line not in _area(spend=_spend(model_unpriced=False))["rules"]["spending"]["help"]
    assert line not in _area(spend=_spend())["rules"]["spending"]["help"]
    no_limit = _spend(cents_per_day=0, model_unpriced=True)
    assert line not in _area(spend=no_limit, router=_router(spend_limit={"cents_per_day": 0}))["rules"][
        "spending"]["help"]  # fmt: skip


def test_w22_quota_changes_from_the_meter_are_in_history() -> None:
    def rec(i: str, minute: int, op: str, summary: str, undo: bool = True) -> dict[str, Any]:
        return {"id": i, "at": datetime(2026, 12, 7, 10, minute, tzinfo=UTC).timestamp(), "op": op,
                "module": "meter", "summary": summary, "can_undo": undo, "undone": False}  # fmt: skip

    changes = {"changes": [
        rec("q1", 10, "module action", f"Limit {FLASH} to 1 request a day."),
        rec("q2", 20, "module action", "Remove the quota q1 (all models, 5000 tokens a month)."),
        rec("q3", 30, "config set", "Set meter's retention_days from 90 to 30."),  # another area: not listed
    ]}  # fmt: skip
    rows = models_history(history={"switches": []}, changes=changes, period="7d", now=NOW, tz=TZ,
                          listed=_listed())["rows"]  # fmt: skip
    assert [(r["what"], r["undo_id"]) for r in rows] == [
        ("Removed a quota", "q2"),
        ("Limited Gemini 2.5 Flash to 1 request a day", "q1"),
    ]


def test_w6_loading_a_providers_models_reads_as_a_sentence() -> None:
    at = datetime(2026, 12, 7, 10, 0, tzinfo=UTC).timestamp()
    changes = {"changes": [{"id": "i1", "at": at, "op": "module action", "module": "resources",
                            "summary": "Load 312 models of openrouter from models.dev, switched off.",
                            "can_undo": False, "undone": False}]}  # fmt: skip
    [row] = models_history(history={"switches": []}, changes=changes, period="7d", now=NOW, tz=TZ)["rows"]
    assert row["what"] == "Loaded 312 models of openrouter from models.dev" and row["undo_id"] == ""
