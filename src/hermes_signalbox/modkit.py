"""Small helpers shared by the bundled modules (H1 C-13). Stdlib only; no module state."""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hermes_signalbox.errors import UsageError


def int_setting(module_id: str, cfg: dict[str, Any], key: str, default: int, low: int, high: int) -> int:
    """``cfg[key]`` (or ``default``) as an int in ``[low, high]``; anything else is a configuration error."""
    value = cfg.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise UsageError(f"[modules.{module_id}] {key} must be an integer from {low} to {high}")
    return value


def default_models_dev_cache() -> Path:
    """Where Hermes keeps its models.dev price cache: ``$HERMES_HOME``, else the platform default."""
    home = os.environ.get("HERMES_HOME")
    if home:
        return Path(home) / "models_dev_cache.json"
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "hermes" / "models_dev_cache.json"
    return Path.home() / ".hermes" / "models_dev_cache.json"


class StateTables:
    """``_q`` (run SQL on the module's own state) and ``_t`` (its prefixed table name). Needs ``self.ctx``."""

    ctx: Any

    def _q(self, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        rows: list[tuple[Any, ...]] = self.ctx.state.execute(sql, params)
        return rows

    def _t(self, name: str) -> str:
        return str(self.ctx.state.table(name))


def _day(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%d")


class Tally:
    """H6 WP5b (ADR-0018): counts of what a module did, per UTC day, event and key, in the module's own state
    (table ``tally``), for its ``results`` action. Counting by whole days keeps one row per day and event, so
    a busy hook adds no rows; a period is read by the days it touches. Rows older than ``KEEP_DAYS`` are
    dropped once a day, so the history stays bounded (results periods reach back at most 90 days)."""

    KEEP_DAYS = 100

    def __init__(self, state: Any, *, table: str = "tally", clock: Callable[[], float] = time.time) -> None:
        self.state = state
        self.clock = clock
        state.create_table(
            table, [("day", "TEXT"), ("event", "TEXT"), ("key", "TEXT"), ("n", "INTEGER")],
            primary_key=["day", "event", "key"],
        )  # fmt: skip
        self._t = str(state.table(table))
        self._pruned = ""

    def add(self, event: str, key: str = "", n: int = 1) -> None:
        now = self.clock()
        day = _day(now)
        if day != self._pruned:
            self.state.execute(f"DELETE FROM {self._t} WHERE day < ?", (_day(now - self.KEEP_DAYS * 86400),))  # noqa: S608 # nosec B608
            self._pruned = day
        self.state.execute(
            f"INSERT INTO {self._t} VALUES (?, ?, ?, ?) ON CONFLICT(day, event, key) "  # noqa: S608 # nosec B608
            "DO UPDATE SET n = n + excluded.n",
            (day, event[:64], str(key)[:64], int(n)),
        )

    def between(self, since: int, until: int) -> dict[tuple[str, str], int]:
        """Counts for the whole UTC days from ``since`` to ``until``, as ``{(event, key): n}``."""
        rows = self.state.execute(
            f"SELECT event, key, sum(n) FROM {self._t} WHERE day >= ? AND day <= ? GROUP BY event, key",  # noqa: S608 # nosec B608
            (_day(since), _day(until)),
        )
        return {(str(e), str(k)): int(n) for e, k, n in rows}

    @staticmethod
    def span(since: int, until: int) -> tuple[float, float]:
        """The whole UTC days ``between`` reads, as seconds: from the start of ``since``'s day to the end of
        ``until``'s, so a module's own timestamps can be counted over the same days."""
        start = since - since % 86400
        return float(start), float(until - until % 86400 + 86400)

    @staticmethod
    def total(counts: Mapping[tuple[str, str], int], event: str) -> int:
        return sum(n for (e, _), n in counts.items() if e == event)

    @staticmethod
    def keys(counts: Mapping[tuple[str, str], int], event: str) -> dict[str, int]:
        return {k: n for (e, k), n in counts.items() if e == event}


DAYS_NOTE = "Counted by whole days in UTC."


def results_answer(
    summary: str,
    met: bool | None,
    measures: list[tuple[str, Any, str]],
    tables: list[dict[str, Any]] | None = None,
    note: str = DAYS_NOTE,
) -> dict[str, Any]:
    """The ADR-0018 shape of a ``results`` answer."""
    out: dict[str, Any] = {
        "summary": summary, "met": met,
        "measures": [{"label": label, "value": value, **({"unit": unit} if unit else {})}
                     for label, value, unit in measures],
        "note": note,
    }  # fmt: skip
    if tables:
        out["tables"] = tables
    return out


def plural(n: int, word: str, many: str = "") -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"
