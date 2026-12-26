"""The Models area as the page shows it: sentences, lights and rules, never commands.

Pure: nothing here calls the core. Every input is what a read returned, or a ``SignalboxError`` instance when
the read failed (as ``plugin_api._read`` hands it over). An error's own text is never shown: each missing
input has a sentence of this file's own. Names are data, returned as plain text for the page to render
as text.

Every sentence the page shows lives in ``T`` below, so the wording is reviewable in one place.
"""

import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any

from hermes_signalbox.hermes.models_changes import use_label

T: dict[str, str] = {
    # the page as a whole
    "api_off": "Signalbox isn't reachable right now, so this page can't show your models.",
    "note_listed": "The list of your models can't be read right now.",
    "note_strip": "Which model is in use can't be read right now.",
    "note_meter": "The meter is stopped, so spend and quota use aren't shown.",
    "note_roles": "Your subagents can't be listed right now.",
    "note_running": "Running subagents can't be shown right now.",
    "note_pools": "Which models your subagents use can't be shown right now.",
    "note_changes": "Your earlier changes can't be shown right now.",
    "note_switches": "Earlier model switches can't be shown right now.",
    # the strip
    "strip_unknown": "Which model is in use can't be read right now.",
    "strip_no_primary": "No primary model is chosen yet.",
    "strip_waiting": "your primary · waiting for the first request",
    "strip_in_use": "your primary · in use",
    "strip_kept": "kept by you",
    "strip_quota": "{primary} quota used up, on {current} until {until}",
    "strip_failing": "{primary} failing, on {current} for {for_}",
    "strip_failing_now": "{primary} failing, on {current}",
    "strip_limit": "{provider} subscription limit reached, on {current} for now",
    "strip_paid": "{primary} is a paid model and paid use isn't allowed now, on {current}",
    "strip_not_suited": "{primary} can't take this kind of request, on {current}",
    "strip_hermes_model": "Signalbox couldn't choose a model for the last request, "
    "so Hermes's own model took it",
    "strip_other": "on {current}",
    "hermes_own": "Hermes's own model",
    "subagent_line": "{role} working on {model} · {for_}",
    "subagent_title": "{role} subagent",
    # lights
    "light_working": "working",
    "light_off": "off",
    "light_retry": "retry in {for_}",
    "light_quota_used": "{percent}% of quota used",
    "light_quota_up": "quota used up",
    "light_stale": "no longer offered by {provider}",
    "today_quota": "{percent}% of quota",
    # subagent rows
    "uses_profile": "uses the profile {profile}",
    # rules
    "r_no_primary": "You haven't chosen a primary yet, so this rule can't act.",
    "r_no_quota": "Your primary has no quota set, so this rule can't act.",
    "r_meter_quota": "The meter is stopped, so your primary's quota use is unknown.",
    "r_no_fallback": "No free model from the same provider is on your list, so this rule has nowhere to go.",
    "r_no_research": "There is no Research subagent yet, so this rule can't act.",
    "r_no_other": "There is no other model on your list to try, so this rule can't act.",
    "r_meter_spend": "The meter is stopped, so today's spend is unknown.",
    "r_amount": "Enter a daily amount to apply this rule.",
    "r_paid_no_limit": "Paid models are allowed, but no daily limit is set yet. "
    "Enter a daily amount to apply this rule.",
    "h_quota_use": "Goes back to your primary when the quota resets.",
    "h_quota_subscription": "A subscription's allowance can't be read, so Signalbox can't predict its reset. "
    "It waits the time you set and tries again.",
    "h_deep": "Hermes decides when to hand research off; Signalbox will decide from a later release.",
    "h_failure": "A model that failed is left alone for this long, then tried again.",
    "h_spend_all": "The limit covers all paid spend of the day, main conversation and subagents together.",
    "h_spend_inflight": "It stops new paid work. Requests already running when the limit is reached finish, "
    "so the day can go slightly over; the spend shown is the actual amount.",
    "h_spend_pause": "When the limit is reached and no free model can take over, Signalbox pauses your "
    "conversation instead of using a paid model.",
    "h_spend_no_grant": "Paid models are not allowed yet. "
    "Apply the change again to allow them within this limit.",
    "h_spend_price": "A paid model with no known price can't be added as paid until you enter a price.",
    "h_spend_ask": "Stop and ask me blocks new turns in the main conversation. Subagents can't be blocked, "
    "so after the limit they are steered to free models.",
    "h_spend_old": "A limit on paid requests set earlier also still applies.",
    "h_spend_reached": "Today's limit is reached.",
    "h_spend_unpriced": "{n} paid responses had no known price, so today's total may be low.",
    "h_spend_model_price": "Your conversation's model has no known price, "
    "so Hermes won't use it while a daily limit is set. To keep using it, turn the limit off, "
    "or add it to your list with a price if Add a model offers it.",
    "after_free": "stay on free models",
    "after_ask": "stop and ask me",
    # history
    "hist_back": "back on your primary",
    "hist_quota": "{from_} quota used up",
    "hist_limit": "{from_} limit reached",
    "hist_failing": "{from_} failing",
    "hist_kept": "kept by you",
    "hist_paid": "{from_} is paid and paid use wasn't allowed",
    "hist_not_suited": "{from_} can't take this kind of request",
    "hist_router": "chosen by the router",
    "hist_subagent": "chosen for the {role} subagent",
    "hist_you": "made by you",
    "hist_change_other": "A change to your models.",
    "c_allow_paid": "Allowed paid models",
    "c_stop_paid": "Stopped allowing paid models",
    "c_paid_some": "Allowed paid models for some requests",
    "c_paid_none": "Stopped allowing paid models for some requests",
    "c_requests": "Set the daily limit on paid requests to {n}",
    "c_spend": "Set the daily spending limit to {amount}",
    "c_rules": "Changed the quota and failure rules",
    "c_primary": "Made {model} your primary model",
    "c_keep": "Kept {model} until you change it",
    "c_back": "Went back to your primary model",
    "c_sub_new": "Added the {role} subagent",
    "c_sub_gone": "Removed the {role} subagent's models",
    "c_sub_add": "Added {model} to the {role} subagent",
    "c_sub_drop": "Removed {model} from the {role} subagent",
    "c_sub_bind": "Set up the {role} subagent",
    "c_sub_unbind": "Detached the {role} subagent from its models",
    "c_use_list": "Let Signalbox choose from your list",
    "c_list_add": "Added {model} to your list",
    "c_list_edit": "Changed {model}'s entry on your list",
    "c_list_remove": "Removed {model} from your list",
    "c_quota": "Limited {model} to {amount} a {period}",
    "c_quota_gone": "Removed a quota",
    "c_loaded": "Loaded {n} of {provider} from models.dev",
    "note_paid": "Your earlier paid-use settings can't be read, so this page can't show the spending rule.",
    "r_paid_unknown": "Your earlier paid-use settings can't be read, so this rule can't be shown.",
    "lasted_now": "still in use",
    "lasted_short": "under a minute",
    "bad_period": "Choose 24 hours, 7 days or 30 days.",
}

