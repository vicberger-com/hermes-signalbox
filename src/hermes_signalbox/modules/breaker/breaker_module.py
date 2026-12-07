"""Loop and runaway-spend circuit breakers (H6 WP7, #223 idea 8; ADR-0020). Spec: README.md in this directory.

Counts on two Hermes hooks that already fire, so it adds no work per request:

* ``post_tool_call`` (metadata only: the tool's name, its status and ``error_sha``, a digest of the error;
  never the arguments, the output or the error text). Rule 1: the same tool fails with the same error
  ``same_error_limit`` times in a row in one session.
* ``post_api_request`` (the ``usage`` numbers). Rule 2: the tokens of the last 60 seconds go above
  ``tokens_per_minute``.

When a rule trips, the stop is stored (it survives a restart), one high Inbox notice is raised, every further
tool call is blocked by the tool gate (``pre_tool_call``) and every next turn by the turn gate
(``pre_llm_call``), until the operator runs ``acknowledge``. The model cannot: ``acknowledge`` changes state.

Settings, ``[modules.breaker]``::

    same_error_limit = 5       # 2-100, or 0 for off
    tokens_per_minute = 0      # 0 for off
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from hermes_signalbox.errors import SignalboxError
from hermes_signalbox.modkit import StateTables, Tally, plural, results_answer

# Rule names and the reason codes the gates return; not secrets (bandit B105 reads "token" as a password).
RULES = {"same_error": "repeated tool error", "token_rate": "token rate"}  # nosec B105
CODES = {"same_error": "repeated_tool_error", "token_rate": "token_rate_over_limit"}  # nosec B105
MAX_SESSIONS = 1000
WINDOW_S = 60.0


class BreakerModule(StateTables):
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.ctx: Any = None
        self.clock = clock
        self._lock = threading.Lock()
        self._streak: dict[str, tuple[str, str, int]] = {}  # session -> (tool, error_sha, count)
        self._tokens: deque[tuple[float, int]] = deque()
        self._stop: dict[str, Any] | None = None
        self.settings: dict[str, int] = {}

    # lifecycle ----------------------------------------------------------------------------------------

    def activate(self, ctx: Any) -> None:
        cfg = dict(ctx.config)
        unknown = set(cfg) - {"same_error_limit", "tokens_per_minute"}
        if unknown:
            raise SignalboxError(f"unknown [modules.breaker] setting(s) {sorted(unknown)}")
        limit = cfg.get("same_error_limit", 5)
        if isinstance(limit, bool) or not isinstance(limit, int) or not (limit == 0 or 2 <= limit <= 100):
            raise SignalboxError(
                "[modules.breaker] same_error_limit must be an integer from 0 to 100"
                " (0 is off, otherwise at least 2)"
            )
        rate = cfg.get("tokens_per_minute", 0)
        if isinstance(rate, bool) or not isinstance(rate, int) or not 0 <= rate <= 100_000_000:
            raise SignalboxError("[modules.breaker] tokens_per_minute must be an integer from 0 to 100000000")
        self.settings = {"same_error_limit": limit, "tokens_per_minute": rate}
        ctx.state.create_table("kv", [("key", "TEXT"), ("value", "TEXT")], primary_key=["key"])
        self.ctx = ctx
        self.tally = Tally(ctx.state)
        rows = self._q(f"SELECT value FROM {self._t('kv')} WHERE key = ?", ("stop",))  # nosec B608
        self._stop = json.loads(rows[0][0]) if rows else None
        ctx.register_action("status", self.status, params={}, read_only=True)
        ctx.register_action("acknowledge", self.acknowledge, params={}, read_only=False)
        ctx.register_action("results", self.results, params={"since": int, "until": int}, read_only=True)
        ctx.register_panel("breaker.status", self.status)
        ctx.hermes_hook("post_tool_call", self.on_tool)
        ctx.hermes_hook("post_api_request", self.on_api)
        ctx.hermes_gate(self.turn_gate)
        ctx.hermes_tool_gate(self.tool_gate)

    def deactivate(self) -> None:
        self.ctx = None

    def health(self) -> tuple[bool, str]:
        if self.ctx is None:
            return False, "stopped"
        if self._stop:
            return True, f"a stop is in force ({RULES[self._stop['rule']]}); acknowledge it to lift it"
        return True, "watching"

    # counting -----------------------------------------------------------------------------------------

    def on_tool(self, meta: dict[str, Any]) -> None:
        limit = self.settings.get("same_error_limit", 0)
        if self.ctx is None or not limit:
            return
        session = str(meta.get("session_id") or "")
        tool = str(meta.get("tool_name") or "")
        with self._lock:
            if meta.get("status") != "error" or not meta.get("error_sha"):
                self._streak.pop(session, None)
                return
            sha = str(meta["error_sha"])
            last = self._streak.get(session)
            count = last[2] + 1 if last and last[:2] == (tool, sha) else 1
            self._streak[session] = (tool, sha, count)
            while len(self._streak) > MAX_SESSIONS:
                self._streak.pop(next(iter(self._streak)))
        if count >= limit:
            self._trip("same_error", tool=tool, count=count, turn=str(meta.get("turn_id") or ""))

    def on_api(self, meta: dict[str, Any]) -> None:
        limit = self.settings.get("tokens_per_minute", 0)
        usage = meta.get("usage")
        if self.ctx is None or not limit or not isinstance(usage, dict):
            return
        n = sum(
            int(v)
            for k, v in usage.items()
            if k.endswith("_tokens") and k != "reasoning_tokens" and isinstance(v, int | float)
        )
        now = self.clock()
        with self._lock:
            self._tokens.append((now, n))
            while self._tokens and now - self._tokens[0][0] > WINDOW_S:
                self._tokens.popleft()
            total = sum(x for _, x in self._tokens)
        if total > limit:
            self._trip("token_rate", tokens=total, turn=str(meta.get("turn_id") or ""))

    def _trip(self, rule: str, **detail: Any) -> None:
        with self._lock:
            if self._stop is not None or self.ctx is None:
                return
            self._stop = {
                "rule": rule,
                "at": int(time.time()),
                **{k: v for k, v in detail.items() if k != "turn"},
            }
            sql = f"INSERT OR REPLACE INTO {self._t('kv')} VALUES (?, ?)"  # nosec B608
            self._q(sql, ("stop", json.dumps(self._stop)))
        ctx = self.ctx
        self.tally.add("stop", rule)
        ctx.audit("tripped", rule=rule, **{k: str(v) for k, v in detail.items()})
        ctx.log("breaker", "tripped", rule=rule, **detail)
        if rule == "same_error":
            what = (
                f"The tool {detail.get('tool', '')} failed with the same error {detail.get('count')} "
                "times in a row."
            )
        else:
            what = f"{detail.get('tokens'):,} tokens were used in the last minute, above tokens_per_minute."
        ctx.notify.send(
            "high", "Tool calls stopped",
            f"{what} Tool calls and new turns are blocked until you acknowledge it: "
            "signalbox module action breaker --action acknowledge "
            "(or the breaker's screen in the dashboard).",
        )  # fmt: skip

    # gates --------------------------------------------------------------------------------------------

    def tool_gate(self, meta: dict[str, Any]) -> str | None:
        stop = self._stop
        if stop is None or self.ctx is None:
            return None
        self.tally.add("blocked", "tool")
        return CODES[stop["rule"]]

    def turn_gate(self, meta: dict[str, Any]) -> str | None:
        stop = self._stop
        if stop is None or self.ctx is None:
            return None
        self.tally.add("blocked", "turn")
        return CODES[stop["rule"]]

    # actions ------------------------------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        now = self.clock()
        with self._lock:
            longest = max((c for _, _, c in self._streak.values()), default=0)
            tokens = sum(n for t, n in self._tokens if now - t <= WINDOW_S)
            stop = dict(self._stop) if self._stop else None
        return {
            "tripped": stop is not None,
            "rule": stop["rule"] if stop else None,
            "since": stop["at"] if stop else None,
            "longest_error_run": longest,
            "tokens_last_minute": tokens,
            "settings": dict(self.settings),
        }

    def acknowledge(self) -> dict[str, Any]:
        with self._lock:
            stop, self._stop = self._stop, None
            if stop is None:
                raise SignalboxError("nothing to acknowledge: no stop is in force")
            self._q(f"DELETE FROM {self._t('kv')} WHERE key = ?", ("stop",))  # nosec B608
            self._streak.clear()
            self._tokens.clear()
        self.tally.add("acknowledged")
        self.ctx.audit("acknowledged", rule=stop["rule"])
        self.ctx.log("breaker", "acknowledged", rule=stop["rule"])
        return {"acknowledged": True, "rule": stop["rule"]}

    def results(self, since: int, until: int) -> dict[str, Any]:
        """ADR-0018: stops over the period by rule, tool calls and turns blocked, and acknowledgements. When
        it stopped something, it did what it is for; the standard is not judged on a period with no stop."""
        if until < since:
            raise SignalboxError("until must not be before since")
        counts = self.tally.between(since, until)
        stops, blocked = Tally.keys(counts, "stop"), Tally.keys(counts, "blocked")
        n, acked = sum(stops.values()), Tally.total(counts, "acknowledged")
        if not n:
            summary = "Nothing was stopped in this period."
        else:
            summary = (
                f"{plural(n, 'stop')} ({stops.get('same_error', 0)} for a repeated tool error, "
                f"{stops.get('token_rate', 0)} for the token rate); {blocked.get('tool', 0)} tool calls and "
                f"{blocked.get('turn', 0)} turns blocked; {acked} acknowledged."
            )
            if self._stop:
                summary += " A stop is in force now."
        return results_answer(
            summary,
            None if not n else True,
            [
                ("Stops", n, ""),
                ("Repeated tool error", stops.get("same_error", 0), ""),
                ("Token rate", stops.get("token_rate", 0), ""),
                ("Tool calls blocked", blocked.get("tool", 0), ""),
                ("Turns blocked", blocked.get("turn", 0), ""),
                ("Acknowledged", acked, ""),
            ],
        )
