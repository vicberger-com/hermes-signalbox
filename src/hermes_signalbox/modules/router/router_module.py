"""M3 router and failover (spec: README.md in this directory).

Hermes ``llm_request`` middleware (through the core bridge, ADR-0004) picks the model for each request from
the consumer's pool in the resource registry (``resources.resolve``), within the active provider. Free and
self-hosted first; a paid resource only with the ``llm.paid`` grant, a rule for the consumer and tier, and
daily budget left. A failed request (``api_request_error``) cools its resource down, and Hermes's next retry
gets the next candidate; after ``max_attempts`` failures in one turn the router stops rewriting.

A route that misses the bridge deadline fails closed (ADR-0013): ``route_timeout`` sends a free candidate
remembered from an earlier route, or lets the configured model through and charges it if it is paid (with
``hard_stop`` also blocking the next turn). A late route result never charges or records its own choice.

Settings, ``[modules.router]``::

    consumer = "main"          # registry consumer whose pool is routed
    providers = ["conversation"] # Hermes provider ids the router acts on; "conversation" (the default)
                                 # stands for the provider the main conversation's requests use (W-6)
    max_attempts = 3
    cooldown_seconds = 60
    subscription_wait_seconds = 3600  # wait after a subscribed model answers 429 (limit reached)
"""

from __future__ import annotations

import contextlib
import json
import re
import secrets as _random
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from typing import Any

from hermes_signalbox.errors import SignalboxError
from hermes_signalbox.modkit import StateTables, int_setting

from .engine import TIERS, Candidate, Need, candidates_from, need_for, rank, tier_for, unfit

_CONSUMER = re.compile(r"(main|(subagent|function|agent):[A-Za-z0-9._-]{1,64})\Z")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}\Z")
_PROVIDER = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
CONVERSATION = "conversation"  # W-6: the providers word for "the provider the main conversation uses"
KEEP_DECISIONS = 1000
KEEP_SWITCHES = 5000  # newest model switches kept (a month of History); decisions are pruned far sooner
PRUNE_SLACK = 100  # H1 C-14: prune once the log is this many rows over KEEP_DECISIONS, in one statement
_TURNS = 1000
KNOWN_SECONDS = 600.0  # how long remembered candidates may serve the timeout fallback (ADR-0013)
HOT_PATH_WAIT = 1.0  # total state-store wait per routed request; shorter than the bridge deadline (2 s)
_MAX_OWED = 1000
SPEND_CACHE_SECONDS = 30.0  # how long today's paid total is reused (the meter caches its quotas the same way)
MAX_CENTS_PER_DAY = 10_000_000
AFTER_LIMIT = ("free", "ask")
PAID_LIMIT_CODE = "paid_limit_reached"  # a gate returns a code; the bridge writes the sentence (ADR-0006)
PAID_LIMIT_MESSAGE = "Today's paid limit is reached. Raise it in Signalbox to continue on paid models."
SPEND_UNKNOWN_CODE = "paid_spend_unknown"  # final review F2: the total can't be read (meter or registry down)
SPEND_UNKNOWN_MESSAGE = "Today's paid spend can't be read, so paid models wait until it can."
MODEL_PRICE_CODE = "model_price_unknown"  # final review F2: the configured model has no known price
MODEL_PRICE_MESSAGE = (
    "The conversation's model has no known price, so it isn't used while a daily limit is set."
)
_NOT_PAID = frozenset({"free", "self-hosted", "subscribed"})  # every other class counts as paid in the total
SPEND_SOFT_SECONDS = 10.0  # a total this old is refreshed off the request path, before it expires
SPEND_FAILURE_SECONDS = 5.0  # how long a failed read stays "unknown" before the next try
GATE_READ_SECONDS = 1.0  # the turn gate's own spend read: well inside the bridge's 2 s gate timeout (N-2)
# Final review F1: why a pinned model was passed over for one request, as the decision's reason carries it
# ("...; pinned <id> <why>"). ``_NOT_SUITED`` reasons belong to that request, not to the model: a detour, not
# a switch. The model's own lasting causes ("no known price", "unknown cost class", "not reachable") are not
# in it: they hold for every request, so moving off the model is a switch, coded ``other`` (corrective round).
_PIN_NOTE = re.compile(r"; pinned (\S+) ([^;]+)")
_NOT_SUITED = frozenset({"no tool calling", "no image input", "context too small"})


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d")


def _check(pattern: re.Pattern[str], value: Any, what: str) -> str:
    if not isinstance(value, str) or not pattern.match(value):
        raise SignalboxError(f"invalid {what} {str(value)[:80]!r}")
    return value


_int_setting = partial(int_setting, "router")


def _is_quota_wait(reason: Any) -> bool:
    """A cool-down that belongs to the quota rule: a used-up quota, or a subscription's reached limit."""
    return str(reason).startswith("quota") or str(reason) == "limit reached"


def _detour(reason: str) -> bool:
    """The decision passed over its pinned model only because that model could not take this request."""
    found = _PIN_NOTE.search(reason)
    return found is not None and found.group(2) in _NOT_SUITED


def _unregistered(provider: str, model: str) -> Candidate:
    """A delegated child's model the registry does not know (H1 C-7): treated as paid, so it is gated and
    counted like one. The main session keeps the M6 rule (unknown models are never blocked)."""
    return Candidate(id=f"{provider}/{model}"[:200], model=model, cost_class="paid", state="manual",
                     tags=frozenset(), context=None, priced=False)  # fmt: skip


