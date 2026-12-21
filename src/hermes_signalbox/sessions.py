"""H6 WP9b-2 (ADR-0019): configuration sessions and their security recap.

A run of changes is one configuration session. It starts with the first change and ends when the person
chooses "Finish and review" (``change finish``) or after ``SESSION_IDLE_S`` without a change. The recap is
written for someone who does not remember each step: every change with when, from where and by whom; what the
session did to security, as a before and after of the grants, the router's paid settings and the modules
running; every finding and every "apply anyway" with its reason; and how to undo each change or the whole
session. A session that widened what a module may do, or used "apply anyway", raises an Inbox notice that
points at its recap.

The open session and the closed ones are kept in the core's own kv rows (owner ``#sessions``); the recap is
built from the change records when it is read, so it always says what can still be undone.
"""

from __future__ import annotations

import contextlib
import json
import secrets as _random
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from hermes_signalbox.capabilities import CORE_ACTOR
from hermes_signalbox.errors import SignalboxError, UsageError
from hermes_signalbox.labels import CAPABILITIES

if TYPE_CHECKING:
    from hermes_signalbox.changes import ChangeDesk

SESSION_IDLE_S = 1800.0
KEEP_SESSIONS = 100
_OWNER = "#sessions"  # kv owner; '#' cannot start a module id
_CURRENT = "current"
WIDENED = "Configuration session widened what modules may do"
ANYWAY = "Configuration session used apply anyway"


def _clock() -> float:
    from hermes_signalbox import changes  # one clock for checks, change records and sessions (tests set it)

    return changes._clock()


def _cap(cap: str) -> str:
    label = CAPABILITIES.get(cap)
    return f"{label.label.lower()} ({cap})" if label else cap


