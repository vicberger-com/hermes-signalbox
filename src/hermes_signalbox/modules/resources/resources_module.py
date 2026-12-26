"""M2 resource registry, pools and bindings (spec: README.md in this directory).

Resources are catalog entries (models, endpoints, agents, tools) with a state (``manual``, ``auto``,
``disabled``), a cost class, tags, limits and a priority (lower is preferred). Pools group resources with a
per-pool priority; consumers (``main``, ``subagent:<name>``, ``function:<name>``) are bound to one pool.
``resolve`` returns a consumer's usable resources in order.

Imports are reviewed: ``import_preview`` (configured models.dev cache, no path; operator-only because it
replaces the pending import) and ``import_file`` (operator-chosen path, human-only) store a diff; nothing
changes until a human runs ``import_apply``. One pending import per source. New resources arrive
``disabled``; an import replaces only catalog fields and catalog tags (a ``stale`` catalog tag marks rows the
source no longer lists); state, priority and user tags never change.

Settings, ``[modules.resources]``::

    models_dev_cache = "C:/Users/me/AppData/Local/hermes/models_dev_cache.json"  # default: Hermes home
    max_catalog_mb = 16
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets as _random
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hermes_signalbox.errors import SignalboxError
from hermes_signalbox.modkit import StateTables, Tally, default_models_dev_cache, plural, results_answer

from .catalog import COST_CLASSES, ID, STATES, TAG, diff, from_file, from_models_dev

_POOL = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
_CONSUMER = re.compile(r"(main|(subagent|function|agent):[A-Za-z0-9._-]{1,64})\Z")
_IMPORT_ID = re.compile(r"[a-f0-9]{12}\Z")
_PROVIDER_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
_NOT_LISTED = (
    "models.dev doesn't list {provider}, so Signalbox can't offer its models yet. The router leaves "
    "{provider}'s requests unchanged."
)
# ``tags`` are the user's; ``source_tags`` come from the catalog and are replaced by imports.
_COLS = "id, kind, provider, name, state, cost_class, tags, limits, priority, source, updated_at, source_tags"
MAX_PENDING = 5
MAX_LISTED = 20
MAIN_POOL = "main-models"
# The short list: ``subscribed`` is a cost kind the catalogue does not know (a flat-fee plan).
COST_KINDS = (*COST_CLASSES, "subscribed")
_TAG_ORDER = ("tools", "reasoning", "vision", "open-weights")
_LISTING = "id, good_at, cost_kind, price_input, price_output, listed_at"
NO_PRICE = (
    "Signalbox doesn't know this model's price, so it can't keep it within your daily limit. "
    "Enter its price per million tokens."
)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _check(pattern: re.Pattern[str], value: str, what: str) -> str:
    if not isinstance(value, str) or not pattern.match(value):
        raise SignalboxError(f"invalid {what} {str(value)[:80]!r}")
    return value


class ResourcesModule(StateTables):
    def __init__(self) -> None:
        self.ctx: Any = None
        self.settings: dict[str, Any] = {}

    # lifecycle ----------------------------------------------------------------------------------------

    def activate(self, ctx: Any) -> None:
        if self.ctx is not None:
            return
        cfg = dict(ctx.config)
        unknown = set(cfg) - {"models_dev_cache", "max_catalog_mb"}
        if unknown:
            raise SignalboxError(f"unknown [modules.resources] setting(s) {sorted(unknown)}")
        cache = cfg.get("models_dev_cache", str(default_models_dev_cache()))
        size = cfg.get("max_catalog_mb", 16)
        if not isinstance(cache, str) or not Path(cache).is_absolute():
            raise SignalboxError("[modules.resources] models_dev_cache must be an absolute path")
        if isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= 32:
            raise SignalboxError("[modules.resources] max_catalog_mb must be an integer from 1 to 32")
        self.settings = {"models_dev_cache": cache, "max_bytes": size << 20}
        state = ctx.state
        text, num = "TEXT", "INTEGER"
        state.create_table(
            "resources",
            [
                ("id", text),
                ("kind", text),
                ("provider", text),
                ("name", text),
                ("state", text),
                ("cost_class", text),
                ("tags", text),
                ("limits", text),
                ("priority", num),
                ("source", text),
                ("updated_at", text),
                ("source_tags", text),
            ],
            primary_key=["id"],
        )
        state.create_table("pools", [("name", text), ("description", text)], primary_key=["name"])
        state.create_table(
            "pool_members",
            [("pool", text), ("resource", text), ("priority", num)],
            primary_key=["pool", "resource"],
        )
        state.create_table("bindings", [("consumer", text), ("pool", text)], primary_key=["consumer"])
        # the operator's short list; a new table because create_table cannot add columns to ``resources``
        state.create_table(
            "listing",
            [
                ("id", text),
                ("good_at", text),
                ("cost_kind", text),
                ("price_input", text),
                ("price_output", text),
                ("listed_at", text),
            ],
            primary_key=["id"],
        )
        state.create_table(
            "imports",
            [("id", text), ("source", text), ("created_at", text), ("diff", text)],
            primary_key=["id"],
        )
        # import_preview replaces the pending import from the same source, so it is not read-only (R1 review)
        read_only = {"list", "show", "pools", "resolve", "check", "results", "listed"}
        params: dict[str, dict[str, type]] = {
            "list": {
                "state": str,
                "cost_class": str,
                "tag": str,
                "pool": str,
                "provider": str,
                "query": str,
                "limit": int,
                "offset": int,
            },
            "show": {"id": str},
            "pools": {},
            "resolve": {"consumer": str},
            "import_preview": {"providers": str, "free_only": bool},
            "import_provider": {"provider": str},
            "import_file": {"path": str},
            "set_state": {"id": str, "state": str},
            "set_priority": {"id": str, "priority": int},
            "tag": {"id": str, "tag": str},
            "untag": {"id": str, "tag": str},
            "pool_create": {"name": str, "description": str},
            "pool_delete": {"name": str},
            "pool_add": {"pool": str, "id": str, "priority": int},
            "pool_remove": {"pool": str, "id": str},
            "bind": {"consumer": str, "pool": str},
            "unbind": {"consumer": str},
            "import_apply": {"import_id": str},
            "import_discard": {"import_id": str},
            "check": {"action": str, "args": str},
            "results": {"since": int, "until": int},  # H6 WP5b
            "listed": {},
            "use_list": {},
            "list_add": {
                "id": str,
                "good_at": str,
                "cost_kind": str,
                "price_input": str,
                "price_output": str,
                "restore": bool,
            },
            "list_edit": {
                "id": str,
                "good_at": str,
                "cost_kind": str,
                "price_input": str,
                "price_output": str,
            },
            "list_remove": {"id": str},
        }
        self.tally = Tally(state)
        for name, spec in params.items():
            handler = self.list_resources if name == "list" else getattr(self, name)
            ctx.register_action(name, handler, params=spec, read_only=name in read_only)
        ctx.register_panel("resources.status", self.summary)
        self.ctx = ctx

    def deactivate(self) -> None:
        self.ctx = None

    def health(self) -> tuple[bool, str]:
        if self.ctx is None:
            return False, "stopped"
        s = self.summary()
        return True, f"{s['resources']} resources, {s['enabled']} enabled, {s['pools']} pools"

    # storage helpers ----------------------------------------------------------------------------------

    def _row(self, row: tuple[Any, ...], effective: bool = True) -> dict[str, Any]:
        """A resource row. ``cost_class`` is the listing's cost kind when one is set, else the catalogue's;
        an import compares with ``effective=False`` so the override never reads as a catalogue change."""
        keys = [c.strip() for c in _COLS.split(",")]
        out = dict(zip(keys, row, strict=True))
        if effective:
            kind = self._q(f"SELECT cost_kind FROM {self._t('listing')} WHERE id = ?", (out["id"],))  # nosec B608
            if kind and kind[0][0]:
                out["cost_class"] = kind[0][0]
        out["user_tags"] = json.loads(out["tags"] or "[]")
        out["source_tags"] = json.loads(out["source_tags"] or "[]")
        out["tags"] = sorted({*out["user_tags"], *out["source_tags"]})
        out["limits"] = json.loads(out["limits"] or "{}")
        if effective:  # the catalogue's price is shown as ``catalogue_price``, not among the limits
            p_in, p_out = out["limits"].pop("price_input", None), out["limits"].pop("price_output", None)
            out["catalogue_price"] = (
                {"input": p_in, "output": p_out} if p_in is not None and p_out is not None else None
            )
            # a paid model's 0 / 0 catalogue price is "unknown", as routing reads it (final review F5)
            out["priced"] = (
                self._price_known(out) if out["cost_class"] == "paid" else out["catalogue_price"] is not None
            )
        return out

    def _get(self, rid: str) -> dict[str, Any]:
        rows = self._q(f"SELECT {_COLS} FROM {self._t('resources')} WHERE id = ?", (rid,))  # nosec B608
        if not rows:
            raise SignalboxError(f"unknown resource {rid[:80]!r}")
        return self._row(rows[0])

    def _pool_exists(self, name: str) -> None:
        if not self._q(f"SELECT 1 FROM {self._t('pools')} WHERE name = ?", (name,)):  # nosec B608
            raise SignalboxError(f"unknown pool {name!r}")

    def _record(self, event: str, **detail: str) -> None:
        self.tally.add("change", event)  # H6 WP5b
        self.ctx.log("resources", event, **detail)
        self.ctx.audit(event, **detail)

    # read-only actions --------------------------------------------------------------------------------

    def summary(self) -> dict[str, Any]:
        t = self._t("resources")
        total = self._q(f"SELECT count(*) FROM {t}")[0][0]  # nosec B608
        enabled = self._q(f"SELECT count(*) FROM {t} WHERE state != 'disabled'")[0][0]  # nosec B608
        pools = self._q(f"SELECT count(*) FROM {self._t('pools')}")[0][0]  # nosec B608
        pending = self._q(f"SELECT id, source, created_at FROM {self._t('imports')} ORDER BY created_at")  # nosec B608
        return {
            "resources": total,
            "enabled": enabled,
            "pools": pools,
            "pending_imports": [{"import_id": i, "source": s, "created_at": c} for i, s, c in pending],
        }

    def list_resources(
        self,
        state: str = "",
        cost_class: str = "",
        tag: str = "",
        pool: str = "",
        provider: str = "",
        query: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        if not 1 <= limit <= 1000 or offset < 0:
            raise SignalboxError("limit must be 1..1000 and offset >= 0")
        t = self._t("resources")
        where, args = [], []
        for column, value in (("state", state), ("cost_class", cost_class), ("provider", provider)):
            if value:
                where.append(f"r.{column} = ?")
                args.append(value)
        if query:
            where.append("(r.id LIKE ? ESCAPE '\\' OR r.name LIKE ? ESCAPE '\\')")
            like = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            args += [like, like]
        if tag:
            where.append("(r.tags LIKE ? ESCAPE '\\' OR r.source_tags LIKE ? ESCAPE '\\')")
            escaped = _check(TAG, tag, "tag").replace("_", "\\_")
            needle = f'%"{escaped}"%'
            args += [needle, needle]
        join = ""
        if pool:
            join = f" JOIN {self._t('pool_members')} m ON m.resource = r.id AND m.pool = ?"
            args.insert(0, pool)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        cols = ", ".join("r." + c.strip() for c in _COLS.split(","))
        sql = f"SELECT {cols} FROM {t} r{join}{clause} ORDER BY r.priority, r.id LIMIT ? OFFSET ?"  # nosec B608
        rows = [self._row(r) for r in self._q(sql, (*args, limit, offset))]
        return {"resources": rows, "count": len(rows), "offset": offset}

    def show(self, id: str) -> dict[str, Any]:
        row = self._get(id)
        sql = f"SELECT pool, priority FROM {self._t('pool_members')} WHERE resource = ? ORDER BY pool"  # nosec B608
        row["pools"] = [{"pool": p, "priority": n} for p, n in self._q(sql, (id,))]
        return row

    def pools(self) -> dict[str, Any]:
        out = []
        for name, description in self._q(f"SELECT name, description FROM {self._t('pools')} ORDER BY name"):  # nosec B608
            members = self._q(f"SELECT count(*) FROM {self._t('pool_members')} WHERE pool = ?", (name,))[0][0]  # nosec B608
            # H6 WP10b: the pool's models in the order they are tried, for the dashboard's registry
            models = [
                {"id": rid, "priority": priority}
                for rid, priority in self._q(
                    f"SELECT resource, priority FROM {self._t('pool_members')} WHERE pool = ? "  # nosec B608
                    "ORDER BY priority, resource",
                    (name,),
                )
            ]
            consumers = [
                c
                for (c,) in self._q(
                    f"SELECT consumer FROM {self._t('bindings')} WHERE pool = ? "  # nosec B608
                    "ORDER BY consumer",
                    (name,),
                )
            ]
            out.append({"name": name, "description": description, "members": members, "consumers": consumers,
                        "models": models})  # fmt: skip
        return {"pools": out}

    def resolve(self, consumer: str) -> dict[str, Any]:
        _check(_CONSUMER, consumer, "consumer")
        bound = self._q(f"SELECT pool FROM {self._t('bindings')} WHERE consumer = ?", (consumer,))  # nosec B608
        if not bound:
            self.tally.add("lookup", "none")  # H6 WP5b
            return {"consumer": consumer, "pool": None, "resources": []}
        pool = bound[0][0]
        cols = ", ".join("r." + c.strip() for c in _COLS.split(","))
        sql = (
            f"SELECT {cols} FROM {self._t('resources')} r JOIN {self._t('pool_members')} m "  # nosec B608
            "ON m.resource = r.id WHERE m.pool = ? AND r.state != 'disabled' "
            "ORDER BY m.priority, r.priority, r.id LIMIT 1000"
        )
        found = [self._row(r) for r in self._q(sql, (pool,))]
        self.tally.add("lookup", "model" if found else "none")
        return {"consumer": consumer, "pool": pool, "resources": found}

    # the short list ----------------------------------------------------------------------------------------

    def _listing(self, rid: str) -> dict[str, str] | None:
        rows = self._q(f"SELECT {_LISTING} FROM {self._t('listing')} WHERE id = ?", (rid,))  # nosec B608
        return dict(zip(_LISTING.split(", "), rows[0], strict=True)) if rows else None

    def _listed_ids(self) -> list[str]:
        """Listed = has a listing row, whatever its state: switching a model off does not free its place."""
        sql = (
            f"SELECT l.id FROM {self._t('listing')} l JOIN {self._t('resources')} r ON r.id = l.id "  # nosec B608
            "ORDER BY l.listed_at, l.id"
        )
        return [str(i) for (i,) in self._q(sql)]

    @staticmethod
    def _price(text: str, what: str) -> str:
        try:
            value = float(text)
        except ValueError:
            value = -1.0
        if not 0 <= value < 1_000_000 or text.strip().lower() in ("nan", "inf", "infinity"):
            raise SignalboxError(f"The {what} price must be a number of US dollars per million tokens.")
        return text.strip()

    def _relabels_paid(self, rid: str, args: dict[str, Any], entry: dict[str, str] | None) -> str:
        """Security review M-1: the new cost kind when a ``list_add`` / ``list_edit`` moves a model the
        catalogue calls paid from paid to a kind that is not (free, subscribed, self-hosted), else "". Such a
        model leaves every paid control: it is not counted toward the daily limit and needs no permission."""
        rows = self._q(f"SELECT cost_class FROM {self._t('resources')} WHERE id = ?", (rid,))  # nosec B608
        if not rows or rows[0][0] != "paid":
            return ""
        before = (entry or {}).get("cost_kind") or "paid"  # the listing's kind, else the catalogue's
        asked = str(args.get("cost_kind") or "")  # none: list_add keeps the catalogue's, list_edit the old
        return asked if before == "paid" and asked in COST_KINDS and asked != "paid" else ""

    def _kind(self, text: str) -> str:
        if text and text not in COST_KINDS:
            raise SignalboxError(f"The cost must be one of {', '.join(COST_KINDS)}.")
        return text

    @staticmethod
    def _price_known(row: dict[str, Any]) -> bool:
        """models.dev lists 0 / 0 for free models; for a paid one that means "unknown", not "costless"."""
        price = row["catalogue_price"]
        return price is not None and bool(price["input"] or price["output"])

    def _store_listing(self, rid: str, good_at: str, kind: str, p_in: str, p_out: str) -> None:
        """Validate and write the listing row (the caller has merged old values with new)."""
        row = self._get(rid)
        if bool(p_in) != bool(p_out):
            raise SignalboxError("Enter both prices, input and output, or neither.")
        sql = f"SELECT cost_class FROM {self._t('resources')} WHERE id = ?"  # nosec B608
        if (kind or str(self._q(sql, (rid,))[0][0])) == "paid" and not p_in and not self._price_known(row):
            raise SignalboxError(NO_PRICE)
        old = self._listing(rid)
        listed_at = old["listed_at"] if old else _now()
        sql = f"INSERT OR REPLACE INTO {self._t('listing')} VALUES (?, ?, ?, ?, ?, ?)"  # nosec B608
        self._q(sql, (rid, good_at[:200], kind, p_in, p_out, listed_at))

    def _default_good_at(self, row: dict[str, Any]) -> str:
        tags = [t for t in row["tags"] if t != "stale"]
        tags.sort(key=lambda t: (_TAG_ORDER.index(t) if t in _TAG_ORDER else len(_TAG_ORDER), t))
        return ", ".join(tags)

    def listed(self) -> dict[str, Any]:
        models = []
        for rid in self._listed_ids():
            row, entry = self._get(rid), self._listing(rid) or {}
            p_in, p_out = entry.get("price_input", ""), entry.get("price_output", "")
            models.append(
                {
                    "id": rid,
                    "provider": row["provider"],
                    "name": row["name"],
                    "good_at": entry.get("good_at", ""),
                    "cost_kind": row["cost_class"],
                    "state": row["state"],
                    "stale": "stale" in row["source_tags"],
                    "price": {"input": float(p_in), "output": float(p_out)}
                    if p_in and p_out
                    else row["catalogue_price"],
                    "limits": row["limits"],
                }
            )
        return {"models": models, "count": len(models), "max": MAX_LISTED}

    def list_add(
        self,
        id: str,
        good_at: str = "",
        cost_kind: str = "",
        price_input: str = "",
        price_output: str = "",
        restore: bool = False,
    ) -> dict[str, Any]:
        """``restore`` puts an entry back exactly as it was (the undo of ``list_edit``): good_at is kept as
        given, even empty, and the model's state is left alone."""
        row = self._get(id)
        already = id in self._listed_ids()
        if not already and len(self._listed_ids()) >= MAX_LISTED:
            raise SignalboxError(f"The list holds {MAX_LISTED} models; remove one first.")
        p_in = self._price(price_input, "input") if price_input else ""
        p_out = self._price(price_output, "output") if price_output else ""
        exact = restore and already
        self._store_listing(
            id,
            good_at.strip() if exact else good_at.strip() or self._default_good_at(row),
            self._kind(cost_kind),
            p_in,
            p_out,
        )
        if not exact:
            self.set_state(id, "auto")
        if (pool := self._binding("main")) and id not in self._members(pool):
            self.pool_add(pool, id)  # W-28: the router already chooses from the list, so the new one joins
        self._record("listed", resource=id)
        return {"listed": id}

    def list_edit(
        self, id: str, good_at: str = "", cost_kind: str = "", price_input: str = "", price_output: str = ""
    ) -> dict[str, Any]:
        old = self._listing(id)
        if old is None or id not in self._listed_ids():
            raise SignalboxError(f"{id} is not on the list.")
        p_in = self._price(price_input, "input") if price_input else old["price_input"]
        p_out = self._price(price_output, "output") if price_output else old["price_output"]
        self._store_listing(
            id, good_at.strip() or old["good_at"], self._kind(cost_kind) or old["cost_kind"], p_in, p_out
        )
        self._record("list_edited", resource=id)
        return {"listed": id}

    def use_list(self) -> dict[str, Any]:
        """W-28: the router chooses only among the models of the pool bound to the main conversation. Put
        every listed model there, creating and binding ``main-models`` when the main conversation has none."""
        listed = self._listed_ids()
        if not listed:
            raise SignalboxError("Your list is empty; add a model first.")
        pool = self._binding("main")
        if pool is None:
            pool = MAIN_POOL
            if not self._q(f"SELECT 1 FROM {self._t('pools')} WHERE name = ?", (pool,)):  # nosec B608
                self.pool_create(pool, "Your list, for the main conversation.")
            self.bind("main", pool)
        members = self._members(pool)
        for rid in listed:
            if rid not in members:
                self.pool_add(pool, rid)
        return {"pool": pool, "models": len(listed)}

    def _own_main_pool(self) -> str | None:
        """The main conversation's pool when nothing else uses it: there, list and pool are the same thing."""
        pool = self._binding("main")
        return pool if pool is not None and self._bound_to(pool) == ["main"] else None

    def _uses(self, rid: str) -> list[str]:
        """Plain-words consumers whose bound pools hold ``rid``."""
        sql = (
            f"SELECT DISTINCT b.consumer FROM {self._t('bindings')} b JOIN {self._t('pool_members')} m "  # nosec B608
            "ON m.pool = b.pool WHERE m.resource = ? ORDER BY b.consumer"
        )
        out = []
        found = {str(c) for (c,) in self._q(sql, (rid,))}
        if self._own_main_pool():
            found.discard("main")  # W-28: taking it off the list takes it out of that pool too
        consumers = sorted(found, key=lambda c: (c == "main", c))
        for consumer in consumers:
            kind, _, name = str(consumer).partition(":")
            if kind == "main":
                out.append("your main conversation")
            elif kind == "subagent":
                out.append(f"the {name[:1].upper()}{name[1:]} subagent")
            else:
                out.append(f"the {name} {kind}")
        return out

    def list_remove(self, id: str) -> dict[str, Any]:
        self._get(id)
        if id not in self._listed_ids():
            raise SignalboxError(f"{id} is not on the list.")
        uses = self._uses(id)
        if uses:
            who = uses[0] if len(uses) == 1 else ", ".join(uses[:-1]) + " and " + uses[-1]
            raise SignalboxError(
                f"{id} is used by {who}, so it can't come off the list. Choose another model there first."
            )
        if (pool := self._own_main_pool()) and id in self._members(pool):
            self.pool_remove(pool, id)
        self.set_state(id, "disabled")
        self._q(f"DELETE FROM {self._t('listing')} WHERE id = ?", (id,))  # nosec B608
        self._record("list_removed", resource=id)
        return {"removed": id}

    # H6 WP9a (ADR-0019): review a registry change before it is applied --------------------------------------

    def _members(self, pool: str) -> dict[str, int]:
        sql = f"SELECT resource, priority FROM {self._t('pool_members')} WHERE pool = ?"  # nosec B608
        return {str(r): int(p) for r, p in self._q(sql, (pool,))}

    def _states(self, ids: list[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for rid in ids:
            rows = self._q(f"SELECT state FROM {self._t('resources')} WHERE id = ?", (rid,))  # nosec B608
            if rows:
                out[rid] = str(rows[0][0])
        return out

    def _bound_to(self, pool: str) -> list[str]:
        sql = f"SELECT consumer FROM {self._t('bindings')} WHERE pool = ? ORDER BY consumer"  # nosec B608
        return [str(c) for (c,) in self._q(sql, (pool,))]

    def _binding(self, consumer: str) -> str | None:
        rows = self._q(f"SELECT pool FROM {self._t('bindings')} WHERE consumer = ?", (consumer,))  # nosec B608
        return str(rows[0][0]) if rows else None

    @staticmethod
    def _empty(pool: str, consumers: list[str]) -> dict[str, str]:
        who = ", ".join(consumers)
        return {
            "severity": "warning", "code": "pool_empty",
            "message": f"Pool {pool} has no model switched on, so the router has nothing to choose for "
                       f"{who}; every request goes out with the model Hermes chose.",
            "fix": f"Switch on a model in {pool} (state auto), or add one that is on.",
        }  # fmt: skip

    def _left_empty(self, pool: str, states: dict[str, str]) -> bool:
        """Would ``pool`` have no member the router may choose, with ``states`` as the members' states?"""
        return not any(s == "auto" for s in states.values())

    def check(self, action: str, args: str) -> dict[str, Any]:
        """What ``action`` with ``args`` would do, what to watch, and how to put the registry back. Reads
        only. An unknown resource or pool is left to the action itself, which says so."""
        try:
            a = json.loads(args) if args else {}
        except ValueError:
            raise SignalboxError("check arguments must be one JSON object") from None
        if not isinstance(a, dict):
            raise SignalboxError("check arguments must be one JSON object")
        findings: list[dict[str, str]] = []
        undo: list[dict[str, Any]] | None = []
        summary = f"{action}."
        rid, pool, consumer = str(a.get("id", "")), str(a.get("pool", "")), str(a.get("consumer", ""))
        if action == "set_state":
            states = self._states([rid])
            old, new = states.get(rid, "?"), str(a.get("state", ""))
            summary = f"Set {rid} from {old} to {new}."
            undo = [{"action": "set_state", "args": {"id": rid, "state": old}}] if rid in states else []
            sql = f"SELECT pool FROM {self._t('pool_members')} WHERE resource = ?"  # nosec B608
            for (member_of,) in self._q(sql, (rid,)):
                consumers = self._bound_to(str(member_of))
                after = {**self._states(list(self._members(str(member_of)))), rid: new}
                if consumers and self._left_empty(str(member_of), after):
                    findings.append(self._empty(str(member_of), consumers))
        elif action == "set_priority":
            row = self._q(f"SELECT priority FROM {self._t('resources')} WHERE id = ?", (rid,))  # nosec B608
            summary = f"Set {rid}'s priority to {a.get('priority')}."
            undo = (
                [{"action": "set_priority", "args": {"id": rid, "priority": int(row[0][0])}}] if row else []
            )
        elif action in ("tag", "untag"):
            tag = str(a.get("tag", ""))
            rows = self._q(f"SELECT tags FROM {self._t('resources')} WHERE id = ?", (rid,))  # nosec B608
            had = bool(rows) and tag in json.loads(rows[0][0] or "[]")
            summary = f"{'Tag' if action == 'tag' else 'Untag'} {rid} {tag}."
            if action == "tag" and not had:
                undo = [{"action": "untag", "args": {"id": rid, "tag": tag}}]
            elif action == "untag" and had:
                undo = [{"action": "tag", "args": {"id": rid, "tag": tag}}]
        elif action == "pool_create":
            name = str(a.get("name", ""))
            summary = f"Create pool {name}."
            undo = [{"action": "pool_delete", "args": {"name": name}}]
        elif action == "pool_delete":
            name = str(a.get("name", ""))
            summary = f"Delete pool {name}."
            desc = self._q(f"SELECT description FROM {self._t('pools')} WHERE name = ?", (name,))  # nosec B608
            undo = [
                {
                    "action": "pool_create",
                    "args": {"name": name, "description": str(desc[0][0]) if desc else ""},
                }
            ]
            undo += [{"action": "pool_add", "args": {"pool": name, "id": r, "priority": p}}
                     for r, p in sorted(self._members(name).items())]  # fmt: skip
        elif action == "pool_add":
            members = self._members(pool)
            summary = f"Add {rid} to pool {pool}."
            if rid in members:
                undo = [{"action": "pool_add", "args": {"pool": pool, "id": rid, "priority": members[rid]}}]
            else:
                undo = [{"action": "pool_remove", "args": {"pool": pool, "id": rid}}]
            if self._states([rid]).get(rid) == "disabled":
                findings.append(
                    {
                        "severity": "info",
                        "code": "switched_off",
                        "fix": "",
                        "message": f"{rid} is switched off; it is used only after you switch it on.",
                    }
                )
        elif action == "pool_remove":
            members = self._members(pool)
            summary = f"Remove {rid} from pool {pool}."
            undo = (
                [{"action": "pool_add", "args": {"pool": pool, "id": rid, "priority": members[rid]}}]
                if rid in members
                else []
            )
            consumers = self._bound_to(pool)
            after = self._states([m for m in members if m != rid])
            if rid in members and consumers and self._left_empty(pool, after):
                findings.append(self._empty(pool, consumers))
        elif action == "bind":
            bound = self._binding(consumer)
            summary = f"Bind {consumer} to pool {pool}."
            undo = ([{"action": "bind", "args": {"consumer": consumer, "pool": bound}}] if bound
                    else [{"action": "unbind", "args": {"consumer": consumer}}])  # fmt: skip
            if self._left_empty(pool, self._states(list(self._members(pool)))):
                findings.append(self._empty(pool, [consumer]))
        elif action == "use_list":
            bound = self._binding("main")
            pool = bound or MAIN_POOL
            members = self._members(pool)
            missing = [r for r in self._listed_ids() if r not in members]
            summary = "Let Signalbox choose from your list."
            undo = [] if bound else [{"action": "unbind", "args": {"consumer": "main"}}]
            undo += [{"action": "pool_remove", "args": {"pool": pool, "id": r}} for r in missing]
            if not bound and not self._q(f"SELECT 1 FROM {self._t('pools')} WHERE name = ?", (pool,)):  # nosec B608
                undo.append({"action": "pool_delete", "args": {"name": pool}})
        elif action == "unbind":
            bound = self._binding(consumer)
            summary = f"Unbind {consumer}."
            undo = [{"action": "bind", "args": {"consumer": consumer, "pool": bound}}] if bound else []
            if bound:
                findings.append({"severity": "info", "code": "unbound", "fix": "",
                                 "message": f"The router stops choosing models for {consumer}; its "
                                            "requests go out with the model Hermes chose."})  # fmt: skip
        elif action in ("list_add", "list_edit", "list_remove"):
            entry = self._listing(rid) if rid in self._listed_ids() else None
            was = (
                {
                    "id": rid,
                    "good_at": entry["good_at"],
                    "cost_kind": entry["cost_kind"],
                    "price_input": entry["price_input"],
                    "price_output": entry["price_output"],
                }
                if entry
                else None
            )
            if action == "list_add":
                summary = f"Put {rid} on the list."
                undo = (
                    [{"action": "list_add", "args": was}]
                    if was
                    else [{"action": "list_remove", "args": {"id": rid}}]
                )
            elif action == "list_edit":
                summary = f"Change {rid}'s entry on the list."
                undo = [{"action": "list_add", "args": {**was, "restore": True}}] if was else []
            if action in ("list_add", "list_edit") and (moved := self._relabels_paid(rid, a, entry)):
                findings.append({"severity": "warning", "code": "relabel_paid", "fix": "",
                                 "message": "This model costs money at its provider. Marked as "
                                            f"{moved}, Signalbox won't count it toward your daily limit "
                                            "or ask before using it."})  # fmt: skip
            if action == "list_remove":
                summary = f"Take {rid} off the list."
                undo = [{"action": "list_add", "args": was}] if was else []
                if uses := self._uses(rid):
                    findings.append({"severity": "warning", "code": "in_use", "fix": "",
                                     "message": f"{rid} is used by {', '.join(uses)}, so it can't come off "
                                                "the list until they use another model."})  # fmt: skip
        elif action == "import_apply":
            summary = "Apply the staged import."
            undo = None
            findings.append({"severity": "info", "code": "no_undo", "fix": "",
                             "message": "An import cannot be undone from Signalbox. Models it adds "
                                        "arrive switched off; a model whose cost class changes and "
                                        "was on (auto) is set to manual."})  # fmt: skip
        elif action == "import_provider":
            provider = str(a.get("provider") or "")
            valid = bool(_PROVIDER_ID.match(provider))  # an invalid id is left to the action, which says so
            try:
                found = self._provider_models(provider) if valid else []
            except SignalboxError:
                found = []
            if not valid:
                undo, summary = None, "Load one provider's models from models.dev."
            elif not found:
                undo = None
                summary = f"Load the models of {provider} from models.dev."
                findings.append({"severity": "critical", "code": "not_listed", "fix": "",
                                 "message": _NOT_LISTED.format(provider=provider)})  # fmt: skip
            else:
                undo = None
                n = len(found)
                summary = (
                    f"Load {n} model{'' if n == 1 else 's'} of {provider} from models.dev, switched off."
                )
                findings.append({"severity": "info", "code": "no_undo", "fix": "",
                                 "message": "An import cannot be undone from Signalbox. Models it adds "
                                            "arrive switched off; a model whose cost class changes and "
                                            "was on (auto) is set to manual."})  # fmt: skip
        elif action in ("import_preview", "import_file", "import_discard"):
            summary = "Stage or drop an import for review; the registry itself does not change."
        else:
            undo = None
        return {"summary": summary, "findings": findings, "undo": undo}

    def import_preview(self, providers: str = "", free_only: bool = False) -> dict[str, Any]:
        """Preview an import from the configured models.dev cache (no path). Operator-only: it replaces the
        pending import (H1 C-11)."""
        doc = self.ctx.fs.read_json(self.settings["models_dev_cache"], max_bytes=self.settings["max_bytes"])
        wanted = {p.strip() for p in providers.split(",") if p.strip()}
        return self._stage("models.dev", from_models_dev(doc, providers=wanted, free_only=free_only))

    def import_file(self, path: str) -> dict[str, Any]:
        """Preview an import from a catalog file. Human-only: the path is chosen by the operator."""
        incoming = from_file(self.ctx.fs.read_json(path, max_bytes=self.settings["max_bytes"]))
        digest = hashlib.sha256(str(Path(path).resolve()).encode("utf-8")).hexdigest()[:12]
        return self._stage(f"file:{digest}:{Path(path).name[:60]}", incoming)

    def _provider_models(self, provider: str) -> list[dict[str, Any]]:
        """W-6: the models.dev rows of one provider (empty when models.dev does not list it)."""
        if not _PROVIDER_ID.match(provider):
            raise SignalboxError("provider must be a provider id: lower-case letters, digits, . _ -")
        doc = self.ctx.fs.read_json(self.settings["models_dev_cache"], max_bytes=self.settings["max_bytes"])
        found = from_models_dev(doc, providers={provider}, free_only=False)
        return [r for r in found if r.get("provider") == provider]

    def import_provider(self, provider: str) -> dict[str, Any]:
        """W-6: load one provider's models from models.dev in one reviewed step, switched off. Only that
        provider's rows are compared, so other providers' rows are never marked stale. Operator-only."""
        incoming = self._provider_models(provider)
        if not incoming:
            raise SignalboxError(_NOT_LISTED.format(provider=provider))
        staged = self._stage("models.dev", incoming, provider=provider)
        done = self.import_apply(staged["import_id"])
        return {
            "provider": provider,
            **{k: staged[k] for k in ("added", "changed", "removed")},
            "applied": done,
        }

    def _stage(self, label: str, incoming: list[dict[str, Any]], provider: str = "") -> dict[str, Any]:
        """Store the diff against rows from the same source (and ``provider``, when given). One pending import
        per source: a new preview replaces the previous one, so an old snapshot can never be applied over a
        newer one."""
        t = self._t("resources")
        existing: dict[str, dict[str, Any]] = {}
        offset = 0
        while True:
            if provider:
                sql = (
                    f"SELECT {_COLS} FROM {t} WHERE source = ? AND provider = ? ORDER BY id LIMIT ? OFFSET ?"  # nosec B608
                )
                page = self._q(sql, (label, provider, 1000, offset))
            else:
                sql = f"SELECT {_COLS} FROM {t} WHERE source = ? ORDER BY id LIMIT ? OFFSET ?"  # nosec B608
                page = self._q(sql, (label, 1000, offset))
            existing.update(
                {r["id"]: {**r, "tags": r["source_tags"]} for r in (self._row(p, False) for p in page)}
            )
            if len(page) < 1000:
                break
            offset += 1000
        changes = diff(existing, incoming)
        imports = self._t("imports")
        self._q(f"DELETE FROM {imports} WHERE source = ?", (label,))  # nosec B608
        if self._q(f"SELECT count(*) FROM {imports}")[0][0] >= MAX_PENDING:  # nosec B608
            raise SignalboxError(f"{MAX_PENDING} imports are pending; apply or discard one first")
        import_id = _random.token_hex(6)
        row = (import_id, label, _now(), json.dumps(changes))
        self._q(f"INSERT INTO {imports} VALUES (?, ?, ?, ?)", row)  # nosec B608
        counts = {k: len(changes[k]) for k in ("added", "changed", "removed")}
        sample = {
            "added": [r["id"] for r in changes["added"][:10]],
            "changed": [c["id"] for c in changes["changed"][:10]],
            "removed": changes["removed"][:10],
        }
        # Cost-class changes decide what is free to route: list every one, and apply them as "manual" so a
        # human re-enables the resource (R1 review).
        cost = [
            {"id": c["id"], "from": c["before"].get("cost_class"), "to": c["after"].get("cost_class")}
            for c in changes["changed"]
            if c["before"].get("cost_class") != c["after"].get("cost_class")
        ]
        return {"import_id": import_id, "source": label, **counts, "sample_ids": sample, "cost_changes": cost}

    # human-only actions -------------------------------------------------------------------------------

    def set_state(self, id: str, state: str) -> dict[str, Any]:
        if state not in STATES:
            raise SignalboxError(f"state must be one of {list(STATES)}")
        self._get(id)
        sql = f"UPDATE {self._t('resources')} SET state = ?, updated_at = ? WHERE id = ?"  # nosec B608
        self._q(sql, (state, _now(), id))
        self._record("state_set", resource=id, state=state)
        return {"id": id, "state": state}

    def set_priority(self, id: str, priority: int) -> dict[str, Any]:
        if not -1_000_000 <= priority <= 1_000_000:
            raise SignalboxError("priority must be between -1000000 and 1000000")
        self._get(id)
        sql = f"UPDATE {self._t('resources')} SET priority = ?, updated_at = ? WHERE id = ?"  # nosec B608
        self._q(sql, (priority, _now(), id))
        self._record("priority_set", resource=id, priority=str(priority))
        return {"id": id, "priority": priority}

    def _set_tags(self, rid: str, tags: list[str]) -> None:
        self._q(
            f"UPDATE {self._t('resources')} SET tags = ?, updated_at = ? WHERE id = ?",  # nosec B608
            (json.dumps(sorted(set(tags))), _now(), rid),
        )

    def tag(self, id: str, tag: str) -> dict[str, Any]:
        row = self._get(id)
        self._set_tags(id, [*row["user_tags"], _check(TAG, tag, "tag")])
        return self._get(id)

    def untag(self, id: str, tag: str) -> dict[str, Any]:
        row = self._get(id)
        self._set_tags(id, [t for t in row["user_tags"] if t != tag])
        return self._get(id)

    def pool_create(self, name: str, description: str = "") -> dict[str, Any]:
        _check(_POOL, name, "pool name")
        if self._q(f"SELECT 1 FROM {self._t('pools')} WHERE name = ?", (name,)):  # nosec B608
            raise SignalboxError(f"pool {name!r} exists")
        self._q(f"INSERT INTO {self._t('pools')} VALUES (?, ?)", (name, description[:200]))  # nosec B608
        self._record("pool_created", pool=name)
        return {"pool": name}

    def pool_delete(self, name: str) -> dict[str, Any]:
        self._pool_exists(name)
        if self._q(f"SELECT 1 FROM {self._t('bindings')} WHERE pool = ?", (name,)):  # nosec B608
            raise SignalboxError(f"pool {name!r} is bound to consumers; unbind them first")
        self._q(f"DELETE FROM {self._t('pool_members')} WHERE pool = ?", (name,))  # nosec B608
        self._q(f"DELETE FROM {self._t('pools')} WHERE name = ?", (name,))  # nosec B608
        self._record("pool_deleted", pool=name)
        return {"pool": name, "deleted": True}

    def pool_add(self, pool: str, id: str, priority: int = 100) -> dict[str, Any]:
        self._pool_exists(pool)
        self._get(id)
        self._q(f"INSERT OR REPLACE INTO {self._t('pool_members')} VALUES (?, ?, ?)", (pool, id, priority))  # nosec B608
        self._record("pool_member_added", pool=pool, resource=id)
        return {"pool": pool, "id": id, "priority": priority}

    def pool_remove(self, pool: str, id: str) -> dict[str, Any]:
        self._q(f"DELETE FROM {self._t('pool_members')} WHERE pool = ? AND resource = ?", (pool, id))  # nosec B608
        self._record("pool_member_removed", pool=pool, resource=id)
        return {"pool": pool, "id": id, "removed": True}

    def bind(self, consumer: str, pool: str) -> dict[str, Any]:
        _check(_CONSUMER, consumer, "consumer")
        self._pool_exists(pool)
        self._q(f"INSERT OR REPLACE INTO {self._t('bindings')} VALUES (?, ?)", (consumer, pool))  # nosec B608
        self._record("bound", consumer=consumer, pool=pool)
        return {"consumer": consumer, "pool": pool}

    def unbind(self, consumer: str) -> dict[str, Any]:
        self._q(f"DELETE FROM {self._t('bindings')} WHERE consumer = ?", (consumer,))  # nosec B608
        self._record("unbound", consumer=consumer)
        return {"consumer": consumer, "pool": None}

    def _pending(self, import_id: str) -> tuple[str, dict[str, Any]]:
        _check(_IMPORT_ID, import_id, "import id")
        rows = self._q(f"SELECT source, diff FROM {self._t('imports')} WHERE id = ?", (import_id,))  # nosec B608
        if not rows:
            raise SignalboxError(f"no pending import {import_id!r}")
        return str(rows[0][0]), json.loads(rows[0][1])

    def import_apply(self, import_id: str) -> dict[str, Any]:
        source, changes = self._pending(import_id)
        t, now = self._t("resources"), _now()
        for r in changes["added"]:
            if self._q(f"SELECT 1 FROM {t} WHERE id = ?", (r["id"],)):  # nosec B608
                continue  # added meanwhile by another source; leave it alone
            self._q(
                f"INSERT INTO {t} VALUES (?, ?, ?, ?, 'disabled', ?, '[]', ?, 100, ?, ?, ?)",  # nosec B608
                (
                    r["id"],
                    r["kind"],
                    r["provider"],
                    r["name"],
                    r["cost_class"],
                    json.dumps(r["limits"]),
                    source,
                    now,
                    json.dumps(r["tags"]),
                ),
            )
        for c in changes["changed"]:
            after = c["after"]
            if c["before"].get("cost_class") != after["cost_class"]:
                sql = f"UPDATE {t} SET state = 'manual' WHERE id = ? AND source = ? AND state = 'auto'"  # nosec B608
                self._q(sql, (c["id"], source))
            self._q(
                f"UPDATE {t} SET kind = ?, provider = ?, name = ?, cost_class = ?, source_tags = ?, "  # nosec B608
                "limits = ?, updated_at = ? WHERE id = ? AND source = ?",
                (
                    after["kind"],
                    after["provider"],
                    after["name"],
                    after["cost_class"],
                    json.dumps(after["tags"]),
                    json.dumps(after["limits"]),
                    now,
                    c["id"],
                    source,
                ),
            )
        for rid in changes["removed"]:  # catalog-side marker; cleared when the source lists the row again
            row = self._q(f"SELECT source_tags FROM {t} WHERE id = ? AND source = ?", (rid, source))  # nosec B608
            if row:
                tags = json.dumps(sorted({*json.loads(row[0][0] or "[]"), "stale"}))
                sql = f"UPDATE {t} SET source_tags = ?, updated_at = ? WHERE id = ?"  # nosec B608
                self._q(sql, (tags, now, rid))
        self._q(f"DELETE FROM {self._t('imports')} WHERE id = ?", (import_id,))  # nosec B608
        counts = {k: len(changes[k]) for k in ("added", "changed", "removed")}
        self._record(
            "import_applied", import_id=import_id, source=source, **{k: str(v) for k, v in counts.items()}
        )
        return {"import_id": import_id, "source": source, **counts}

    def import_discard(self, import_id: str) -> dict[str, Any]:
        self._pending(import_id)
        self._q(f"DELETE FROM {self._t('imports')} WHERE id = ?", (import_id,))  # nosec B608
        self.tally.add("change", "import_discarded")
        return {"import_id": import_id, "discarded": True}

    def results(self, since: int, until: int) -> dict[str, Any]:
        """H6 WP5b (ADR-0018): lookups over the period (the router's requests and its readiness checks ask
        ``resolve``) and how many found no model, the imports applied and discarded, the other registry
        changes, and what is switched on and bound now. The standard is met when every lookup found a
        model."""
        if until < since:
            raise SignalboxError("until must not be before since")
        counts = self.tally.between(since, until)
        lookups = Tally.keys(counts, "lookup")
        n, none = sum(lookups.values()), lookups.get("none", 0)
        changes = Tally.keys(counts, "change")
        applied, discarded = changes.get("import_applied", 0), changes.get("import_discarded", 0)
        other = sum(v for k, v in changes.items() if k not in ("import_applied", "import_discarded"))
        on = int(self._q(f"SELECT count(*) FROM {self._t('resources')} WHERE state != 'disabled'")[0][0])  # nosec B608
        bound = int(self._q(f"SELECT count(DISTINCT pool) FROM {self._t('bindings')}")[0][0])  # nosec B608
        if not n:
            summary = "No model was looked up in this period."
        elif none:
            summary = (
                f"{plural(n, 'lookup')}, {none} with no model to offer (no pool bound, or no model "
                "switched on in it)."
            )
        else:
            summary = f"{plural(n, 'lookup')}, each found a model."
        summary += f" {plural(on, 'model')} switched on now, {plural(bound, 'pool')} in use."
        return results_answer(
            summary,
            None if not n else none == 0,
            [
                ("Lookups", n, ""),
                ("Lookups with no model", none, ""),
                ("Imports applied", applied, ""),
                ("Imports discarded", discarded, ""),
                ("Other registry changes", other, ""),
                ("Models switched on now", on, ""),
                ("Pools in use now", bound, ""),
            ],
            [
                {
                    "title": "Registry changes",
                    "columns": ["Change", "Times"],
                    "rows": [[k, v] for k, v in sorted(changes.items())],
                }
            ]
            if changes
            else None,
        )


__all__ = ["ID", "ResourcesModule"]