class RouterModule(StateTables):
    RESOLVE_TTL_SECONDS = 5.0  # H1 C-14: how long one resources.resolve answer is reused
    RESPONSE_SETTLE_SECONDS = (
        0.5  # a refresh after a response waits this long: the meter records it in parallel
    )

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.ctx: Any = None
        self.clock = clock
        self.settings: dict[str, Any] = {}
        self._failures: OrderedDict[str, int] = OrderedDict()  # turn id -> failed attempts (bounded)
        self._sent: OrderedDict[str, str] = OrderedDict()  # api request id -> resource sent (bounded)
        self._warned: dict[str, str] = {}  # resource -> day a paid pass-through was last audited
        self._lock = threading.Lock()
        self._seq = 0
        # ADR-0013: memory-only state for ``route_timeout``. ``_fast`` is never held across I/O, so the
        # fallback answers while a slow route still holds ``_lock``.
        self._fast = threading.Lock()
        self._known: dict[tuple[str, str], tuple[float, tuple[Candidate, ...]]] = {}
        self._decisions: int | None = None  # running row count of the decision log (H1 C-14)
        self._switch_rows: int | None = None  # running row count of the switch log
        self._last: dict[str, str] = {}  # consumer -> the model it was last given (bounded)
        self._history_from: str | None = None  # when the switch history starts (cached kv ``history_from``)
        self._spend_ok = True  # the last spend read worked: the router log says so only when that changes
        self._resolved: dict[str, tuple[float, list[Any]]] = {}  # consumer -> (time, resources.resolve rows)
        self._cool_mem: dict[str, tuple[float, str]] = {}  # resource or scope -> (until, reason)
        self._owed: list[tuple[str, str]] = []  # (day, resource): paid pass-throughs not yet written
        self._unsettled: list[tuple[str, str, str]] = []  # (provider, consumer, model) sent, cost unknown
        # (time, cents today or None when the read failed, unpriced responses); written by _refresh_spend only
        self._spend_cache: tuple[float, int | None, int] | None = None
        self._refresher: threading.Thread | None = None  # the running spend refresh, if any
        self._refreshing = False  # a refresh is in progress (set under _fast before its thread starts)
        self._rerun = False  # a response arrived while one ran: read once more after it
        self._warmer: threading.Thread | None = None  # the running candidate warm-up for the gate, if any
        self._warming = False  # a warm-up is in progress (set under _fast before its thread starts)
        self._gate_reader: threading.Thread | None = None  # the turn gate's bounded spend read, if any
        self._gate_reading = False  # that read is running (set under _fast before its thread starts)
        self.refresh_inline = False  # tests: run the refresh in the caller instead of a thread
        self._limit_mem: tuple[int, str] = (0, "free")  # last limit read, for the memory-only timeout path
        self._configured = ""  # the main session's configured model, as its last turn or request named it
        self._conversation = ""  # W-6: the provider of the main conversation's last request (kept in kv)
        self._conversation_unsaved = False
        # models with a listing price, read off the request path by the spend refresh; None = not read (or the
        # last read failed), so no paid model counts as priced under a limit
        self._operator_priced: frozenset[str] | None = None
        self._halt = False  # hard_stop: block the next turn after a slow route let a paid model through
        self._notes: list[tuple[str, dict[str, str]]] = []  # audit records queued by route_timeout
        # H6-D1: api request id -> model the route committed to (None: configured model unchanged), set once
        # the route has claimed its result and before any charge. route_timeout honours it, no second charge.
        self._committed: OrderedDict[str, str | None] = OrderedDict()

    # lifecycle ----------------------------------------------------------------------------------------

    def activate(self, ctx: Any) -> None:
        cfg = dict(ctx.config)
        unknown = set(cfg) - {
            "consumer",
            "providers",
            "max_attempts",
            "cooldown_seconds",
            "hard_stop",
            "subscription_wait_seconds",
        }
        if unknown:
            raise SignalboxError(f"unknown [modules.router] setting(s) {sorted(unknown)}")
        providers = cfg.get("providers", [CONVERSATION])
        if not isinstance(providers, list) or not providers:
            raise SignalboxError("[modules.router] providers must be a non-empty list")
        self.settings = {
            "consumer": _check(_CONSUMER, cfg.get("consumer", "main"), "consumer"),
            "providers": [_check(_PROVIDER, p, "provider") for p in providers],
            "max_attempts": _int_setting(cfg, "max_attempts", 3, 1, 10),
            "cooldown_seconds": _int_setting(cfg, "cooldown_seconds", 60, 5, 86_400),
            "hard_stop": cfg.get("hard_stop", False),
            "subscription_wait_seconds": _int_setting(cfg, "subscription_wait_seconds", 3600, 60, 86_400),
        }
        if not isinstance(self.settings["hard_stop"], bool):
            raise SignalboxError("[modules.router] hard_stop must be true or false")
        state, text, num = ctx.state, "TEXT", "INTEGER"
        state.create_table("rules", [("consumer", text), ("min_tier", text)], primary_key=["consumer"])
        state.create_table("pins", [("consumer", text), ("resource", text)], primary_key=["consumer"])
        state.create_table("cooldowns", [("resource", text), ("until", "REAL"), ("reason", text)],
                           primary_key=["resource"])  # fmt: skip
        state.create_table("spend", [("day", text), ("paid", num)], primary_key=["day"])
        state.create_table("kv", [("key", text), ("value", text)], primary_key=["key"])
        state.create_table(
            "switches",
            [("id", text), ("at", text), ("consumer", text), ("from_id", text), ("to_id", text),
             ("code", text), ("cost_class", text)],
            primary_key=["id"],
        )  # fmt: skip
        state.create_table(
            "decisions",
            [("id", text), ("at", text), ("consumer", text), ("tier", text), ("tokens", num),
             ("chosen", text), ("cost_class", text), ("reason", text)],
            primary_key=["id"],
        )  # fmt: skip
        read_only = {"status", "explain", "results", "readiness", "check", "spend", "strip", "history"}
        params: dict[str, dict[str, type]] = {
            "status": {},
            "explain": {"tokens": int, "tools": bool, "vision": bool, "consumer": str},
            "pin": {"consumer": str, "id": str},
            "auto": {"consumer": str},
            "rule_add": {"consumer": str, "min_tier": str},
            "rule_remove": {"consumer": str},
            "budget": {"paid_requests_per_day": int},
            "cooldown_clear": {"id": str},
            "spend_limit": {"cents_per_day": int, "after": str},
            "spend": {},
            "rules_set": {"quota": bool, "failure": bool},
            "primary_set": {"id": str},
            "keep": {"id": str},
            "back": {},
            "strip": {},
            "history": {"since": int, "until": int},
            "results": {"since": int, "until": int},
            "readiness": {},
            "check": {"action": str, "args": str},
        }
        for name, spec in params.items():
            ctx.register_action(name, getattr(self, name), params=spec, read_only=name in read_only)
        ctx.register_panel("router.status", self.status)
        ctx.hermes_middleware("llm_request", self.route, fallback=self.route_timeout)
        ctx.hermes_hook("api_request_error", self.on_error)
        ctx.hermes_hook("post_api_request", self.on_response)
        ctx.subscribe("meter.exhausted", self.on_exhausted)
        ctx.hermes_gate(self.gate)  # always: it blocks only for hard_stop or a dollar limit (see gate)
        self.ctx = ctx
        self._conversation = self._kv_text("conversation_provider")  # W-6: kept across restarts
        limit, _ = (
            self._limit()
        )  # the stored limit applies from the first request, not after a spend_limit call
        if limit > 0:
            self._kick_refresh()  # the total and the price list are read off the request path
            self._kick_warm()  # and the candidates, so the turn gate has them from the first turn

    def deactivate(self) -> None:
        self.ctx = None
        with self._fast:
            self._known.clear()
            self._resolved.clear()
            self._halt = False
            self._spend_cache = None
            self._refresher = None
            self._refreshing = False
            self._rerun = False
            self._warmer = None
            self._warming = False
            self._limit_mem = (0, "free")
            self._operator_priced = None
            self._spend_ok = True
            self._configured = ""
            self._conversation = ""
        self._decisions = None
        self._switch_rows = None
        self._last.clear()
        self._history_from = None

    def health(self) -> tuple[bool, str]:
        if self.ctx is None:
            return False, "stopped"
        return True, f"routing {self.settings['consumer']} on {', '.join(self._providers())}"

    def readiness(self) -> dict[str, Any]:
        """H6 WP5 (V-11; ADR-0018): can the router do its work now? Running is not working: with nothing to
        choose from, every request goes out unrouted, which on the 1.1 install went unnoticed for days. The
        supervisor raises a "not ok" answer to the Inbox; health stays about the module itself."""
        unchanged = "every request goes out with the model Hermes chose"
        if not self._providers():  # W-6: following the conversation, and none of its requests seen yet
            return {"ok": False, "reason": (
                "the router follows the provider your conversation uses and has not seen a request from it "
                f"yet, so {unchanged}")}  # fmt: skip
        try:
            choosable = any(self._candidates(p, strict=True, probe=True) for p in self._providers())
        except SignalboxError:
            return {"ok": False, "reason": f"the resources module is not running, so {unchanged}"}
        if not choosable:
            providers = ", ".join(self._providers())
            free = "free and self-hosted models need the llm.free grant"
            granted = "" if self.ctx.has("llm.free") else f" that this module may use ({free})"
            return {"ok": False, "reason": (
                f"no model can be chosen for {self.settings['consumer']}: the resource registry offers none "
                f"for {providers}{granted}, so {unchanged}")}  # fmt: skip
        return {"ok": True, "reason": ""}

    # storage helpers ----------------------------------------------------------------------------------

    def _cooling(self) -> dict[str, str]:
        sql = f"SELECT resource, until, reason FROM {self._t('cooldowns')} WHERE until > ?"  # nosec B608
        rows = self._q(sql, (self.clock(),))
        with self._fast:
            self._cool_mem = {r[0]: (float(r[1]), str(r[2])) for r in rows}
        return {r[0]: r[2] for r in rows}

    def _budget(self) -> int:
        rows = self._q(f"SELECT value FROM {self._t('kv')} WHERE key = 'paid_requests_per_day'")  # nosec B608
        return int(rows[0][0]) if rows else 0

    def _spent_today(self) -> int:
        day = _day(self.clock())
        rows = self._q(f"SELECT paid FROM {self._t('spend')} WHERE day = ?", (day,))  # nosec B608
        with self._fast:
            owed = sum(1 for d, _ in self._owed if d == day)
        return (int(rows[0][0]) if rows else 0) + owed

    def _kv(self, key: str) -> str | None:
        rows = self._q(f"SELECT value FROM {self._t('kv')} WHERE key = ?", (key,))  # nosec B608
        return str(rows[0][0]) if rows else None

    def _kv_set(self, key: str, value: str | None) -> None:
        """Store a value; ``None`` removes the key."""
        if value is None:
            self._q(f"DELETE FROM {self._t('kv')} WHERE key = ?", (key,))  # nosec B608
        else:
            self._q(f"INSERT OR REPLACE INTO {self._t('kv')} VALUES (?, ?)", (key, value))  # nosec B608

    def _limit(self) -> tuple[int, str]:
        """(cents per day, what happens after the limit); 0 cents means no dollar limit, and the old
        paid rules decide. Only ``spend_limit`` writes these, after checking them."""
        cents, after = self._kv("cents_per_day"), self._kv("after")
        try:
            value = int(cents) if cents else 0
        except ValueError:
            value = 0
        found = (value if 0 <= value <= MAX_CENTS_PER_DAY else 0), (after if after in AFTER_LIMIT else "free")
        self._limit_mem = found  # for route_timeout, which reads no state
        return found

    def _switch(self, name: str) -> bool:
        return self._kv(f"rule_{name}") != "0"  # both rules are on unless the operator switched one off

    def _price_map(self) -> dict[str, dict[str, float]]:
        """Operator or catalogue price of every listed model, USD per million tokens. A 0 / 0 price is not a
        known price for a paid model."""
        out: dict[str, dict[str, float]] = {}
        for row in self.ctx.call("resources", "listed", {})["models"]:
            price = row.get("price")
            if isinstance(price, dict) and (price.get("input") or price.get("output")):
                out[str(row["id"])] = {"input": float(price["input"]), "output": float(price["output"])}
        return out

    def _cost_class(self, rid: str) -> str:
        """The registry's effective cost class; a model it does not know counts as paid."""
        try:
            return str(self.ctx.call("resources", "show", {"id": rid}).get("cost_class", "paid"))
        except SignalboxError:
            return "paid"

    def _compute_spend(self) -> tuple[int, int] | None:
        """(cents spent today on paid models, responses with no price anywhere), or ``None`` when it cannot be
        known: the meter or the registry is not running, or what they answered is incomplete. Paid is every
        resource the registry does not call free, self-hosted or subscribed, an unknown model included. Only
        rows that cost something or have unpriced responses are classified. Never call this on the request
        path: it reads the meter and the registry."""
        try:
            usage = self.ctx.call("meter", "usage", {"day": _day(self.clock())})
            rows = list(usage["models"])
            if len(rows) >= 1000:  # the meter shows 1000 rows at most: a longer day is not fully seen
                return None
            costly = [r for r in rows if float(r["cost_usd"]) > 0 or int(r["unpriced"]) > 0]
            try:
                prices = self._price_map()  # also proves the registry answers
            except (SignalboxError, KeyError, TypeError, ValueError):
                with self._fast:
                    self._operator_priced = None  # unknown: no paid model counts as priced
                raise
            with self._fast:
                self._operator_priced = frozenset(prices)
            micro, unpriced = 0, 0
            for row in costly:
                rid = f"{row['provider']}/{row['model']}"
                if self._cost_class(rid) in _NOT_PAID:
                    continue
                cost = round(float(row["cost_usd"]) * 1_000_000)  # micro-USD
                if int(row["unpriced"]) > 0:  # responses models.dev has no price for: use the listing price
                    price = prices.get(rid)
                    if price is None:
                        unpriced += int(row["unpriced"])
                    else:
                        tokens_in = row["input_tokens"] + row["cache_read_tokens"] + row["cache_write_tokens"]
                        cost = max(
                            cost, round(tokens_in * price["input"] + row["output_tokens"] * price["output"])
                        )
                micro += cost
        except (SignalboxError, KeyError, TypeError, ValueError):
            return None
        return round(micro / 10_000), unpriced

    def _refresh_spend(self) -> tuple[int, int] | None:
        """Read today's total and keep it (a failed read is kept too, as "unknown", for a few seconds)."""
        if self.ctx is None:
            return None
        now = self.clock()
        try:
            found = self._compute_spend()
            failure = "unreadable" if found is None else ""
        except Exception as exc:  # a failed read must back off like any other, never kill the refresh thread
            found, failure = None, type(exc).__name__
        with self._fast:
            changed = (found is not None) != self._spend_ok
            self._spend_ok = found is not None
        if changed:  # logged on the change only: a meter that stays down is not logged every few seconds
            with contextlib.suppress(Exception):  # no secrets: the error's type only
                if found is None:
                    self.ctx.log("router", "spend_read_failed", error=failure)
                else:
                    self.ctx.log("router", "spend_read_recovered")
        entry = (now, None, 0) if found is None else (now, found[0], found[1])
        with self._fast:
            self._spend_cache = entry
        return found

    def _kick_refresh(self, settle: float = 0.0, again: bool = False) -> None:
        """Start a spend refresh off the request path (one at a time, tracked by a flag set under the lock
        before the thread starts). Never waits for it. ``settle``: wait this long first. ``again``: if one is
        already running, read once more after it (a response arrived that it may have missed)."""
        with self._fast:
            if self._refreshing:
                self._rerun = self._rerun or again
                return
            self._refreshing = True
            self._rerun = False
            inline = self.refresh_inline
            thread = None
            if not inline:
                thread = threading.Thread(
                    target=self._refresh_quietly, args=(settle,), name="router-spend", daemon=True
                )
                self._refresher = thread
        if thread is None:
            try:
                self._refresh_spend()
            finally:
                with self._fast:
                    self._refreshing = False
            return
        try:
            thread.start()
        except RuntimeError:  # no thread could be started: stay "unknown", the next request tries again
            with self._fast:
                self._refreshing = False

    def _refresh_quietly(self, settle: float = 0.0) -> None:
        try:
            while True:
                if settle > 0:
                    time.sleep(settle)
                with contextlib.suppress(Exception):  # stays "unknown"; the next request tries again
                    self._refresh_spend()
                with self._fast:
                    if not self._rerun:
                        self._refreshing = False
                        return
                    self._rerun = False
        finally:
            with self._fast:
                self._refreshing = False

    def _cached_spend(self) -> tuple[tuple[int, int] | None, bool, bool]:
        """(usable total or None, a failure is still inside its back-off, the total is due for renewal). Reads
        the cache only: no I/O, no thread."""
        now = self.clock()
        with self._fast:
            cached = self._spend_cache
        if cached is None:
            return None, False, True
        age = now - cached[0]
        if cached[1] is None:
            fresh = 0 <= age < SPEND_FAILURE_SECONDS
            return None, fresh, not fresh
        if not 0 <= age < SPEND_CACHE_SECONDS:
            return None, False, True
        return (cached[1], cached[2]), False, age >= SPEND_SOFT_SECONDS

    def _cents_today(self) -> tuple[int, int] | None:
        """Today's total from the cache only; ``None`` (unknown) when it is missing, stale or failed. Safe on
        the request path: a missing or old total starts a refresh in the background and answers "unknown"."""
        usable, _, due = self._cached_spend()
        if due:
            self._kick_refresh()  # also renewed before it expires, so paid use is not interrupted
        return usable

    def _paid_ok(self, consumer: str, tier: str) -> bool:
        if not self.ctx.has("llm.paid"):
            return False
        limit, _ = self._limit()
        if limit > 0:  # a dollar limit replaces the tier rule; the request budget still counts when set
            today = self._cents_today()
            if today is None or today[0] >= limit:
                return False  # spend unknown: no paid
            budget = self._budget()
            return budget == 0 or self._spent_today() < budget
        rule = self._q(f"SELECT min_tier FROM {self._t('rules')} WHERE consumer = ?", (consumer,))  # nosec B608
        if not rule or TIERS.index(tier) < TIERS.index(rule[0][0]):
            return False
        return self._spent_today() < self._budget()

    def _candidates(
        self,
        provider: str,
        consumer: str | None = None,
        strict: bool = False,
        fresh: bool = False,
        probe: bool = False,
    ) -> list[Candidate]:
        """``probe`` (readiness): ask the registry and remember nothing, so asking never changes routing."""
        key = consumer or self.settings["consumer"]
        now = self.clock()
        with self._fast:
            cached = self._resolved.get(key)
        reuse = (
            not (strict or fresh) and cached is not None and 0 <= now - cached[0] < self.RESOLVE_TTL_SECONDS
        )
        if reuse and cached is not None:
            resources = cached[1]  # H1 C-14: one resolve serves every request for a few seconds
        else:
            try:
                resolved = self.ctx.call("resources", "resolve", {"consumer": key})
            except SignalboxError:
                if strict:
                    raise
                return []  # registry not running: pass requests through unchanged
            resources = list(resolved.get("resources", []))
            if not probe:
                with self._fast:
                    self._resolved[key] = (now, resources)
        with self._fast:
            priced = (
                self._operator_priced
            )  # read off the request path; None = not read yet: nothing is priced
        found = candidates_from(
            resources, provider, priced or frozenset()
        )  # grants are applied on every call, never cached
        if not self.ctx.has("llm.free"):  # free and self-hosted resources need the llm.free grant
            found = [c for c in found if c.cost_class == "paid"]
        if probe:
            return found
        with self._fast:  # remembered for route_timeout (ADR-0013); every resolve replaces it
            self._known[(provider, key)] = (self.clock(), tuple(found))
        return found

    def _effective_cooling(self, provider: str, candidates: list[Candidate]) -> dict[str, str]:
        """Cooling resource ids, with quota scopes (``all``, ``provider:<id>``) applied to every candidate."""
        cooling = self._cooling()
        scope = "all" if "all" in cooling else f"provider:{provider}"
        if scope in cooling:
            cooling.update({c.id: cooling[scope] for c in candidates})
        return cooling

    def _record(self, need: Need, chosen: Candidate | None, reason: str, consumer: str | None = None) -> None:
        t = self._t("decisions")
        now = self.clock()
        at = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._seq += 1  # orders decisions made within the same millisecond
        key = f"{int(now * 1000):014d}{self._seq % 1_000_000:06d}{_random.token_hex(3)}"
        who = consumer or self.settings["consumer"]
        chosen_id, cost = (chosen.id, chosen.cost_class) if chosen else ("", "")
        before = self._previous_choice(who) if chosen is not None else ""  # read before this row is written
        row = (key, at, who, need.tier, need.tokens, chosen_id, cost, reason)
        self._q(f"INSERT INTO {t} VALUES (?, ?, ?, ?, ?, ?, ?, ?)", row)  # nosec B608
        if chosen is not None:
            self._note_choice(who, before, chosen, need, key, at, reason)
        # H1 C-14: count once, then keep a running estimate; prune in one statement when PRUNE_SLACK over.
        # Other processes may add rows too, so a prune recounts.
        if self._decisions is None:
            self._decisions = int(self._q(f"SELECT count(*) FROM {t}")[0][0])  # nosec B608
        else:
            self._decisions += 1
        if self._decisions > KEEP_DECISIONS + PRUNE_SLACK:
            count = int(self._q(f"SELECT count(*) FROM {t}")[0][0])  # nosec B608
            if count > KEEP_DECISIONS:
                self._q(
                    f"DELETE FROM {t} WHERE id IN (SELECT id FROM {t} ORDER BY id LIMIT ?)",  # nosec B608
                    (count - KEEP_DECISIONS,),
                )
            self._decisions = min(count, KEEP_DECISIONS)

    def _previous_choice(self, consumer: str) -> str:
        """The model this consumer was last given ('' when it never was), a one-request detour not counted.
        Remembered in memory; after a restart read once from the decision log, which keeps the newest
        choices."""
        found = self._last.get(consumer)
        if found is None:
            rows = self._q(
                f"SELECT chosen, reason FROM {self._t('decisions')} "  # nosec B608
                "WHERE consumer = ? AND chosen != '' ORDER BY id DESC LIMIT 50",
                (consumer,),
            )
            found = next((str(r[0]) for r in rows if not _detour(str(r[1]))), "")
        return found

    def _note_choice(
        self, consumer: str, before: str, chosen: Candidate, need: Need, key: str, at: str, reason: str = ""
    ) -> None:
        """Keep the switch log: a row only when this consumer's model differs from the one it had before. The
        log is separate from the decisions, which are pruned within minutes of busy use. A one-request detour
        (the pinned model could not take this request) is no switch: neither it nor the way back is logged,
        and the model it had before stays its previous one (final review F1)."""
        if self._history_from is None:
            stored = self._kv("history_from")
            if stored is None:
                stored = at
                self._kv_set("history_from", stored)
            self._history_from = stored
        if _detour(reason):
            return
        if len(self._last) >= 200 and consumer not in self._last:
            self._last.clear()  # bounded; the next choice reads its previous one from the decision log
        self._last[consumer] = chosen.id
        if not before or before == chosen.id:
            return
        code = ""
        if consumer == self.settings["consumer"]:  # the primary belongs to the routed consumer only
            code = self._why(self._kv("primary") or "", chosen.id, need.tier, reason)[0]
        t = self._t("switches")
        row = (key, at, consumer, before, chosen.id, code, chosen.cost_class)
        self._q(f"INSERT INTO {t} VALUES (?, ?, ?, ?, ?, ?, ?)", row)  # nosec B608
        if self._switch_rows is None:
            self._switch_rows = int(self._q(f"SELECT count(*) FROM {t}")[0][0])  # nosec B608
        else:
            self._switch_rows += 1
        if self._switch_rows > KEEP_SWITCHES:
            excess = self._switch_rows - KEEP_SWITCHES
            self._q(f"DELETE FROM {t} WHERE id IN (SELECT id FROM {t} ORDER BY id LIMIT ?)", (excess,))  # nosec B608
            self._switch_rows = KEEP_SWITCHES

    def _why(self, primary: str, current: str, tier: str = "T1", reason: str = "") -> tuple[str, str]:
        """(strip code, end of its cause or "") for ``current`` against the primary. The order:
        no primary; the primary in use; the model the operator kept; a quota; a subscription's reached limit;
        a failure; paid not allowed; then what the decision's ``reason`` says: the primary could not take that
        request (``not_suited``), or it was cooling down or the turn ran out of attempts (``failing``). Else
        ``other``: nothing known explains it."""
        if not primary:
            return "no_primary", ""
        if current == primary:
            return "in_use", ""
        if current and self._kv("kept") == current:
            return "kept", ""
        scopes = (primary, f"provider:{primary.split('/', 1)[0]}", "all")
        marks = ", ".join("?" for _ in scopes)
        rows = self._q(
            f"SELECT until, reason FROM {self._t('cooldowns')} "  # nosec B608
            f"WHERE resource IN ({marks}) AND until > ?",
            (*scopes, self.clock()),
        )
        if rows:

            def order(row: tuple[Any, ...]) -> tuple[int, float]:
                reason = str(row[1])
                kind = 0 if reason.startswith("quota") else 1 if reason == "limit reached" else 2
                return kind, -float(row[0])

            until, reason = min(rows, key=order)
            stamp = datetime.fromtimestamp(float(until), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            if str(reason).startswith("quota"):
                return "quota", stamp
            return ("limit_reached" if reason == "limit reached" else "failing"), stamp
        found = next((c for c in self._candidates(primary.split("/", 1)[0]) if c.id == primary), None)
        routed = self.settings["consumer"]
        if found is not None and found.cost_class == "paid" and not self._paid_ok(routed, tier):
            return "paid_not_allowed", ""
        note = _PIN_NOTE.search(reason)
        if not current:  # W-29: the rest may be over by now; the decision still says why the primary was out
            cooled = note is not None and note.group(1) == primary and note.group(2) == "cooling down"
            return ("failing" if cooled else "in_use"), ""
        if note is not None and note.group(1) == primary:
            if note.group(2) in _NOT_SUITED:
                return "not_suited", ""
            if note.group(2) == "cooling down":
                return "failing", ""
        if reason.startswith("attempts exhausted"):
            return "failing", ""
        return "other", ""

    def _write_spend(self, day: str) -> None:
        spend = self._t("spend")
        sql = (f"INSERT INTO {spend} VALUES (?, 1) "  # nosec B608
               "ON CONFLICT(day) DO UPDATE SET paid = paid + 1")  # fmt: skip
        self._q(sql, (day,))

    def _charge_paid(self, need: Need, chosen: Candidate) -> None:
        """Count one paid request exactly once (H6-D1). If the spend write fails, the charge is queued
        and written by the next ``_settle``; if only the audit write after it fails, the audit record is
        queued instead."""
        day = _day(self.clock())
        try:
            self._write_spend(day)
        except SignalboxError:
            with self._fast:
                self._owed = [*self._owed, (day, chosen.id)][-_MAX_OWED:]
            raise
        detail = {"consumer": self.settings["consumer"], "tier": need.tier, "resource": chosen.id}
        try:
            self.ctx.audit("paid_decision", **detail)
        except SignalboxError:
            self._note(
                "paid_decision", **detail
            )  # the request is counted; its record follows with the next route
        if self._limit_mem[0] > 0:
            self._kick_refresh()  # the paid request may have used up the limit: read the total again

    def _settle(self) -> None:
        """Write what ``route_timeout`` left behind (ADR-0013), under ``_lock``: its audit records, owed paid
        pass-throughs, and configured models sent while nothing was known about them (charged now if the
        registry says paid). Runs before every routing decision, so the budget always includes them. What
        cannot be written now stays queued (bounded) for the next call."""
        with self._fast:
            notes, self._notes = self._notes, []
            owed, self._owed = self._owed, []
            unsettled, self._unsettled = self._unsettled, []
        charges = bool(owed or unsettled)
        try:
            # registry or store unavailable: retried on the next call; the budget still counts ``_owed``
            with contextlib.suppress(SignalboxError):
                while notes:
                    self.ctx.audit(notes[0][0], **notes[0][1])
                    notes.pop(0)
                while unsettled:
                    provider, consumer, model = unsettled[0]
                    found = self._candidates(provider, consumer, strict=True)
                    current = next((c for c in found if c.model == model), None)
                    if current is not None and current.cost_class == "paid":
                        owed.append((_day(self.clock()), current.id))
                        self.ctx.audit("timeout_charged", consumer=consumer, resource=current.id[:200])
                    unsettled.pop(0)
                while owed:
                    self._write_spend(owed[0][0])
                    owed.pop(0)
        finally:
            if charges and self._limit_mem[0] > 0:
                self._kick_refresh()  # pass-through charges were just written: read the total again
            with self._fast:
                self._notes = (notes + self._notes)[-_MAX_OWED:]
                self._owed = (owed + self._owed)[-_MAX_OWED:]
                self._unsettled = (unsettled + self._unsettled)[-_MAX_OWED:]

    # Hermes callbacks ---------------------------------------------------------------------------------

    def choose(
        self, need: Need, provider: str, consumer: str | None = None, free_only: bool = False
    ) -> tuple[Candidate | None, str, dict[str, str]]:
        chosen, reason, skipped, _ = self._choose(need, provider, consumer, free_only)
        return chosen, reason, skipped

    def _choose(
        self, need: Need, provider: str, consumer: str | None = None, free_only: bool = False
    ) -> tuple[Candidate | None, str, dict[str, str], str]:
        """``choose``, plus why a pinned model was passed over ("pinned <id> <why>", or "")."""
        consumer = consumer or self.settings["consumer"]
        candidates = self._candidates(provider, consumer)
        cooling = self._effective_cooling(provider, candidates)
        paid_ok = not free_only and self._paid_ok(consumer, need.tier)
        priced_only = self._limit()[0] > 0  # under a dollar limit a paid model must have a known price
        pin = self._q(f"SELECT resource FROM {self._t('pins')} WHERE consumer = ?", (consumer,))  # nosec B608
        passed_over = ""
        if pin:
            pinned = next((c for c in candidates if c.id == pin[0][0]), None)
            held = cooling
            if not self._switch("quota"):  # rule 1 off: a quota or limit cool-down does not move the primary
                held = {k: v for k, v in cooling.items() if not _is_quota_wait(v)}
            if pinned is None:
                passed_over = f"pinned {pin[0][0]} not reachable"
            else:
                why = unfit(pinned, need, cooling=held, paid_ok=paid_ok, priced_only=priced_only)
                if why is None:
                    return pinned, "pinned", {}, ""  # pins obey paid gating too
                passed_over = f"pinned {pinned.id} {why}"
        usable, skipped = rank(candidates, need, cooling=cooling, paid_ok=paid_ok, priced_only=priced_only)
        if not usable:
            return None, "no candidate", skipped, passed_over
        why = "free first" if usable[0].cost_class != "paid" else "paid rule"
        return usable[0], why, skipped, passed_over

    def route(self, request: dict[str, Any], context: dict[str, Any]) -> dict[str, Any] | None:
        provider = context.get("provider")
        if self.ctx is None:
            return None
        # ADR-0007 (M7 review): a subagent routed by a worker role is routed within that role's consumer, with
        # the same paid rules, budget charge, quotas and failover as the main session.
        consumer = str(context.get("delegated_consumer") or "") or None
        free_only = bool(context.get("delegated_free_only"))
        if consumer is None:
            # W-16: remembered before the provider test, so a limit's check can warn about this model even
            # when the router does not act on its provider
            self._remember_configured(str(request.get("model") or ""))
            self._remember_conversation(str(provider or ""))
        if provider not in self._providers():
            return None
        claim = context.get("claim")
        request_id = str(context.get("api_request_id") or "")
        with self._lock:  # choice and paid-budget charge are one step (concurrent Hermes requests)
            try:
                with self.ctx.state.deadline(HOT_PATH_WAIT) as limit:  # ADR-0013: below the bridge deadline
                    self._settle()
                    self._save_conversation()
                    chosen, need, reason = self._decide(
                        request, str(provider), str(context.get("turn_id") or ""), consumer, free_only
                    )
                    paying = chosen if chosen is not None and chosen.cost_class == "paid" else None
                    if chosen is None:
                        # The configured model goes out unchanged. If it is a known paid resource, count it:
                        # the budget shows real paid use even when nothing free could take it (R1 review).
                        current = next((c for c in self._candidates(str(provider), consumer)
                                        if c.model == request.get("model")), None)  # fmt: skip
                        if current is None and consumer:  # H1 C-7: unregistered persona model, counted
                            current = _unregistered(str(provider), str(request.get("model") or ""))
                        if current is not None and current.cost_class == "paid":
                            paying = current
                    # ADR-0013: commit only while the bridge still waits for this answer. Too late, the
                    # request already went out as route_timeout decided: never charge or record this choice.
                    claimed = claim() if callable(claim) else True
                    on_time = claimed and not limit.expired()
                    if on_time:
                        # H6-D1: committed before any side effect. If this call still ends after the bridge's
                        # second deadline, route_timeout sends this choice and charges nothing itself.
                        self._commit(request_id, chosen)
                    if on_time and paying is not None:
                        self._charge_paid(need, paying)  # H6-D1: counts once even when a write fails
            except SignalboxError:
                if callable(claim) and not claim():
                    self._settle()  # the bridge gave up already: settle what route_timeout left behind
                raise
            if not on_time:
                if claimed:  # the bridge still waits: fail now, so it uses route_timeout at once
                    raise SignalboxError("route exceeded its state wait budget")
                self._settle()  # off the hot path now: write what route_timeout left behind
                return None
        if chosen is None:
            return None
        self._remember_sent(str(context.get("api_request_id") or ""), chosen.id)
        if chosen.model == request.get("model"):
            return None
        self.ctx.log("router", "route", tier=need.tier, chosen=chosen.id, reason=reason)
        return {**request, "model": chosen.model}

    def _remember_sent(self, request_id: str, resource: str) -> None:
        with self._fast:
            self._sent[request_id] = resource
            while len(self._sent) > _TURNS:
                self._sent.popitem(last=False)

    def _commit(self, request_id: str, chosen: Candidate | None) -> None:
        """H6-D1: record what a claimed route will send, before it charges anything (bounded, memory only)."""
        if not request_id:
            return  # no id to match a later timeout against: route_timeout keeps its ADR-0013 behaviour
        with self._fast:
            self._committed[request_id] = chosen.model if chosen is not None else None
            while len(self._committed) > _TURNS:
                self._committed.popitem(last=False)

    def route_timeout(self, request: dict[str, Any], context: dict[str, Any]) -> dict[str, Any] | None:
        """Bridge fallback when ``route`` missed its deadline or failed (ADR-0013). Memory only: no state
        store, no audit write (both may be what is slow); its records are written by the next ``_settle``.

        1. The configured model is a known paid resource and a free candidate is remembered for this
           consumer: send that (``timeout_fallback``).
        2. Otherwise the configured model goes out. A known paid one is charged as paid pass-through
           (``timeout_passthrough``); with ``hard_stop`` the next turn is also blocked. A model the router
           knew nothing about is settled by the next route: charged then if the registry says paid.
        """
        provider = context.get("provider")
        if self.ctx is None or provider not in self._providers():
            return None
        provider = str(provider)
        consumer = str(context.get("delegated_consumer") or "") or self.settings["consumer"]
        model = str(request.get("model") or "")
        request_id = str(context.get("api_request_id") or "")
        with self._fast:
            committed = request_id in self._committed
            chosen_model = self._committed.pop(request_id, None)
        if committed:
            # H6-D1: the route claimed this request and charges it itself; it only finished after the bridge's
            # second deadline. Send what it chose and charge nothing here, or the request is counted twice.
            self._note(
                "timeout_committed", consumer=consumer, resource=f"{provider}/{chosen_model or model}"[:200]
            )
            if chosen_model is None or chosen_model == model:
                return None
            return {**request, "model": chosen_model}
        now = self.clock()
        with self._fast:
            entry = self._known.get((provider, consumer))
            known = entry[1] if entry is not None and now - entry[0] <= KNOWN_SECONDS else None
            cooling = {k for k, (until, _) in self._cool_mem.items() if until > now}
        current = next((c for c in known or () if c.model == model), None)
        if current is None and known is not None and context.get("delegated_consumer"):
            current = _unregistered(provider, model)  # H1 C-7, same rule on the timeout path
        if known is None or current is None or current.cost_class != "paid":
            # Nothing known: settled by the next route. Free, self-hosted or unregistered: nothing to charge
            # (unregistered models are never blocked, M6 review).
            with self._fast:
                if known is None:
                    self._unsettled = [*self._unsettled, (provider, consumer, model)][-_MAX_OWED:]
            unknown = known is None
            if unknown and self._spend_not_below_limit():
                with self._fast:
                    self._halt = True  # the model may be paid and the limit is reached or unknown
            self._note("timeout_passthrough", consumer=consumer, resource=f"{provider}/{model}"[:200],
                       known="no" if unknown else "yes", charged="later" if unknown else "no")  # fmt: skip
            return None
        usable: list[Candidate] = []
        if "all" not in cooling and f"provider:{provider}" not in cooling:
            usable = [
                c for c in known if c.cost_class != "paid" and c.state == "auto" and c.id not in cooling
            ]
        need = need_for(request)
        fit = [c for c in usable if unfit(c, need, cooling={}, paid_ok=False) is None]
        if fit or usable:
            fallback = (fit or usable)[0]
            self._remember_sent(str(context.get("api_request_id") or ""), fallback.id)
            self._note("timeout_fallback", consumer=consumer, configured=current.id[:200],
                       resource=fallback.id[:200])  # fmt: skip
            return {**request, "model": fallback.model}
        halt = bool(self.settings["hard_stop"]) or self._spend_not_below_limit(or_ask=True)
        with self._fast:
            self._owed = [*self._owed, (_day(now), current.id)][-_MAX_OWED:]
            self._halt = self._halt or halt
        self._note("timeout_passthrough", consumer=consumer, resource=current.id[:200], known="yes",
                   charged="yes", hard_stop="next turn" if halt else "off")  # fmt: skip
        return None

    def _spend_not_below_limit(self, or_ask: bool = False) -> bool:
        """Memory only (route_timeout reads no state): a dollar limit is set and today's total is reached or
        unknown. ``or_ask``: also true for an "ask" limit, whatever the total."""
        limit, after = self._limit_mem
        if limit <= 0:
            return False
        if or_ask and after == "ask":
            return True
        usable, _, _ = self._cached_spend()
        return usable is None or usable[0] >= limit

    def _note(self, event: str, **detail: str) -> None:
        """Queue an audit record for ``_settle`` (route_timeout must not wait on the audit log)."""
        with self._fast:
            self._notes = [*self._notes, (event, detail)][-_MAX_OWED:]

    def _decide(
        self,
        request: dict[str, Any],
        provider: str,
        turn: str,
        consumer: str | None = None,
        free_only: bool = False,
    ) -> tuple[Candidate | None, Need, str]:
        need = need_for(request)
        exhausted = self._failures.get(turn, 0) >= self.settings["max_attempts"]
        passed_over = ""
        if exhausted:
            chosen, reason = None, "attempts exhausted"
        else:
            chosen, reason, _, passed_over = self._choose(need, provider, consumer, free_only)
        if passed_over:
            reason = f"{reason}; {passed_over}"  # the strip and the switch log read why (final review F1)
        if chosen is None:
            # After repeated failures stay free-first (R1 review): a paid configured model that is allowed
            # must not take over while a free resource is still available.
            chosen, reason = self._guard_paid_default(
                request, need, provider, reason, consumer, free_only or exhausted
            )
        self._record(need, chosen, reason, consumer)
        return chosen, need, reason

    def _guard_paid_default(
        self,
        request: dict[str, Any],
        need: Need,
        provider: str,
        reason: str,
        consumer: str | None = None,
        free_only: bool = False,
    ) -> tuple[Candidate | None, str]:
        """Nothing fits, so Hermes's configured model would go out unchanged. If that model is a paid resource
        while paid is not allowed, or its quota scope is exhausted, use any free or self-hosted ``auto``
        resource that is not cooling down instead (size and tag checks ignored). Middleware cannot refuse a
        request, so if there is no such resource the configured model is passed through and that is audited
        once per resource and day (``paid_passthrough`` / ``quota_passthrough``)."""
        fallback, why, rid = self._guard_eval(
            str(request.get("model") or ""), need, provider, consumer, free_only
        )
        if not why:
            return None, reason
        if fallback is not None:
            return fallback, f"{reason}; {why}"
        quota_hit = why == "quota exhausted"
        event = "quota_passthrough" if quota_hit else "paid_passthrough"
        day = _day(self.clock())
        if self._warned.get(f"{event}:{rid}") != day:
            self._warned[f"{event}:{rid}"] = day
            self.ctx.audit(event, consumer=consumer or self.settings["consumer"], resource=rid[:200])
        return None, f"{reason}; {why}, passed through"

    def _guard_eval(
        self, model: str, need: Need, provider: str, consumer: str | None = None, free_only: bool = False
    ) -> tuple[Candidate | None, str, str]:
        """(fallback, why, resource id) for the configured ``model``: ``why`` is empty when it may go out."""
        candidates = self._candidates(provider, consumer)
        if consumer and not any(c.model == model for c in candidates):
            # a delegated child's model may be outside its role's pool (a persona's own model): judge it, and
            # find a free fallback, with the main registry view too, so a paid model is still recognised
            seen = {c.id for c in candidates}
            candidates = [*candidates, *(c for c in self._candidates(provider) if c.id not in seen)]
        cooling = self._effective_cooling(provider, candidates)
        current = next((c for c in candidates if c.model == model), None)
        if current is None and (consumer or self._limit()[0] > 0):
            # H1 C-7: a delegated child's unknown model counts as paid; under a dollar limit the main
            # session's too (security review H-1: unpriced, so never used, and the turn gate relies on it)
            current = _unregistered(provider, model)
        rid = current.id if current else f"{provider}/{model}"
        raw = self._cooling()
        quota_hit = any(k in raw and raw[k].startswith("quota") for k in ("all", f"provider:{provider}", rid))
        unpriced = self._limit()[0] > 0 and current is not None and not current.priced
        paid_blocked = (
            current is not None
            and current.cost_class == "paid"
            and (free_only or unpriced or not self._paid_ok(consumer or self.settings["consumer"], need.tier))
        )
        if not (paid_blocked or quota_hit):
            return None, "", rid
        why = "quota exhausted" if quota_hit else "configured model is paid"
        fallback = next((c for c in candidates if c.cost_class != "paid" and c.state == "auto"
                         and c.id not in cooling), None)  # fmt: skip
        return fallback, why, rid

    def gate(self, meta: dict[str, Any]) -> str | None:
        """Turn gate (ADR-0006), registered always. A gate answers with a code; the bridge writes the
        sentence. The limit's own wording goes into the audit record.

        In this order:

        1. A slow route let a paid model through (ADR-0013): ``route_timeout``, for the next turn of any kind
           without a dollar limit, for the next main turn under one.
        2. ``hard_stop``: ``quota_exhausted`` or ``paid_model_not_allowed`` (``_hard_stop``).
        3. With no dollar limit, or for a subagent's turn (its requests are refused paid instead), nothing
           else blocks.
        4. Under a limit, for a main turn, with ``risk`` what the configured model would go out as when
           routing cannot keep it off paid (``_may_go_paid``: none, priced or unpriced) and today's total
           (below, reached or unknown):

           ============================  =========  ======================  ======================
           risk                          below      reached                 unknown
           ============================  =========  ======================  ======================
           none (free, or free spare)    -          ``ask``: limit reached  -
           priced paid                   -          ``paid_limit_reached``  ``paid_spend_unknown``
           unpriced paid / unregistered  price (*)  ``paid_limit_reached``  ``model_price_unknown``
           ============================  =========  ======================  ======================

           (*) ``model_price_unknown`` (security re-check N-1: its spend is never counted). Only a free,
           self-hosted or subscribed model counts as somewhere to go: a priced paid model the turn might move
           to does not, because routing's fallback for a configured model that may not go out considers
           non-paid models only; whenever the priced model is not chosen (it failed, the request does not fit
           it, the turn ran out of attempts) the configured model would go out uncounted.
           ``after`` matters only in the first row: ``ask`` also blocks a reached limit when routing keeps the
           turn free. An unknown total under ``ask`` with the turn kept free does not block.
        """
        if self.ctx is None:
            return None
        main_turn = not meta.get("parent_session_id")
        limit, after = self._limit()
        # ADR-0013: without a dollar limit any next turn is blocked, as before. Under a limit a subagent's
        # turn leaves the block set for the next main turn.
        with self._fast:
            halt = self._halt and (main_turn or limit <= 0)
            if halt:
                self._halt = False
        if halt:  # ADR-0013: a slow route let a paid model through without a free fallback
            self.ctx.audit("hard_stop", consumer=self.settings["consumer"], reason="route timeout")
            return "route_timeout"
        if self.settings["hard_stop"]:
            code = self._hard_stop(meta)
            if code is not None:
                return code
        model = str(meta.get("model") or "")
        if main_turn:
            self._remember_configured(model)  # W-16: also with no limit, so turning one on can warn first
        if limit <= 0 or not main_turn:  # a subagent's turn is not blocked (its requests are refused paid)
            return None
        # Security review H-1 and N-1: middleware cannot refuse a request, so a main turn that routing could
        # not keep off paid is stopped here (any ``after``).
        today, failed, _ = self._cached_spend()
        risk = self._may_go_paid(model)
        if after != "ask" and risk is None:
            return None  # routing keeps this turn off paid: the total does not matter
        if today is None and not failed:
            # one read at the turn start (a request may not wait), never repeated inside the failure back-off,
            # bounded by its own deadline (N-2); a failed or late read leaves it unknown
            today = self._read_spend_bounded()
        reached = today is not None and today[0] >= limit
        if reached and (after == "ask" or risk is not None):
            return self._stop(PAID_LIMIT_CODE, "paid limit reached",
                              "" if risk is None else "nothing free to stay on")  # fmt: skip
        if risk == "unpriced":
            return self._stop(MODEL_PRICE_CODE, "model price unknown", "unpriced model, nothing free")
        if risk is not None and today is None:
            return self._stop(SPEND_UNKNOWN_CODE, "paid spend unknown", "nothing free to stay on")
        return None

    def _stop(self, code: str, reason: str, detail: str) -> str:
        """Audit a turn the limit stops (with the limit's own wording) and answer its code."""
        extra = {"detail": detail} if detail else {}
        message = {PAID_LIMIT_CODE: PAID_LIMIT_MESSAGE, MODEL_PRICE_CODE: MODEL_PRICE_MESSAGE,
                   SPEND_UNKNOWN_CODE: SPEND_UNKNOWN_MESSAGE}[code]  # fmt: skip
        who = self.settings["consumer"]
        self.ctx.audit("hard_stop", consumer=who, reason=reason, message=message, **extra)
        return code

    def _providers(self) -> list[str]:
        """The providers the router acts on: the setting, where ``conversation`` stands for the provider of
        the main conversation's last request (left out until one is seen)."""
        out: list[str] = []
        for p in self.settings.get("providers") or []:  # not .get(key, default): that names a setting default
            name = self._conversation if p == CONVERSATION else p
            if name and name not in out:
                out.append(name)
        return out

    def _remember_conversation(self, provider: str) -> None:
        """W-6: the main conversation's provider, kept in memory and in kv (written only when it changes)."""
        if not provider or not _PROVIDER.match(provider) or provider == self._conversation:
            return
        with self._fast:
            self._conversation = provider
            self._conversation_unsaved = True  # written by the next route inside its own store deadline

    def _save_conversation(self) -> None:
        """Write a changed conversation provider to kv. Runs inside ``route``'s store deadline (H1 C-1: the
        request path never waits on the store twice); a failed write is tried again by the next request."""
        with self._fast:
            if not self._conversation_unsaved:
                return
            provider, self._conversation_unsaved = self._conversation, False
        try:
            self._q(f"INSERT OR REPLACE INTO {self._t('kv')} VALUES (?, ?)",  # nosec B608
                    ("conversation_provider", provider))  # fmt: skip
        except Exception:
            with self._fast:
                self._conversation_unsaved = True
            raise

    def _kv_text(self, key: str) -> str:
        rows = self._q(f"SELECT value FROM {self._t('kv')} WHERE key = ?", (key,))  # nosec B608
        value = str(rows[0][0]) if rows else ""
        return value if _PROVIDER.match(value) else ""

    def _remember_configured(self, model: str) -> None:
        """The main session's configured model, as the last main turn or request named it (memory only), so
        ``spend`` can say whether it has a known price."""
        if model:
            with self._fast:
                self._configured = model[:200]

    def _read_spend_bounded(self) -> tuple[int, int] | None:
        """Security re-check N-2: today's total read for the turn gate, within ``GATE_READ_SECONDS``. The read
        runs on its own thread under a store deadline of the same length; the gate waits for it no longer. A
        read that is still running counts as unknown (it finishes later and fills the cache). Single-flight
        (final review F8): while one read runs, a later turn starts none and counts the total as unknown, so a
        read that hangs cannot pile up threads."""
        box: list[tuple[int, int] | None] = []

        def read() -> None:
            try:
                # a failed read is kept as "unknown" by _refresh_spend
                with contextlib.suppress(Exception), self.ctx.state.deadline(GATE_READ_SECONDS):
                    box.append(self._refresh_spend())
            finally:
                with self._fast:
                    self._gate_reading = False

        with self._fast:
            if self._gate_reading:
                return None
            self._gate_reading = True
            thread = threading.Thread(target=read, name="router-gate-spend", daemon=True)
            self._gate_reader = thread
        try:
            thread.start()
        except RuntimeError:
            with self._fast:
                self._gate_reading = False
            return None
        thread.join(GATE_READ_SECONDS)
        return box[0] if box else None

    def _may_go_paid(self, model: str) -> str | None:
        """Memory only (the turn path reads no registry): whether a main turn configured for ``model`` could
        go out on a paid model: ``None`` when it stays off paid; else ``"priced"`` (a paid model with a known
        price, counted toward the limit) or ``"unpriced"`` (not in the registry, or paid with no operator
        price and no non-zero catalogue price: never counted). It could go out paid when the model is paid or
        unregistered AND no free, self-hosted or subscribed ``auto`` model of the main consumer is free of a
        cool-down (the fallback ``_guard_eval`` uses). A configured model that is not paid goes out free.
        Reads the remembered candidates, else the resolve cache; with neither (after a start) what the model
        is cannot be known, so it counts as unpriced (fail closed) and the candidates are read off the turn
        path. A priced paid model is no place to go (see ``gate``): routing's fallback considers non-paid
        models only."""
        consumer = self.settings["consumer"]
        now = self.clock()
        with self._fast:
            known = {p: self._known.get((p, consumer)) for p in self._providers()}
            resolved = self._resolved.get(consumer)
            priced = self._operator_priced
            cooling = {k for k, (until, _) in self._cool_mem.items() if until > now}
        free_ok = self.ctx.has("llm.free")
        lists: dict[str, tuple[Candidate, ...]] = {}
        for provider, entry in known.items():
            if entry is not None:
                lists[provider] = entry[1]
            elif resolved is not None:
                found = candidates_from(resolved[1], provider, priced or frozenset())
                lists[provider] = tuple(c for c in found if free_ok or c.cost_class == "paid")
        if len(lists) < len(known):
            self._kick_warm()

        def spare(provider: str) -> bool:
            if not free_ok or "all" in cooling or f"provider:{provider}" in cooling:
                return False
            return any(c.cost_class != "paid" and c.state == "auto" and c.id not in cooling
                       for c in lists[provider])  # fmt: skip

        for provider, candidates in lists.items():
            current = next((c for c in candidates if c.model == model), None)
            if current is not None:
                if current.cost_class != "paid" or spare(provider):
                    return None
                return "priced" if current.priced else "unpriced"
        if len(lists) < len(known):
            return "unpriced"  # not remembered everywhere: it may be an unpriced paid model there
        # unregistered: counts as paid and unpriced; it needs a free fallback on every provider
        return None if all(spare(p) for p in lists) else "unpriced"

    def _kick_warm(self) -> None:
        """Read the main consumer's candidates and cool-downs off the turn path (one at a time, never waited
        for), so a gate that found nothing remembered can decide at the next turn."""
        with self._fast:
            if self._warming:
                return
            self._warming = True
            inline = self.refresh_inline
            thread = None
            if not inline:
                thread = threading.Thread(target=self._warm_quietly, name="router-warm", daemon=True)
                self._warmer = thread
        if thread is None:
            self._warm_quietly()
            return
        try:
            thread.start()
        except RuntimeError:  # no thread: stays cold, the next gate tries again
            with self._fast:
                self._warming = False

    def _warm_quietly(self) -> None:
        try:
            with contextlib.suppress(Exception):  # stays cold; the next gate tries again
                self._cooling()
                for provider in self._providers():
                    self._candidates(provider)
        finally:
            with self._fast:
                self._warming = False

    def _hard_stop(self, meta: dict[str, Any]) -> str | None:
        """``hard_stop`` (ADR-0006): block the turn when no routed choice is possible and the configured model
        is over an exhausted quota or is paid while paid is not allowed. Sized as the smallest tier."""
        model = str(meta.get("model") or "")
        need = Need(tokens=1, tools=False, vision=False, tier="T1")
        # Hermes's pre_llm_call carries no provider: find the routed provider whose registry knows the
        # configured model. Block only with positive knowledge (M6 review): the registry answers, the model is
        # a known resource, nothing routable is left, and the model itself is ruled out.
        for provider in self._providers():
            # a block needs current knowledge: a stopped registry must mean no block (H1 C-14 keeps this)
            candidates = self._candidates(provider, fresh=True)
            if not any(c.model == model for c in candidates):
                # Unknown model: never blocked. It may be a free local model, and blocking needs positive
                # knowledge (M6 review; the R1 change that blocked it was reverted in the follow-up review).
                continue
            chosen, _, _ = self.choose(need, provider)
            if chosen is not None:
                return None
            fallback, why, rid = self._guard_eval(model, need, provider)
            if not why or fallback is not None:
                return None
            self.ctx.audit("hard_stop", consumer=self.settings["consumer"], resource=rid[:200], reason=why)
            return "quota_exhausted" if why == "quota exhausted" else "paid_model_not_allowed"
        return None

    def _sent_model(self, kwargs: dict[str, Any]) -> str | None:
        """The resource a failed request actually used: what ``route`` sent for this request id, else the
        model in Hermes's sanitized payload ``{"method", "body": {...}}``, else the configured model."""
        with self._fast:
            rid = self._sent.get(str(kwargs.get("api_request_id") or ""))
        if rid is not None:
            return rid
        raw = kwargs.get("request")
        body = raw.get("body") if isinstance(raw, dict) else None
        model = body.get("model") if isinstance(body, dict) else None
        if not isinstance(model, str):
            model = kwargs.get("model")
        return f"{kwargs.get('provider')}/{model}" if isinstance(model, str) else None

    def on_error(self, kwargs: dict[str, Any]) -> None:
        provider = kwargs.get("provider")
        if self.ctx is None or provider not in self._providers():
            return
        rid = self._sent_model(kwargs)
        if rid is None or not _ID.match(rid):
            return
        turn = str(kwargs.get("turn_id") or "")
        if not turn:  # requests without a turn id would share one bucket that never resets (R1 follow-up)
            return
        self._failures[turn] = self._failures.get(turn, 0) + 1
        self._failures.move_to_end(turn)
        while len(self._failures) > _TURNS:
            self._failures.popitem(last=False)
        status = kwargs.get("status_code")
        seconds = self.settings["cooldown_seconds"]
        reason = f"http {status}" if isinstance(status, int) else "error"
        if status == 429 and self._subscribed(rid):
            # a subscription's own limit belongs to the quota rule: waited out whatever the failure rule says
            seconds, reason = self.settings["subscription_wait_seconds"], "limit reached"
        elif not self._switch("failure"):  # rule 3 off: the error counts as an attempt and cools nothing down
            return
        elif isinstance(status, int) and status in (401, 402, 403, 404):
            seconds *= 10  # this resource is not usable with these credentials
        elif isinstance(status, int) and status != 429 and status < 500:
            return  # 400, 413, 422 ...: caused by the request, not the resource; counts as an attempt only
        # H1 C-4: an error cooldown never shortens a longer one, and never replaces an active quota reason
        sql = (f"INSERT INTO {self._t('cooldowns')} VALUES (?, ?, ?) "  # nosec B608
               "ON CONFLICT(resource) DO UPDATE SET reason = CASE WHEN until >= excluded.until "
               "THEN reason ELSE excluded.reason END, until = MAX(until, excluded.until)")  # fmt: skip
        self._q(sql, (rid, self.clock() + seconds, reason))
        self._cool_note(rid, self.clock() + seconds, reason)
        self.ctx.log("router", "cooldown", resource=rid, reason=reason, seconds=seconds)

    def on_response(self, kwargs: dict[str, Any]) -> None:
        """A response arrived (``post_api_request``). From a paid model under a limit, read today's total
        again, off this path. Cheap and never raises: it reads memory and starts at most one thread. The meter
        records the same response in parallel, so the read waits ``RESPONSE_SETTLE_SECONDS`` first, and one
        that is already running is repeated after it."""
        try:
            if self.ctx is None or self._limit_mem[0] <= 0:
                return
            provider = kwargs.get("provider")
            if provider not in self._providers():
                return
            raw = kwargs.get("request")
            body = raw.get("body") if isinstance(raw, dict) else None
            model = kwargs.get("sent_model") or (body.get("model") if isinstance(body, dict) else None)
            model = model or kwargs.get("model")
            if not isinstance(model, str) or not model:
                return
            rid = f"{provider}/{model}"
            with self._fast:
                known = [c.cost_class for _, cands in self._known.values() for c in cands if c.id == rid]
            if known and all(k in _NOT_PAID for k in known):
                return  # a free, self-hosted or subscribed model costs nothing; unknown counts as paid
            self._kick_refresh(settle=self.RESPONSE_SETTLE_SECONDS, again=True)
        except Exception:  # a hook must never raise into the bridge
            return

    def _subscribed(self, rid: str) -> bool:
        try:
            return bool(self.ctx.call("resources", "show", {"id": rid}).get("cost_class") == "subscribed")
        except SignalboxError:
            return False

    def _cool_note(self, key: str, until: float, reason: str) -> None:
        with self._fast:
            old = self._cool_mem.get(key)
            if old is None or old[0] < until:
                self._cool_mem[key] = (until, reason)

    def on_exhausted(self, event: Any) -> None:
        """``meter.exhausted``: cool the quota's scope down until the end of the quota period."""
        data = getattr(event, "data", {})
        scope, end = data.get("scope"), data.get("period_end")
        if self.ctx is None or not isinstance(scope, str) or not isinstance(end, str):
            return
        if not (scope == "all" or scope.startswith("provider:") or _ID.match(scope)):
            return
        try:
            until = datetime.strptime(end, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()
        except ValueError:
            return
        until = min(until, self.clock() + 32 * 86_400)
        reason = f"quota {str(data.get('quota'))[:64]} exhausted"
        # H1 C-4: the quota reason wins; the cooldown keeps the later of the two ends
        sql = (f"INSERT INTO {self._t('cooldowns')} VALUES (?, ?, ?) "  # nosec B608
               "ON CONFLICT(resource) DO UPDATE SET reason = excluded.reason, "
               "until = MAX(until, excluded.until)")  # fmt: skip
        self._q(sql, (scope[:200], until, reason))
        self._cool_note(scope[:200], until, reason)
        self.ctx.log("router", "quota_cooldown", scope=scope, until=end)

    # actions ------------------------------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        rules = self._q(f"SELECT consumer, min_tier FROM {self._t('rules')} ORDER BY consumer")  # nosec B608
        pins = self._q(f"SELECT consumer, resource FROM {self._t('pins')} ORDER BY consumer")  # nosec B608
        recent = self._q(
            f"SELECT at, consumer, tier, tokens, chosen, cost_class, reason FROM {self._t('decisions')} "  # nosec B608
            "ORDER BY id DESC LIMIT 20"
        )
        keys = ("at", "consumer", "tier", "tokens", "chosen", "cost_class", "reason")
        return {
            **self.settings,
            "providers_setting": list(self.settings["providers"]),
            "providers": self._providers(),  # W-6: what the router acts on now
            "conversation_provider": self._conversation or None,
            "rules": dict(rules),
            "pins": dict(pins),
            "paid_requests_per_day": self._budget(),
            "paid_today": self._spent_today(),
            "spend_limit": dict(zip(("cents_per_day", "after"), self._limit(), strict=True)),
            "switches": {"quota": self._switch("quota"), "failure": self._switch("failure")},
            "cooling": self._cooling(),
            "recent": [dict(zip(keys, r, strict=True)) for r in recent],
        }

    def results(self, since: int, until: int) -> dict[str, Any]:
        """H6 WP5 (V-9, V-11; ADR-0018): requests routed and not routed over a period, and why not. The
        standard is met when the router routed at least one request it saw; the shares say how much."""
        if until < since:
            raise SignalboxError("until must not be before since")
        stamp = "%Y-%m-%dT%H:%M:%SZ"
        lo, hi = (datetime.fromtimestamp(x, UTC).strftime(stamp) for x in (since, until))
        t = self._t("decisions")
        rows = self._q(f"SELECT chosen, reason FROM {t} WHERE at >= ? AND at <= ?", (lo, hi))  # nosec B608
        oldest, kept = self._q(f"SELECT min(at), count(*) FROM {t}")[0]  # nosec B608
        routed = Counter(str(chosen) for chosen, _ in rows if chosen)
        missed = Counter(" ".join(str(reason).split())[:120] for chosen, reason in rows if not chosen)
        seen, n_routed = len(rows), sum(routed.values())
        if not seen:
            summary, met = "No requests went through the router in this period.", None
        else:
            summary = f"Routed {n_routed} of {seen} requests ({round(100 * n_routed / seen)} %)."
            if seen > n_routed:
                summary += f" {seen - n_routed} went out with the model Hermes chose."
                if not n_routed:
                    summary += f" Most common reason: {missed.most_common(1)[0][0]}."
            met = n_routed > 0
        out: dict[str, Any] = {
            "summary": summary,
            "met": met,
            "measures": [
                {"label": "Requests seen", "value": seen},
                {"label": "Routed", "value": n_routed},
                {"label": "Not routed", "value": seen - n_routed},
            ],
            "tables": [
                {"title": "Routed, by model", "columns": ["Model", "Requests"],
                 "rows": [[k, v] for k, v in routed.most_common(20)]},
                {"title": "Not routed, by reason", "columns": ["Reason", "Requests"],
                 "rows": [[k, v] for k, v in missed.most_common(20)]},
            ],
        }  # fmt: skip
        if kept >= KEEP_DECISIONS and oldest and oldest > lo:
            out["note"] = (f"Only the newest {KEEP_DECISIONS} decisions are kept; the oldest is from "
                           f"{oldest}, so this period is counted from then.")  # fmt: skip
        return out

    def explain(
        self, tokens: int = 1000, tools: bool = False, vision: bool = False, consumer: str = ""
    ) -> dict[str, Any]:
        """Read-only: what the router would choose now. ``consumer`` (default: the configured one) lets the
        workers module ask for a role's own pool (ADR-0007)."""
        if not 1 <= tokens <= 10_000_000:
            raise SignalboxError("tokens must be from 1 to 10000000")
        if consumer:
            _check(_CONSUMER, consumer, "consumer")
        consumer = consumer or self.settings["consumer"]
        need = Need(tokens=tokens, tools=tools, vision=vision, tier=tier_for(tokens))
        out = []
        for provider in self._providers():
            chosen, reason, skipped = self.choose(need, provider, consumer)
            out.append(
                {
                    "provider": provider,
                    "chosen": chosen.id if chosen else None,
                    "model": chosen.model if chosen else None,
                    "cost_class": chosen.cost_class if chosen else None,
                    "reason": reason,
                    "skipped": skipped,
                }
            )
        return {
            "consumer": consumer,
            "tier": need.tier,
            "paid_allowed": self._paid_ok(consumer, need.tier),
            "providers": out,
        }

    def pin(self, consumer: str, id: str) -> dict[str, Any]:
        _check(_CONSUMER, consumer, "consumer")
        _check(_ID, id, "resource id")
        self._q(f"INSERT OR REPLACE INTO {self._t('pins')} VALUES (?, ?)", (consumer, id))  # nosec B608
        self.ctx.audit("pin", consumer=consumer, resource=id)
        return {"consumer": consumer, "pinned": id}

    def auto(self, consumer: str) -> dict[str, Any]:
        _check(_CONSUMER, consumer, "consumer")
        self._q(f"DELETE FROM {self._t('pins')} WHERE consumer = ?", (consumer,))  # nosec B608
        self.ctx.audit("auto", consumer=consumer)
        return {"consumer": consumer, "pinned": None}

    def rule_add(self, consumer: str, min_tier: str) -> dict[str, Any]:
        _check(_CONSUMER, consumer, "consumer")
        if min_tier not in TIERS:
            raise SignalboxError(f"min_tier must be one of {list(TIERS)}")
        self._q(f"INSERT OR REPLACE INTO {self._t('rules')} VALUES (?, ?)", (consumer, min_tier))  # nosec B608
        self.ctx.audit("rule_add", consumer=consumer, min_tier=min_tier)
        return {"consumer": consumer, "paid_from_tier": min_tier}

    def rule_remove(self, consumer: str) -> dict[str, Any]:
        _check(_CONSUMER, consumer, "consumer")
        self._q(f"DELETE FROM {self._t('rules')} WHERE consumer = ?", (consumer,))  # nosec B608
        self.ctx.audit("rule_remove", consumer=consumer)
        return {"consumer": consumer, "paid_from_tier": None}

    def budget(self, paid_requests_per_day: int) -> dict[str, Any]:
        if not 0 <= paid_requests_per_day <= 1_000_000:
            raise SignalboxError("paid_requests_per_day must be from 0 to 1000000")
        sql = f"INSERT OR REPLACE INTO {self._t('kv')} VALUES ('paid_requests_per_day', ?)"  # nosec B608
        self._q(sql, (str(paid_requests_per_day),))
        self.ctx.audit("budget", paid_requests_per_day=str(paid_requests_per_day))
        return {"paid_requests_per_day": paid_requests_per_day}

    def spend_limit(self, cents_per_day: int, after: str) -> dict[str, Any]:
        """The daily dollar limit on paid models (0 removes it). ``after`` is what happens once it is reached:
        ``free`` keeps going on free models, ``ask`` blocks new main turns until the operator raises it."""
        if isinstance(cents_per_day, bool) or not isinstance(cents_per_day, int):
            raise SignalboxError("cents_per_day must be a whole number")
        if not 0 <= cents_per_day <= MAX_CENTS_PER_DAY:
            raise SignalboxError(f"cents_per_day must be from 0 to {MAX_CENTS_PER_DAY}")
        if after not in AFTER_LIMIT:
            raise SignalboxError(f"after must be one of {list(AFTER_LIMIT)}")
        self._q(f"INSERT OR REPLACE INTO {self._t('kv')} VALUES ('cents_per_day', ?)", (str(cents_per_day),))  # nosec B608
        self._q(f"INSERT OR REPLACE INTO {self._t('kv')} VALUES ('after', ?)", (after,))  # nosec B608
        self._limit_mem = (cents_per_day, after)
        with self._fast:
            self._spend_cache = None  # the total is read again now, not after the old one expires
        if cents_per_day > 0:
            self._refresh_spend()  # an action, not the request path: it may wait for the meter
            self._kick_warm()  # the turn gate judges the configured model from the remembered candidates
        self.ctx.audit("spend_limit", cents_per_day=str(cents_per_day), after=after)
        return {"cents_per_day": cents_per_day, "after": after}

    def spend(self) -> dict[str, Any]:
        """Today's paid spend against the limit, read fresh from the meter. An error when the meter or the
        registry cannot answer: the routing then allows no paid model while a limit is set."""
        today = self._refresh_spend()
        if today is None:
            raise SignalboxError("Today's spend cannot be read: the meter or the registry is not answering.")
        limit, after = self._limit()
        return {"cents_today": today[0], "cents_per_day": limit, "after": after,
                "reached": limit > 0 and today[0] >= limit, "unpriced": today[1],
                "model_unpriced": limit > 0 and self._configured_unpriced()}  # fmt: skip

    def _configured_unpriced(self) -> bool:
        """The main session's configured model (as its last turn or request named it) has no known price:
        paid with no operator price and no non-zero catalogue price, or not in the registry (which counts as
        paid under a limit). Unknown (no turn seen yet) is ``False``. An action, not the request path."""
        with self._fast:
            model = self._configured
        if not model:
            return False
        for provider in self._providers():
            found = next((c for c in self._candidates(provider) if c.model == model), None)
            if found is not None:
                return found.cost_class == "paid" and not found.priced
        return True

    def rules_set(self, quota: bool, failure: bool) -> dict[str, Any]:
        """The switches of rule 1 (a quota cool-down moves the pinned primary) and rule 3 (a failure cools the
        model down). Both are on by default."""
        if not isinstance(quota, bool) or not isinstance(failure, bool):
            raise SignalboxError("quota and failure must be true or false")
        for name, on in (("quota", quota), ("failure", failure)):
            self._q(
                f"INSERT OR REPLACE INTO {self._t('kv')} VALUES (?, ?)", (f"rule_{name}", "1" if on else "0")
            )  # nosec B608
        self.ctx.audit("rules_set", quota=str(quota).lower(), failure=str(failure).lower())
        return {"quota": quota, "failure": failure}

    def primary_set(self, id: str) -> dict[str, Any]:
        """The primary model: the one the main session is pinned to. Choosing one ends a Keep. An empty id
        removes the primary (and its pin); only the undo of a first primary uses that."""
        if id != "":
            _check(_ID, id, "resource id")
        old = self._kv("primary")
        who = self.settings["consumer"]
        pin = self._row("pins", who)
        if id:
            self._kv_set("primary", id)
            self._q(f"INSERT OR REPLACE INTO {self._t('pins')} VALUES (?, ?)", (who, id))  # nosec B608
        else:
            self._kv_set("primary", None)
            if old is not None and pin == old:
                self._q(f"DELETE FROM {self._t('pins')} WHERE consumer = ?", (who,))  # nosec B608
        self._kv_set("kept", None)
        self.ctx.audit("primary_set", resource=id or "none")
        return {"primary": id}

    def keep(self, id: str) -> dict[str, Any]:
        """Stay on this model instead of going back to the primary. An empty id ends a Keep and leaves the
        pin as it is (only an undo uses that)."""
        if id != "":
            _check(_ID, id, "resource id")
            pins = f"INSERT OR REPLACE INTO {self._t('pins')} VALUES (?, ?)"  # nosec B608
            self._q(pins, (self.settings["consumer"], id))
        self._kv_set("kept", id or None)
        self.ctx.audit("keep", resource=id or "none")
        return {"kept": id}

    def back(self) -> dict[str, Any]:
        """Go back to the primary: pin it, end its cool-down and any Keep."""
        primary = self._kv("primary")
        if not primary:
            raise SignalboxError("There is no primary model to go back to.")
        pins = f"INSERT OR REPLACE INTO {self._t('pins')} VALUES (?, ?)"  # nosec B608
        self._q(pins, (self.settings["consumer"], primary))
        self._q(f"DELETE FROM {self._t('cooldowns')} WHERE resource = ?", (primary,))  # nosec B608
        with self._fast:
            self._cool_mem.pop(primary, None)
        self._kv_set("kept", None)
        self.ctx.audit("back", resource=primary)
        return {"primary": primary}

    def _newest(self) -> tuple[str, str, str] | None:
        """(model, size class, reason) of the routed consumer's newest decision, the model empty when the
        router chose none (Hermes's own model went out); ``None`` when there is no decision yet."""
        rows = self._q(
            f"SELECT chosen, tier, reason FROM {self._t('decisions')} WHERE consumer = ? "  # nosec B608
            "ORDER BY id DESC LIMIT 1",
            (self.settings["consumer"],),
        )
        return (str(rows[0][0]), str(rows[0][1]), str(rows[0][2])) if rows else None

    def strip(self) -> dict[str, Any]:
        """Read-only, for the status strip: the primary, the model in use, and a code for why they differ
        (sentences are the page's). ``since`` is when the model in use was switched to; ``until`` is when the
        cause ends, for a quota, a reached limit or a failure."""
        primary = self._kv("primary") or ""
        newest = self._newest()
        current, tier, reason = newest or ("", "T1", "")
        code, until = self._why(primary, current, tier, reason)
        if code == "in_use" and newest is not None and not current:
            code = "hermes_model"  # final review F6: Hermes's own model took it, no cause known
        since = ""
        if current and code != "not_suited":  # final review F1: a one-request detour has no switch to date it
            rows = self._q(
                f"SELECT at FROM {self._t('switches')} WHERE consumer = ? AND to_id = ? "  # nosec B608
                "ORDER BY id DESC LIMIT 1",
                (self.settings["consumer"], current),
            )
            since = str(rows[0][0]) if rows else ""
        return {"consumer": self.settings["consumer"], "primary": primary, "current": current, "code": code,
                "since": since, "until": until}  # fmt: skip

    def history(self, since: int, until: int) -> dict[str, Any]:
        """Read-only: the model switches in a period, newest first, from the switch log (the newest
        ``KEEP_SWITCHES`` are kept). ``from`` is the earliest time the history covers: when it began, or the
        oldest kept switch once older ones were dropped."""
        if until < since:
            raise SignalboxError("until must not be before since")
        stamp = "%Y-%m-%dT%H:%M:%SZ"
        lo, hi = (datetime.fromtimestamp(x, UTC).strftime(stamp) for x in (since, until))
        t = self._t("switches")
        rows = self._q(
            f"SELECT at, consumer, from_id, to_id, code FROM {t} "  # nosec B608
            "WHERE at >= ? AND at <= ? ORDER BY id DESC",
            (lo, hi),
        )
        oldest, kept = self._q(f"SELECT min(at), count(*) FROM {t}")[0]  # nosec B608
        begun = self._kv("history_from") or ""
        covers = str(oldest) if kept >= KEEP_SWITCHES and oldest else begun
        keys = ("at", "consumer", "from", "to", "code")
        return {"switches": [dict(zip(keys, r, strict=True)) for r in rows], "from": covers,
                "consumer": self.settings["consumer"]}  # fmt: skip

    def cooldown_clear(self, id: str) -> dict[str, Any]:
        _check(_ID, id, "resource id")
        self._q(f"DELETE FROM {self._t('cooldowns')} WHERE resource = ?", (id,))  # nosec B608
        with self._fast:
            self._cool_mem.pop(id, None)
        return {"cleared": id}

    # --- H6 WP9b: reviewing a change before it is applied (ADR-0019) ---------------------------------------

    @staticmethod
    def _finding(severity: str, code: str, message: str, fix: str = "") -> dict[str, str]:
        return {"severity": severity, "code": code, "message": message, "fix": fix}

    def _row(self, table: str, consumer: str) -> str | None:
        rows = self._q(f"SELECT * FROM {self._t(table)} WHERE consumer = ?", (consumer,))  # nosec B608
        return str(rows[0][1]) if rows else None

    def _can_spend(self, rules: int, budget: int) -> list[dict[str, str]]:
        """Would paid models be used after the change? Paid needs the grant, a rule and a budget above 0."""
        missing = [
            name
            for name, ok in (("the llm.paid grant", self.ctx.has("llm.paid")), ("a paid rule", rules > 0),
                             ("a daily paid budget above 0", budget > 0))
            if not ok
        ]  # fmt: skip
        if missing:
            return [self._finding(
                "info", "paid_inactive",
                f"Nothing goes out paid yet: paid models also need {' and '.join(missing)}.",
            )]  # fmt: skip
        return [self._finding(
            "warning", "paid",
            f"Paid models may now be used, up to {budget} paid requests a day. They cost money.",
            "Lower the budget or remove the rule if this was not meant.",
        )]  # fmt: skip

    @staticmethod
    def _dollars(cents: Any) -> str:
        if isinstance(cents, bool) or not isinstance(cents, int) or cents < 0:
            return str(cents)
        return f"${cents // 100}.{cents % 100:02d}"

    @staticmethod
    def _step(action: str, **args: str) -> dict[str, Any]:
        return {"action": action, "args": args}

    def _pin_steps(self, base: str | None) -> list[dict[str, Any]]:
        """Undo steps that put the routed consumer's pin and the Keep back as they are now, once a change has
        left that pin on ``base`` (and no Keep, unless it set one)."""
        steps: list[dict[str, Any]] = []
        who = self.settings["consumer"]
        kept, pin = self._kv("kept"), self._row("pins", who)
        if kept:
            steps.append(self._step("keep", id=kept))  # pins the kept model too
            base = kept
        if pin != base:
            steps.append(self._step("pin", consumer=who, id=pin) if pin else self._step("auto", consumer=who))
        return steps

    def check(self, action: str, args: str) -> dict[str, Any]:
        """What ``action`` with ``args`` would do to the router's own state, whether it can spend money, and
        how to put it back. Reads only (ADR-0019). Invalid arguments are left to the action itself."""
        try:
            a = json.loads(args) if args else {}
        except ValueError:
            raise SignalboxError("check arguments must be one JSON object") from None
        if not isinstance(a, dict):
            raise SignalboxError("check arguments must be one JSON object")
        consumer = str(a.get("consumer") or "")  # not .get(key, default): that form names a setting default
        findings: list[dict[str, str]] = []
        undo: list[dict[str, Any]] | None = []
        summary = f"{action}."
        rules = len(self._q(f"SELECT consumer FROM {self._t('rules')}"))  # nosec B608
        if action in ("pin", "auto"):
            old = self._row("pins", consumer)
            summary = (
                f"Pin {consumer} to {a.get('id')}."
                if action == "pin"
                else f"Let the router choose for {consumer}."
            )
            if old is not None:
                undo = [{"action": "pin", "args": {"consumer": consumer, "id": old}}]
            elif action == "pin":
                undo = [{"action": "auto", "args": {"consumer": consumer}}]
        elif action in ("rule_add", "rule_remove"):
            old = self._row("rules", consumer)
            if action == "rule_add":
                summary = f"Allow paid models for {consumer} from size class {a.get('min_tier')}."
                undo = [{"action": "rule_remove", "args": {"consumer": consumer}}]
                findings += self._can_spend(rules + (0 if old else 1), self._budget())
            else:
                summary = f"Remove {consumer}'s paid rule; none of its requests go out paid."
            if old is not None:
                undo = [{"action": "rule_add", "args": {"consumer": consumer, "min_tier": old}}]
        elif action == "budget":
            old_budget, new = self._budget(), a.get("paid_requests_per_day")
            summary = f"Set the paid budget from {old_budget} to {new} requests a day."
            undo = [{"action": "budget", "args": {"paid_requests_per_day": old_budget}}]
            if isinstance(new, int) and new > old_budget:
                findings += self._can_spend(rules, new)
        elif action == "spend_limit":
            old_cents, old_after = self._limit()
            new = a.get("cents_per_day")
            summary = f"Set the daily paid limit from {self._dollars(old_cents)} to {self._dollars(new)}."
            undo = [{"action": "spend_limit", "args": {"cents_per_day": old_cents, "after": old_after}}]
            if isinstance(new, int) and not isinstance(new, bool) and new > 0 and self._configured_unpriced():
                with self._fast:
                    model = self._configured
                findings.append(self._finding(
                    "warning", "model_unpriced",
                    f"Your conversation's model {model} has no known price, so Hermes won't use it while a "
                    "daily limit is set: your chats will be refused.",
                    "Give the model a price or choose another primary before turning the limit on.",
                ))  # fmt: skip
            if isinstance(new, int) and not isinstance(new, bool) and new > old_cents:
                if self.ctx.has("llm.paid"):
                    findings.append(self._finding(
                        "warning", "paid", f"Paid models may now be used, up to {self._dollars(new)} a day. "
                        "They cost money.", "Lower the limit if this was not meant.",
                    ))  # fmt: skip
                else:
                    findings.append(self._finding(
                        "info", "paid_inactive",
                        "Nothing goes out paid yet: paid models also need the llm.paid grant.",
                    ))  # fmt: skip
            elif new == 0 and old_cents > 0:
                findings.append(self._finding(
                    "info", "limit_removed",
                    "With no daily limit, paid use goes back to the paid rules and the request budget.",
                ))  # fmt: skip
        elif action == "rules_set":
            summary = "Change the quota and failure rules."
            switches = {"quota": self._switch("quota"), "failure": self._switch("failure")}
            undo = [{"action": "rules_set", "args": switches}]
        elif action in ("primary_set", "keep", "back"):
            primary = self._kv("primary")
            if action == "primary_set":
                summary = f"Make {a.get('id')} the primary model."
                undo = [self._step("primary_set", id=primary or ""), *self._pin_steps(primary)]
            elif action == "keep":
                summary = f"Stay on {a.get('id')} instead of going back to the primary."
                undo = [] if self._kv("kept") else [self._step("keep", id="")]
                undo += self._pin_steps(str(a.get("id") or ""))
            else:
                summary = f"Go back to the primary model, {primary or 'none is set'}."
                undo = self._pin_steps(primary)
                if primary and self._q(
                    f"SELECT resource FROM {self._t('cooldowns')} WHERE resource = ? AND until > ?",  # nosec B608
                    (primary, self.clock()),
                ):
                    findings.append(self._finding(
                        "info", "cooldown_cleared",
                        "The primary is tried again at once. Its cool-down cannot be put back; it starts "
                        "again if the model fails again.",
                    ))  # fmt: skip
        elif action == "cooldown_clear":
            summary = f"End {a.get('id')}'s cool-down."
            undo = None
            findings.append(self._finding(
                "info", "cooldown_cleared",
                "The model is tried again at once. A cool-down cannot be put back; it starts again if the "
                "model fails again.",
            ))  # fmt: skip
        return {"summary": summary, "findings": findings, "undo": undo}