class Sessions:
    """The configuration sessions of one core. Called under the core lock, like the change desk."""

    def __init__(self, desk: ChangeDesk) -> None:
        self.desk = desk
        self.core = desk.core

    # --- storage ----------------------------------------------------------------------------------------

    def _get(self, key: str) -> dict[str, Any] | None:
        rows = self.core.store.core_query(
            "SELECT value FROM kv WHERE module_id = ? AND key = ?", (_OWNER, key)
        )
        if not rows:
            return None
        loaded: dict[str, Any] = json.loads(rows[0][0])
        return loaded

    def _put(self, key: str, value: Mapping[str, Any]) -> None:
        self.core.store.core_execute(
            "INSERT OR REPLACE INTO kv VALUES (?, ?, ?)", (_OWNER, key, json.dumps(value, default=str))
        )

    def _closed(self) -> list[dict[str, Any]]:
        rows = self.core.store.core_query("SELECT key, value FROM kv WHERE module_id = ?", (_OWNER,))
        out = [json.loads(v) for k, v in rows if k != _CURRENT]
        return sorted(out, key=lambda s: (s.get("ended", 0), s.get("started", 0)), reverse=True)

    def _keep(self, session: Mapping[str, Any]) -> None:
        self._put(str(session["id"]), session)
        for old in self._closed()[KEEP_SESSIONS:]:
            self.core.store.core_execute(
                "DELETE FROM kv WHERE module_id = ? AND key = ?", (_OWNER, old["id"])
            )

    # --- the security-relevant state --------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        """Grants and status of every module, and the router's paid settings when it runs. Reads only."""
        from hermes_signalbox.ops import run_action

        modules = {
            info.id: {"status": info.status.value, "granted": sorted(self.core.policy.granted(info.id))}
            for info in self.core.manager.modules()
        }
        router: dict[str, Any] | None = None
        if modules.get("router", {}).get("status") == "active":
            # the router's own answer; a broken one must not stop the change it is recorded for
            with contextlib.suppress(Exception):
                out = run_action(self.core, "router", "status", {}, actor=CORE_ACTOR,
                                 read_only_only=True, audit=False)  # fmt: skip
                if isinstance(out, Mapping):
                    router = {
                        "budget": out.get("paid_requests_per_day"),
                        "rules": dict(out.get("rules") or {}),
                        "pins": dict(out.get("pins") or {}),
                    }
        return {"modules": modules, "router": router}

    # --- the open session -------------------------------------------------------------------------------

    def roll(self) -> None:
        """End the open session when it has been idle for ``SESSION_IDLE_S``."""
        current = self._get(_CURRENT)
        if current is not None and _clock() - float(current["last"]) > SESSION_IDLE_S:
            self.close("idle", ended=float(current["last"]) + SESSION_IDLE_S)

    def begin(self) -> str:
        """The open session's id; a change about to be applied opens one when none is open."""
        self.roll()
        current = self._get(_CURRENT)
        if current is not None:
            return str(current["id"])
        now = _clock()
        session_id = _random.token_hex(6)
        self._put(
            _CURRENT, {"id": session_id, "started": now, "last": now, "changes": [], "before": self.state()}
        )
        return session_id

    def note(self, change_id: str) -> None:
        current = self._get(_CURRENT)
        if current is None:  # pragma: no cover - begin() runs before every recorded change
            return
        current["changes"].append(change_id)
        current["last"] = _clock()
        self._put(_CURRENT, current)

    def close(self, ended_by: str, ended: float | None = None) -> dict[str, Any]:
        current = self._get(_CURRENT)
        if current is None:
            raise UsageError("no configuration session is open")
        session = {**current, "ended": _clock() if ended is None else ended, "ended_by": ended_by,
                   "after": self.state()}  # fmt: skip
        self.core.store.core_execute("DELETE FROM kv WHERE module_id = ? AND key = ?", (_OWNER, _CURRENT))
        if session["changes"]:
            self._keep(session)
        recap = self.recap_of(session)
        self._notify(recap)
        return recap

    def tick(self) -> None:
        with contextlib.suppress(SignalboxError):
            self.roll()

    # --- reading ----------------------------------------------------------------------------------------

    def _records(self, ids: Sequence[str]) -> list[dict[str, Any]]:
        out = []
        for change_id in ids:
            with contextlib.suppress(SignalboxError):  # an old record may have been dropped (KEEP_CHANGES)
                out.append(self.desk._load(change_id))
        return out

    def recap_of(self, session: Mapping[str, Any]) -> dict[str, Any]:
        is_open = "ended" not in session
        after = self.state() if is_open else session["after"]
        recap = self._recap(self._records(session["changes"]), session["before"], after)
        recap.update({
            "session": session["id"], "open": is_open, "started": session["started"],
            "ended": session.get("ended"), "ended_by": session.get("ended_by", ""),
        })  # fmt: skip
        recap["undo"]["session"] = f"change undo_session {session['id']}"
        return recap

    def recap(self, session_id: str = "", since: int = 0) -> dict[str, Any]:
        self.roll()
        current = self._get(_CURRENT)
        if since:
            return self._period(since, current)
        if session_id:
            if current is not None and current["id"] == session_id:
                return self.recap_of(current)
            stored = self._get(session_id[:40])
            if stored is None or session_id == _CURRENT:
                raise SignalboxError(f"no configuration session {session_id[:40]!r} is recorded")
            return self.recap_of(stored)
        if current is not None:
            return self.recap_of(current)
        closed = self._closed()
        if not closed:
            raise UsageError("no configuration session is recorded yet")
        return self.recap_of(closed[0])

    def _period(self, since: int, current: Mapping[str, Any] | None) -> dict[str, Any]:
        """Every change since ``since``; the security lines of the sessions that ended in the period."""
        records = sorted((r for r in self.desk._all() if float(r.get("at", 0)) >= since),
                         key=lambda r: float(r.get("at", 0)))  # fmt: skip
        recap = self._recap(records, None, self.state())
        sessions = [s for s in self._closed() if float(s.get("ended", 0)) >= since]
        recaps = [self.recap_of(s) for s in reversed(sessions)]
        if current is not None:
            recaps.append(self.recap_of(current))
        recap["security"] = {key: [line for r in recaps for line in r["security"][key]]
                             for key in ("widened", "narrowed", "running", "routing")}  # fmt: skip
        recap.update({"session": "", "since": since, "open": current is not None})
        return recap

    def summaries(self, limit: int = 10) -> list[dict[str, Any]]:
        out = []
        for session in self._closed()[:limit]:
            recap = self.recap_of(session)
            out.append({
                "session": recap["session"], "started": recap["started"], "ended": recap["ended"],
                "ended_by": recap["ended_by"], "changes": len(recap["changes"]),
                "widened": len(recap["security"]["widened"]), "applied_anyway": len(recap["applied_anyway"]),
            })  # fmt: skip
        return out

    def changes_of(self, session_id: str) -> list[dict[str, Any]]:
        current = self._get(_CURRENT)
        if current is not None and current["id"] == session_id:
            return self._records(current["changes"])
        stored = self._get(session_id[:40]) if session_id != _CURRENT else None
        if stored is None:
            raise SignalboxError(f"no configuration session {session_id[:40]!r} is recorded")
        return self._records(stored["changes"])

    # --- the recap itself -------------------------------------------------------------------------------

    @staticmethod
    def _recap(
        records: Sequence[Mapping[str, Any]], before: Mapping[str, Any] | None, after: Mapping[str, Any]
    ) -> dict[str, Any]:
        rows = []
        counts: dict[str, int] = {}
        anyway = []
        for r in records:
            can_undo = r.get("undo") is not None and not r.get("undone")
            rows.append({
                "id": r["id"], "at": r.get("at"), "actor": r.get("actor", ""), "op": r.get("op", ""),
                "module": r.get("module", ""), "summary": r.get("summary", ""),
                "consent": r.get("consent", ""), "reason": r.get("reason", ""),
                "findings": list(r.get("findings") or []),
                "highest": r.get("highest", "none"), "can_undo": can_undo, "undone": bool(r.get("undone")),
            })  # fmt: skip
            for f in r.get("findings") or []:
                counts[f["severity"]] = counts.get(f["severity"], 0) + 1
            if r.get("consent") == "apply anyway":
                anyway.append(
                    {"change": r["id"], "summary": r.get("summary", ""), "reason": r.get("reason", "")}
                )
        return {
            "changes": rows, "findings": counts, "applied_anyway": anyway,
            "security": _difference(before, after) if before is not None else
            {"widened": [], "narrowed": [], "running": [], "routing": []},
            "before": before, "after": after,
            "undo": {"each": [f"change undo {r['id']}" for r in rows if r["can_undo"]]},
        }  # fmt: skip

    def _notify(self, recap: Mapping[str, Any]) -> None:
        where = f"See its recap: change recap --session {recap['session']}."
        widened = recap["security"]["widened"]
        # the session is closed and kept; a notice that cannot be raised must not change that
        with contextlib.suppress(SignalboxError):
            if widened:
                detail = f"Session {recap['session']}: {'; '.join(widened)}. {where}"
                self.core.notify.send("core", "medium", WIDENED, detail[:1500])
            if recap["applied_anyway"]:
                reasons = "; ".join(f"{a['summary']} Reason: {a['reason']}" for a in recap["applied_anyway"])
                self.core.notify.send(
                    "core", "high", ANYWAY, f"Session {recap['session']}: {reasons} {where}"[:1500]
                )