_PROVIDERS = {
    "anthropic": "Claude", "claude": "Claude", "google": "Google", "gemini": "Google",
    "openrouter": "OpenRouter", "huggingface": "Hugging Face", "hf": "Hugging Face",
}  # fmt: skip
_SELF_HOSTED = {"ollama", "lmstudio", "llama.cpp", "llamacpp", "vllm", "local", "jan"}
_COSTS = {"free": "free", "paid": "paid", "subscribed": "subscription", "self-hosted": "self-hosted"}
_AREA_MODULES = {"router", "resources", "workers"}  # the modules whose changes this area makes
_PERIODS = {"24h": "24h", "24 hours": "24h", "7d": "7d", "7 days": "7d", "30d": "30d", "30 days": "30d"}


def _failed(x: Any) -> bool:
    return isinstance(x, Exception)


def _provider(raw: str) -> str:
    low = raw.lower()
    if low in _SELF_HOSTED:
        return "Self-hosted"
    return _PROVIDERS.get(low) or (raw[:1].upper() + raw[1:])


def _when_utc(value: Any) -> datetime | None:
    """A time as a UTC datetime: ISO text ending in Z, or Unix seconds."""
    try:
        if isinstance(value, bool) or value is None or value == "":
            return None
        if isinstance(value, int | float):
            return datetime.fromtimestamp(float(value), UTC)
        return datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except (ValueError, OverflowError, OSError):
        return None