def _difference(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, list[str]]:
    """What a session did to security, in plain lines: wider, narrower, modules running, routing."""
    widened: list[str] = []
    narrowed: list[str] = []
    running: list[str] = []
    routing: list[str] = []
    was, now = before.get("modules") or {}, after.get("modules") or {}
    for module in sorted(set(was) | set(now)):
        old, new = was.get(module), now.get(module)
        if old is None:
            running.append(f"{module} was added")
            old = {"status": "", "granted": []}
        if new is None:
            running.append(f"{module} was removed")
            if old["granted"]:
                narrowed.append(f"{module} was removed; its grants are dropped")
            continue
        widened += [f"{module} can now {_cap(c)}" for c in sorted(set(new["granted"]) - set(old["granted"]))]
        narrowed += [
            f"{module} can no longer {_cap(c)}" for c in sorted(set(old["granted"]) - set(new["granted"]))
        ]
        if old["status"] == "active" and new["status"] != "active":
            running.append(f"{module} stopped")
        elif old["status"] != "active" and new["status"] == "active":
            running.append(f"{module} started")
    r_old, r_new = before.get("router") or {}, after.get("router") or {}
    if r_old and r_new:
        a, b = r_old.get("budget") or 0, r_new.get("budget") or 0
        if b > a:
            widened.append(f"The paid budget rose from {a} to {b} requests a day")
        elif b < a:
            narrowed.append(f"The paid budget fell from {a} to {b} requests a day")
        rules_old, rules_new = r_old.get("rules") or {}, r_new.get("rules") or {}
        for consumer in sorted(set(rules_old) | set(rules_new)):
            if rules_new.get(consumer) == rules_old.get(consumer):
                continue
            if consumer in rules_new:
                widened.append(f"{consumer} may now use paid models from size class {rules_new[consumer]}")
            else:
                narrowed.append(f"{consumer} no longer uses paid models")
        pins_old, pins_new = r_old.get("pins") or {}, r_new.get("pins") or {}
        for consumer in sorted(set(pins_old) | set(pins_new)):
            if pins_new.get(consumer) == pins_old.get(consumer):
                continue
            routing.append(
                f"{consumer} is pinned to {pins_new[consumer]}" if consumer in pins_new
                else f"The router chooses the model for {consumer} again"
            )  # fmt: skip
    return {"widened": widened, "narrowed": narrowed, "running": running, "routing": routing}