def _aware(now: datetime) -> datetime:
    return now if now.tzinfo else now.replace(tzinfo=UTC)


def _clock(at: datetime, now: datetime, tz: tzinfo | None) -> str:
    """Local time of day, with the weekday and date when it is not today."""
    local, today = at.astimezone(tz), now.astimezone(tz)
    if local.date() == today.date():
        return local.strftime("%H:%M")
    return f"{local:%a} {local.day} {local:%b} {local:%H:%M}"


def _span(seconds: float) -> str:
    minutes = max(1, -(-int(seconds) // 60))
    hours, rest = divmod(minutes, 60)
    if not hours:
        return f"{minutes} min"
    return f"{hours} h" if not rest else f"{hours} h {rest} min"


def _words(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    if seconds % 3600 == 0:
        n = seconds // 3600
        return f"{n} hour{'s' if n != 1 else ''}"
    n = round(seconds / 60)
    return f"{n} minute{'s' if n != 1 else ''}"


def _dollars(cents: int) -> str:
    return f"${cents // 100}" if cents % 100 == 0 else f"${cents / 100:.2f}"


def _cap(name: str) -> str:
    return name[:1].upper() + name[1:]


def period_start(period: str, now: datetime, tz: tzinfo | None = None) -> float:
    """Unix seconds at which a History filter starts: ``24h`` (the last 24 hours, rolling), ``7d`` or ``30d``.
    ``tz`` is kept for callers that pass the zone; a rolling span does not depend on it."""
    kind = _PERIODS.get(period)
    if kind is None:
        raise ValueError(T["bad_period"])
    days = {"24h": 1, "7d": 7, "30d": 30}[kind]
    return (_aware(now) - timedelta(days=days)).timestamp()


class _Names:
    """Model names from the short list: the listed name, else the id."""

    def __init__(self, listed: Any) -> None:
        self.rows: dict[str, Mapping[str, Any]] = {}
        if not _failed(listed) and isinstance(listed, Mapping):
            for row in listed.get("models", []):
                self.rows[str(row.get("id", ""))] = row

    def name(self, rid: str) -> str:
        row = self.rows.get(rid)
        return str(row.get("name") or rid) if row else rid

    def cost(self, rid: str) -> str:
        row = self.rows.get(rid)
        kind = str(row.get("cost_kind", "")) if row else ""
        return _COSTS.get(kind, kind)

    def provider(self, rid: str) -> str:
        row = self.rows.get(rid)
        return str(row.get("provider", "")) if row else rid.split("/", 1)[0]


def _quota_percent(rid: str, quotas: Any) -> float | None:
    """The highest share used among the quotas that name this model or its provider."""
    if _failed(quotas) or not isinstance(quotas, Mapping):
        return None
    scopes = {rid, f"provider:{rid.split('/', 1)[0]}"}
    found = [float(q.get("percent", 0)) for q in quotas.get("quotas", []) if q.get("scope") in scopes]
    return max(found) if found else None


def _switch_on(router: Any, name: str) -> bool:
    if _failed(router) or not isinstance(router, Mapping):
        return True  # both rules are on unless switched off
    return bool((router.get("switches") or {}).get(name, True))


def _routed(read: Any) -> str:
    """The consumer the router's primary belongs to, as its ``strip`` or ``history`` read names it."""
    return str(read.get("consumer") or "main") if isinstance(read, Mapping) else "main"


def _last_acted(
    history: Any, codes: tuple[str, ...], now: datetime, tz: tzinfo | None, routed: str = "main"
) -> str:
    if _failed(history) or not isinstance(history, Mapping):
        return ""
    for row in history.get("switches", []):  # newest first
        if row.get("consumer") == routed and row.get("code") in codes:
            at = _when_utc(row.get("at"))
            return _clock(at, now, tz) if at else ""
    return ""


def _strip_view(
    strip: Any, names: _Names, lines: list[dict[str, Any]], now: datetime, tz: tzinfo | None
) -> dict[str, Any]:
    out: dict[str, Any] = {"light": "grey", "sentence": T["strip_unknown"], "primary": "", "current": "",
                           "code": "", "since": "", "until": "", "actions": [], "key": "",
                           "second_lines": lines}  # fmt: skip
    if _failed(strip) or not isinstance(strip, Mapping):
        return out
    primary, current, code = (
        str(strip.get("primary", "")),
        str(strip.get("current", "")),
        str(strip.get("code", "")),
    )
    until = _when_utc(strip.get("until"))
    # an empty ``current`` with a cause: the router chose none, so Hermes's own model took the request
    ctx = {"primary": names.name(primary), "current": names.name(current) if current else T["hermes_own"],
           "until": _clock(until, now, tz) if until else "",
           "for_": _span((until - now).total_seconds()) if until and until > now else "",
           "provider": _provider(names.provider(primary)) if primary else ""}  # fmt: skip
    back = {"id": "back_now", "label": "Back now"}
    keep = {"id": "keep", "label": "Keep"}
    light, actions = "amber", [back, keep]
    if code == "no_primary":
        sentence, light, actions = T["strip_no_primary"], "grey", []
    elif code == "in_use":
        sentence, light, actions = (T["strip_in_use"] if current else T["strip_waiting"]), "green", []
    elif code == "kept":
        sentence, actions = T["strip_kept"], [back]
    elif code == "quota":
        sentence = T["strip_quota"].format(**ctx)
    elif code == "failing":
        sentence = T["strip_failing"].format(**ctx) if ctx["for_"] else T["strip_failing_now"].format(**ctx)
    elif code == "limit_reached":
        sentence = T["strip_limit"].format(**ctx)
    elif code == "paid_not_allowed":
        sentence = T["strip_paid"].format(**ctx)
    elif code == "hermes_model":
        sentence, actions = T["strip_hermes_model"], []
    elif code == "not_suited":  # one request the primary can't take; the next goes back by itself
        sentence, actions = T["strip_not_suited"].format(**ctx), []
    else:
        sentence = T["strip_other"].format(**ctx)
    out.update(light=light, sentence=sentence, primary=primary, current=current, code=code,
               since=str(strip.get("since", "")), until=str(strip.get("until", "")), actions=actions,
               key=f"{code}|{current}|{strip.get('since', '')}")  # fmt: skip
    return out


def _second_lines(running: Any, names: _Names, now: datetime) -> list[dict[str, Any]]:
    """One line per running child. ``actions`` stays empty: Signalbox cannot stop a child Hermes started."""
    if _failed(running) or not isinstance(running, Mapping):
        return []
    lines = []
    for run in running.get("runs", []):
        started = _when_utc(run.get("started_at"))
        role = str(run.get("role") or "")
        if not role or started is None:
            continue
        title = T["subagent_title"].format(role=_cap(role))
        model = names.name(str(run.get("target") or "")) or "a model"
        for_ = _span(max((now - started).total_seconds(), 0))
        lines.append({"text": T["subagent_line"].format(role=title, model=model, for_=for_), "actions": []})
    return lines


def _uses(rid: str, primary: str, pools: Any) -> list[str]:
    uses = ["primary"] if rid and rid == primary else []
    if not _failed(pools) and isinstance(pools, Mapping):
        for pool in pools.get("pools", []):
            if any(m.get("id") == rid for m in pool.get("models", [])):
                uses += sorted(c for c in pool.get("consumers", []) if str(c).startswith("subagent:"))
    return uses


def _light(
    row: Mapping[str, Any], is_primary: bool, cooling: float | None, percent: float | None
) -> tuple[str, str]:
    if row.get("state") == "disabled":
        return "grey", T["light_off"]
    if is_primary and cooling is not None:
        return "red", T["light_retry"].format(for_=_span(cooling))
    if percent is not None and percent >= 100:
        return "red", T["light_quota_up"]
    if row.get("stale"):
        return "amber", T["light_stale"].format(provider=row.get("provider", ""))
    if percent is not None and percent >= 80:
        return "amber", T["light_quota_used"].format(percent=round(percent))
    return "green", T["light_working"]


def _models(names: _Names, strip: Any, quotas: Any, pools: Any, now: datetime) -> list[dict[str, Any]]:
    primary, cooling = "", None
    if not _failed(strip) and isinstance(strip, Mapping):
        primary = str(strip.get("primary", ""))
        until = _when_utc(strip.get("until"))
        if strip.get("code") in ("quota", "limit_reached", "failing") and until and until > now:
            cooling = (until - now).total_seconds()
    out = []
    for rid, row in names.rows.items():
        is_primary = rid == primary
        percent = _quota_percent(rid, quotas)
        light, word = _light(row, is_primary, cooling if is_primary else None, percent)
        today = ""
        if light == "red" and is_primary and cooling is not None:
            today = word
        elif percent is not None:
            today = T["today_quota"].format(percent=round(percent))
        uses = _uses(rid, primary, pools)
        out.append({
            "id": rid, "name": names.name(rid), "primary": is_primary, "good_at": str(row.get("good_at", "")),
            "provider": _provider(str(row.get("provider", ""))), "cost": names.cost(rid), "light": light,
            "light_word": word, "today": today, "uses": uses,
            "uses_text": [use_label(u) for u in uses], "state": str(row.get("state", "")),
        })  # fmt: skip
    return out


def _subagents(roles: Any, pools: Any, names: _Names) -> list[dict[str, Any]]:
    if _failed(roles) or not isinstance(roles, Mapping):
        return []
    pool_list = [] if _failed(pools) or not isinstance(pools, Mapping) else pools.get("pools", [])
    out = []
    for role in roles.get("roles", []):
        name = str(role["name"])
        model_id, profile = "", role.get("profile")
        for pool in pool_list:
            if f"subagent:{name}" in pool.get("consumers", []) and pool.get("models"):
                model_id = str(pool["models"][0]["id"])
        if profile:
            model, cost = T["uses_profile"].format(profile=profile), "paid" if role.get("paid") else ""
        else:
            model, cost = (names.name(model_id), names.cost(model_id)) if model_id else ("", "")
        out.append({"name": name, "label": _cap(name), "purpose": str(role.get("description", "")),
                    "model_id": model_id, "model": model, "cost": cost,
                    "persona": bool(profile)})  # fmt: skip
    return out


def _rules(
    inp: Mapping[str, Any],
    names: _Names,
    models: list[dict[str, Any]],
    subagents: list[dict[str, Any]],
    now: datetime,
    tz: tzinfo | None,
) -> dict[str, dict[str, Any]]:
    strip, spend, quotas, router = inp["strip"], inp["spend"], inp["quotas"], inp["router"]
    history, paid_granted, listed = inp["history"], inp["paid_granted"], inp["listed"]
    router_ok = not _failed(router) and isinstance(router, Mapping)
    primary = str(strip.get("primary", "")) if not _failed(strip) and isinstance(strip, Mapping) else ""
    row = names.rows.get(primary)
    # the consumer the primary belongs to: the strip names it, else the history read does
    routed = _routed(strip if isinstance(strip, Mapping) and strip.get("consumer") else history)

    # 1. quota
    fallback = next(
        (m for m in models if not m["primary"] and m["cost"] == "free" and m["state"] != "disabled"
         and names.rows[m["id"]].get("provider") == (row or {}).get("provider")
         and not names.rows[m["id"]].get("stale")),
        None,
    )  # fmt: skip
    subscribed = bool(row) and row.get("cost_kind") == "subscribed"  # type: ignore[union-attr]
    quota: dict[str, Any] = {"on": _switch_on(router, "quota"),
                             "parts": {"model": names.name(primary) if primary else "",
                                       "fallback": fallback["name"] if fallback else ""},
                             "help": [T["h_quota_subscription"] if subscribed else T["h_quota_use"]],
                             "last_acted": _last_acted(history, ("quota", "limit_reached"), now, tz, routed),
                             "blocked_by": ""}  # fmt: skip
    if subscribed and router_ok:
        quota["wait_seconds"] = int(router.get("subscription_wait_seconds", 3600))
        quota["parts"]["wait"] = _words(quota["wait_seconds"])
    if not primary or not row:
        quota["blocked_by"] = T["r_no_primary"]
    elif not subscribed and _quota_percent(primary, quotas) is None:
        quota["blocked_by"] = T["r_meter_quota"] if _failed(quotas) else T["r_no_quota"]
    elif not fallback:
        quota["blocked_by"] = T["r_no_fallback"]

    # 2. deep work
    research = next((s for s in subagents if s["name"] == "research"), None)
    deep: dict[str, Any] = {"on": research is not None,
                            "parts": {"subagent": T["subagent_title"].format(role="Research"),
                                      "model": research["model"] if research else ""},
                            "help": [T["h_deep"]], "last_acted": "",
                            "blocked_by": "" if research else T["r_no_research"]}  # fmt: skip

    # 3. failure
    cooldown = int(router.get("cooldown_seconds", 60)) if router_ok else 60
    usable = [m for m in models if m["state"] != "disabled"]
    failure: dict[str, Any] = {"on": _switch_on(router, "failure"), "parts": {"cooldown": _words(cooldown)},
                               "seconds": cooldown,
                               "help": [T["h_failure"]],
                               "last_acted": _last_acted(history, ("failing",), now, tz, routed),
                               "blocked_by": "" if len(usable) > 1 or _failed(listed)
                               else T["r_no_other"]}  # fmt: skip

    # 4. spending: starts from what is in effect (spec section 9, "Existing installs")
    spend_ok = not _failed(spend) and isinstance(spend, Mapping)
    old: Mapping[str, Any] = router.get("spend_limit") or {} if router_ok else {}
    limit = int(spend["cents_per_day"] if spend_ok else old.get("cents_per_day", 0))
    after = str(spend["after"] if spend_ok else old.get("after", "free"))
    requests = int(router.get("paid_requests_per_day", 0)) if router_ok else 0
    paid_possible = bool(paid_granted) and router_ok and bool(router.get("rules")) and requests > 0
    help_: list[str] = [T["h_spend_all"], T["h_spend_inflight"], T["h_spend_pause"], T["h_spend_price"]]
    if (
        limit > 0 and paid_granted is False
    ):  # a set that stopped after the limit step: nothing is paid for yet
        help_.insert(0, T["h_spend_no_grant"])
    if after == "ask":
        help_.append(T["h_spend_ask"])
    if limit > 0 and requests > 0:
        help_.append(T["h_spend_old"])
    if spend_ok and spend.get("reached"):
        help_.append(T["h_spend_reached"])
    if spend_ok and limit > 0 and spend.get("model_unpriced"):
        help_.append(T["h_spend_model_price"])
    if spend_ok and int(spend.get("unpriced", 0)) > 0:
        help_.append(T["h_spend_unpriced"].format(n=int(spend["unpriced"])))
    on: bool | None
    on, amount, blocked = (
        (True, _dollars(limit), "") if limit > 0 else (paid_possible, "" if paid_possible else "$0", "")
    )
    if limit <= 0 and paid_possible:
        blocked = T["r_paid_no_limit"]
    if not spend_ok:
        blocked = T["r_meter_spend"]
    if limit <= 0 and not (router_ok and isinstance(paid_granted, bool)):
        # What the old controls allow is unknown: say so, never "off, $0" (spec section 9)
        on, amount, blocked = None, "", T["r_paid_unknown"]
    spending: dict[str, Any] = {
        "on": on,
        "parts": {"amount": amount, "after": T["after_ask"] if after == "ask" else T["after_free"],
                  "today": _dollars(int(spend["cents_today"])) if spend_ok else ""},
        "help": help_, "last_acted": "", "blocked_by": blocked,
        # for the page's editors and its change set (Task 7): the values as stored, never shown as such
        "cents_per_day": limit, "after_key": "ask" if after == "ask" else "free",
        "paid_granted": paid_granted if isinstance(paid_granted, bool) else None,
    }  # fmt: skip
    return {"quota": quota, "deep_work": deep, "failure": failure, "spending": spending}


def _pool_names(pools: Any) -> list[str] | None:
    """Every pool by name, also an empty or unbound one (a new subagent's pool may already exist); None when
    the pools could not be read, so the page offers no subagent change it cannot build."""
    if _failed(pools) or not isinstance(pools, Mapping):
        return None
    return sorted({str(p.get("name", "")) for p in pools.get("pools", []) if p.get("name")})


def models_area(
    *,
    listed: Any,
    strip: Any,
    spend: Any,
    quotas: Any,
    roles: Any,
    running: Any,
    pools: Any,
    now: datetime,
    tz: tzinfo | None = None,
    router: Any = None,
    paid_granted: bool | None = None,
    history: Any = None,
) -> dict[str, Any]:
    """The whole first screen: the strip, the short list, the subagents and the four rules.

    ``tz`` is the zone times are shown in (default: this machine's). ``router`` is the router's ``status``
    read, ``paid_granted`` whether the router holds the paid-models grant, and ``history`` the router's
    ``history`` read; the first two let the spending rule start from what the old controls allow, the third
    says when a rule last acted. All three are optional: without them those parts read as unknown.
    """
    now = _aware(now)
    required = {"listed": listed, "strip": strip, "spend": spend, "quotas": quotas, "roles": roles,
                "running": running, "pools": pools}  # fmt: skip
    names = _Names(listed)
    models = _models(names, strip, quotas, pools, now)
    subagents = _subagents(roles, pools, names)
    inputs = {**required, "router": router, "paid_granted": paid_granted, "history": history}
    notes = []
    if all(_failed(v) for v in required.values()):
        notes = [T["api_off"]]
    else:
        for key, note in (("listed", "note_listed"), ("strip", "note_strip"), ("roles", "note_roles"),
                          ("running", "note_running"), ("pools", "note_pools")):  # fmt: skip
            if _failed(required[key]):
                notes.append(T[note])
        if _failed(spend) or _failed(quotas):
            notes.append(T["note_meter"])
        if _failed(router) or router is None or not isinstance(paid_granted, bool):
            notes.append(T["note_paid"])
    return {
        "strip": _strip_view(strip, names, _second_lines(running, names, now), now, tz),
        "models": models,
        "subagents": subagents,
        "pool_names": _pool_names(pools),
        "rules": _rules(inputs, names, models, subagents, now, tz),
        "notes": notes,
    }


_ID = r"([^\s]+?)"
_ROLE = r"role-([a-z][a-z0-9_-]{0,31})"
# What a change record's summary says, as (pattern, template key, groups): the core's summary text is only
# ever matched here, never shown; the page shows the template, filled with the listed names.
_CHANGES: list[tuple[re.Pattern[str], str, tuple[str, ...]]] = [
    (re.compile(p + r"\Z"), key, groups)
    for p, key, groups in (
        (r"Grant router .*\(llm\.paid\)\.", "c_allow_paid", ()),
        (r"Revoke llm\.paid from router\.", "c_stop_paid", ()),
        (r"Allow paid models for .+ from size class \w+\.", "c_paid_some", ()),
        (r"Remove .+'s paid rule; none of its requests go out paid\.", "c_paid_none", ()),
        (r"Set the paid \w+ from \d+ to (\d+) requests a day\.", "c_requests", ("n",)),
        (r"Set the daily paid limit from \S+ to (\$[\d.,]+)\.", "c_spend", ("amount",)),
        (r"Change the quota and failure rules\.", "c_rules", ()),
        (r"Make " + _ID + r" the primary model\.", "c_primary", ("model",)),
        (r"Stay on " + _ID + r" instead of going back to the primary\.", "c_keep", ("model",)),
        (r"Go back to the primary model, .+\.", "c_back", ()),
        (r"Create pool " + _ROLE + r"\.", "c_sub_new", ("role",)),
        (r"Delete pool " + _ROLE + r"\.", "c_sub_gone", ("role",)),
        (r"Add " + _ID + r" to pool " + _ROLE + r"\.", "c_sub_add", ("model", "role")),
        (r"Remove " + _ID + r" from pool " + _ROLE + r"\.", "c_sub_drop", ("model", "role")),
        (r"Bind subagent:([a-z][a-z0-9_-]{0,31}) to pool " + _ROLE + r"\.", "c_sub_bind", ("role", "pool")),
        (r"Unbind subagent:([a-z][a-z0-9_-]{0,31})\.", "c_sub_unbind", ("role",)),
        (r"Let Signalbox choose from your list\.", "c_use_list", ()),
        (r"Put " + _ID + r" on the list\.", "c_list_add", ("model",)),
        (r"Change " + _ID + r"'s entry on the list\.", "c_list_edit", ("model",)),
        (r"Take " + _ID + r" off the list\.", "c_list_remove", ("model",)),
        (r"Limit (.+?) to (.+) a (day|month)\.", "c_quota", ("model", "amount", "period")),
        (r"Remove the quota .+\.", "c_quota_gone", ()),
        (r"Load (\d+ models?) of ([a-z0-9._-]+) from models\.dev, switched off\.", "c_loaded",
         ("n", "provider")),
    )
]  # fmt: skip
_QUOTA_CHANGE = re.compile(r"(Limit .+ to .+ a (day|month)|Remove the quota .+)\.\Z")


def _area_change(rec: Mapping[str, Any]) -> bool:
    """A change this area makes: any change of router, resources or workers, and the meter's quota actions
    (W-22: the quota editor writes through the meter). The meter's own settings are another area."""
    module = rec.get("module")
    if module in _AREA_MODULES:
        return True
    return (
        module == "meter"
        and rec.get("op") == "module action"
        and bool(_QUOTA_CHANGE.match(str(rec.get("summary", "")).strip()))
    )


def _change_what(summary: str, names: _Names) -> str:
    """The History sentence for a change record. Unrecognised summaries read as the general sentence."""
    text = summary.strip()
    for pattern, key, groups in _CHANGES:
        found = pattern.match(text)
        if not found:
            continue
        values = dict(zip(groups, found.groups(), strict=False))
        values.pop("pool", None)
        if "model" in values:
            values["model"] = names.name(values["model"])
        if "role" in values:
            values["role"] = _cap(values["role"])
        return T[key].format(**values)
    return T["hist_change_other"]


def _why(code: str, consumer: str, from_: str, routed: str = "main") -> str:
    if consumer != routed:
        if not consumer.startswith("subagent:"):
            return T["hist_router"]
        return T["hist_subagent"].format(role=_cap(consumer.removeprefix("subagent:")))
    table = {"in_use": "hist_back", "quota": "hist_quota", "limit_reached": "hist_limit",
             "failing": "hist_failing",
             "kept": "hist_kept", "paid_not_allowed": "hist_paid",
             "not_suited": "hist_not_suited"}  # fmt: skip
    return T[table[code]].format(from_=from_) if code in table else T["hist_router"]


def models_history(
    *,
    history: Any,
    changes: Any,
    period: str,
    now: datetime,
    tz: tzinfo | None = None,
    listed: Any = None,
) -> dict[str, Any]:
    """History: model switches and the changes made in this area, newest first.

    ``history`` is the router's ``history`` read and ``changes`` the change path's ``list``; ``listed`` (the
    short list) is optional and only gives the names. ``undo_id`` is the change record's id when it can
    still be undone, else empty. ``period`` is ``24h``, ``7d`` or ``30d``.
    """
    now = _aware(now)
    start = period_start(period, now, tz)
    names = _Names(listed)
    rows: list[tuple[float, dict[str, Any]]] = []
    notes = []
    if _failed(history) and _failed(changes):
        return {"rows": [], "notes": [T["api_off"]]}
    if _failed(history):
        notes.append(T["note_switches"])
    else:
        newer: dict[str, datetime] = {}  # per consumer: when its next switch happened (newest first)
        routed = _routed(history)
        for sw in history.get("switches", []):
            at, consumer = _when_utc(sw.get("at")), str(sw.get("consumer", "main"))
            if at is None:
                continue
            ended = newer.get(consumer)
            newer[consumer] = at
            if at.timestamp() < start:
                continue
            old, new = names.name(str(sw.get("from", ""))), names.name(str(sw.get("to", "")))
            what = f"{old} → {new}"
            if consumer.startswith("subagent:"):
                what = f"{T['subagent_title'].format(role=_cap(consumer.removeprefix('subagent:')))}: {what}"
            rows.append((at.timestamp(), {
                "kind": "switch", "at": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "when": _clock(at, now, tz),
                "what": what, "why": _why(str(sw.get("code", "")), consumer, old, routed),
                "lasted": _span((ended - at).total_seconds()) if ended and ended - at >= timedelta(minutes=1)
                else T["lasted_short"] if ended else T["lasted_now"],
                "undo_id": "",
            }))  # fmt: skip
    if _failed(changes):
        notes.append(T["note_changes"])
    else:
        for rec in changes.get("changes", []):
            at = _when_utc(rec.get("at"))
            if at is None or at.timestamp() < start or not _area_change(rec):
                continue
            rows.append((at.timestamp(), {
                "kind": "change", "at": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "when": _clock(at, now, tz),
                "what": _change_what(str(rec.get("summary", "")), names),
                "why": T["hist_you"], "lasted": "",
                "undo_id": str(rec.get("id", "")) if rec.get("can_undo") and not rec.get("undone") else "",
            }))  # fmt: skip
    rows.sort(key=lambda r: r[0], reverse=True)
    return {"rows": [r for _, r in rows], "notes": notes}
