"""Support for the dashboard backend (``dashboard/plugin_api.py``), kept in the package so it is typed and
unit-tested without FastAPI (H4 R1-F10, R1-F11).

The dashboard runs in Hermes's web server process, which has no ``PluginContext``. It finds the agent
plugin's data directory with the same names Hermes uses to build ``ctx.state``
(``hermes_cli.plugins_state.PluginState``, published plugin API) and the same precedence as the adapter's
core (``paths.resolve_data_dir``). Up to v1.0.2 it used ``plugin_data_dir(<plugin name>)`` from
``plugins.plugin_storage``: a different directory than the plugin's
(``plugin-data/agent-plugin-signalbox-<digest>``), and one that the call creates.
"""

from __future__ import annotations

import functools
import os
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, ParamSpec, TypeVar, cast

from hermes_signalbox import labels, present
from hermes_signalbox.errors import SignalboxError
from hermes_signalbox.legacy import legacy_env
from hermes_signalbox.paths import ENV_VAR, resolve_data_dir

PLUGIN_ID = "signalbox"
HEALTH_MAX = 120  # characters of the Health cell


_P = ParamSpec("_P")
_R = TypeVar("_R")


def _cleaned(view: Callable[_P, _R]) -> Callable[_P, _R]:
    """What a view function returns goes to the page, and holds text that modules wrote: it leaves
    without control or format characters (direction overrides, escape sequences, zero-width)."""

    @functools.wraps(view)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        return cast(_R, present.clean(view(*args, **kwargs)))

    return wrapper


def configured_data_dir(config: Mapping[str, Any]) -> Path | None:
    """The plugin's ``data_dir`` setting in Hermes's configuration, read the way ``PluginContext.get_config``
    reads it: ``plugins.entries.signalbox.settings.data_dir``, then the legacy ``config`` subtree."""
    plugins = config.get("plugins")
    entries = plugins.get("entries") if isinstance(plugins, Mapping) else None
    entry = entries.get(PLUGIN_ID) if isinstance(entries, Mapping) else None
    if not isinstance(entry, Mapping):
        return None
    for subtree in ("settings", "config"):
        section = entry.get(subtree)
        if isinstance(section, Mapping) and "data_dir" in section:
            value = section["data_dir"]
            return Path(value) if isinstance(value, str) and value else None
    return None


def _hermes_config() -> Mapping[str, Any]:
    """Hermes's configuration, or nothing outside Hermes (then no setting can name a directory)."""
    try:
        import hermes_cli.config as config  # type: ignore[import-not-found,unused-ignore]
    except ImportError:
        return {}
    load = getattr(config, "load_config_readonly", None) or config.load_config
    loaded = load()
    return loaded if isinstance(loaded, Mapping) else {}


def _plugin_state_dir() -> Path:
    from hermes_cli.plugins_state import PluginState  # type: ignore[import-not-found,unused-ignore]

    return Path(PluginState(PLUGIN_ID).data_dir)


def data_dir() -> Path:
    """The data directory the Signalbox plugin uses in this Hermes profile. Creates nothing."""
    configured = configured_data_dir(_hermes_config())
    try:
        needs_plugin_dir = configured is None and not legacy_env(os.environ, "DATA_DIR")[0]
        hermes_dir = _plugin_state_dir() if needs_plugin_dir else None
    except ImportError as exc:
        raise SignalboxError(
            f"this Hermes does not publish the plugin data directory; set {ENV_VAR} for the dashboard"
        ) from exc
    return resolve_data_dir(configured=configured, hermes_dir=hermes_dir)


def health_cell(result: object) -> str:
    """The Health column for one ``module health`` result."""
    if not isinstance(result, Mapping):
        return "unknown"
    if result.get("ok") is True:
        return "ok"
    detail = str(result.get("detail") or "").strip()
    text = f"failing: {detail}" if detail else "failing"
    return text[:HEALTH_MAX]


def rows_with_health(
    rows: Sequence[Mapping[str, Any]], health: Callable[[str], object]
) -> list[dict[str, Any]]:
    """``module list`` rows with a ``health`` cell: the check's result for running modules, empty for the
    others (nothing runs to check). A check that errors shows ``unknown`` and leaves the list intact."""
    out: list[dict[str, Any]] = []
    for row in rows:
        cell = ""
        if row.get("status") == "active":
            try:
                cell = health_cell(health(str(row.get("id", ""))))
            except Exception:  # the list must still render; the cell says the check did not answer
                cell = "unknown"
        out.append({**row, "health": cell})
    return out


_DETAILS = ("summary", "license", "source", "links", "based_on", "update", "effects")


@_cleaned
def module_rows(
    rows: Sequence[Mapping[str, Any]], show: Callable[[str], object], health: Callable[[str], object]
) -> list[dict[str, Any]]:
    """The rows of the Modules view (H5 WP3; #206, #210): ``module list`` rows with the Health cell, the
    state in plain words, and each module's description, source, links and last known update state from
    ``module show``. A ``show`` call that errors leaves the row in the table without the details."""
    out: list[dict[str, Any]] = []
    for row in rows_with_health(rows, health):
        try:
            shown = show(str(row.get("id", "")))
        except Exception:  # the table must still render
            shown = None
        detail = shown if isinstance(shown, Mapping) else {}
        raw = detail.get("update")
        update: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        out.append({
            **row,
            "summary": str(detail.get("summary") or ""),
            "license": str(detail.get("license") or ""),
            "source": dict(detail["source"]) if isinstance(detail.get("source"), Mapping) else {},
            "links": dict(detail["links"]) if isinstance(detail.get("links"), Mapping) else {},
            "based_on": [dict(b) for b in detail.get("based_on") or () if isinstance(b, Mapping)],
            "update": dict(update),
            "update_text": labels.update_state(update),
            "state": labels.module_state(row),
            # H6 WP3: what Start and Stop change, shown before the operator confirms either in the list
            "effects": dict(detail["effects"]) if isinstance(detail.get("effects"), Mapping) else {},
        })  # fmt: skip
    return out


# H5 WP4 (#207, #208): the Reports and Inbox views ---------------------------------------------------------

_FIELD = re.compile(r"([a-z_][a-z0-9_.]*)=(\S.*)\Z")
_ORDER = {"failed": 0, "active": 1}


def _permission(capability: str) -> str:
    names = [c.strip() for c in capability.split(",") if c.strip()]
    return ", ".join(f"{labels.capability(c)} ({c})" for c in names)


def _plain(value: object) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list | tuple):
        return ", ".join(_plain(v) for v in value)
    return str(value)


def _lines(data: Mapping[str, Any], prefix: str = "") -> list[str]:
    """``key: value`` lines for a person: words instead of snake_case, nothing for an empty value."""
    out: list[str] = []
    for key, value in data.items():
        name = prefix + str(key).replace("_", " ")
        if value is None or value == "" or value == [] or value == {}:
            continue
        if isinstance(value, Mapping):
            out += _lines(value, f"{name}, ")
        else:
            out.append(f"{name}: {_plain(value)}")
    return out


def _records(value: object) -> list[Mapping[str, Any]]:
    return [r for r in value if isinstance(r, Mapping)] if isinstance(value, list) else []


@_cleaned
def report_view(report: object) -> dict[str, Any]:
    """What the Reports view lays out for one ``report show`` result: sentences and labels instead of audit
    records and ids, repeats counted, newest first. Chain hashes and raw records stay in the report itself."""
    if not isinstance(report, Mapping):
        return {}
    kind = report.get("kind")
    if kind == "health":
        rows = sorted(
            _records(report.get("modules")),
            key=lambda m: (_ORDER.get(str(m.get("status")), 2), str(m.get("id"))),
        )
        return {
            "rows": [
                {
                    "id": str(m.get("id", "")),
                    "state": labels.module_state(m),
                    "detail": str(m.get("error") or ""),
                    "needs": [_permission(str(c)) for c in m.get("missing_grants") or ()],
                }
                for m in rows
            ]
        }
    if kind == "usage":
        sections = []
        for name, data in report.items():
            if (
                name in ("kind", "purpose", "summary")
                or not isinstance(data, Mapping)
                or "unavailable" in data
            ):
                continue
            sections.append({"name": str(name), "lines": _lines(data)})
        return {"sections": sections}
    if kind == "security":
        grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
        for r in reversed(_records(report.get("recent_denials"))):  # newest first
            detail = r.get("detail")
            capability = str(detail.get("capability", "")) if isinstance(detail, Mapping) else ""
            what = labels.action(str(r.get("action", "")))
            key = (str(r.get("module", "")), what, capability)
            if key in grouped:
                grouped[key]["count"] += 1
                continue
            grouped[key] = {
                "when": str(r.get("ts", "")),
                "who": labels.actor(str(r.get("actor", ""))),
                "module": key[0],
                "what": what,
                "permission": _permission(capability),
                "count": 1,
            }
        audit = report.get("audit")
        return {
            "audit_ok": bool(isinstance(audit, Mapping) and audit.get("ok")),
            "rows": list(grouped.values()),
        }
    if kind == "changes":
        out: list[dict[str, Any]] = []
        for r in reversed(_records(report.get("changes"))):
            who, what = labels.actor(str(r.get("actor", ""))), labels.sentence(r)
            if out and (out[-1]["who"], out[-1]["what"]) == (who, what):
                out[-1]["count"] += 1  # the same change repeated back to back
                continue
            out.append({"when": str(r.get("ts", "")), "who": who, "what": what, "count": 1})
        return {"rows": out}
    return {}


def _fields(detail: str) -> list[dict[str, str]]:
    """``key=value, key=value`` (how module events are stored) as labelled fields; anything else is text."""
    parts = [part for part in detail.split(", ") if part]
    matches = [_FIELD.match(part) for part in parts]
    if not parts or not all(matches):
        return []
    return [
        {"label": m.group(1).replace("_", " ").replace(".", " ").capitalize(), "value": m.group(2)}
        for m in matches
        if m is not None
    ]


@_cleaned
def inbox_view(result: object) -> dict[str, Any]:
    """The Inbox view for one ``inbox list`` result: the items as stored, plus ``groups`` (identical notices
    merged with a count, newest first, severity and detail fields labelled) and the number still open."""
    raw = result.get("items") if isinstance(result, Mapping) else None
    items = [dict(i) for i in raw if isinstance(i, Mapping)] if isinstance(raw, list) else []
    groups: dict[tuple[str, ...], dict[str, Any]] = {}
    for item in items:
        key = tuple(str(item.get(k, "")) for k in ("module", "type", "severity", "title", "detail", "state"))
        at = item.get("at") if isinstance(item.get("at"), int | float) else 0.0
        if key in groups:
            groups[key]["ids"].append(str(item.get("id", "")))
            groups[key]["count"] += 1
            groups[key]["at"] = max(groups[key]["at"], at)
            continue
        severity = labels.SEVERITIES.get(key[2])
        fields = _fields(key[4])
        groups[key] = {
            "ids": [str(item.get("id", ""))],
            "count": 1,
            "at": at,
            "module": key[0],
            "severity": key[2],
            "severity_label": severity.label if severity else key[2],
            "severity_meaning": severity.meaning if severity else "",
            "title": key[3] or key[1],
            "state": key[5],
            "text": "" if fields else key[4],
            "fields": fields,
        }
    ordered = sorted(groups.values(), key=lambda g: -float(g["at"]))
    return {"items": items, "groups": ordered, "open": sum(1 for i in items if i.get("state") == "open")}


# H6 WP3 (ADR-0016, V-1, V-2, V-6, V-10): the module screen and the core screen ------------------------------
# Five sections in the ADR-0016 order: configuration, controls, status, results, log and report. Privileged
# changes (grants, installs, updates, removal, configuration) stay commands to copy (Q-SY-H6-TBV-1, 2a).

PREFIX = "hermes signalbox "  # the dashboard runs inside Hermes, so commands use the Hermes form
CHAT = "/signalbox "
SECTIONS = (
    ("configuration", "Configuration"),
    ("controls", "Controls"),
    ("status", "Status"),
    ("results", "Results"),
    ("log", "Log and report"),
)
REPORT_KINDS = ("health", "usage", "security", "changes")
RESTART_NOTE = "A change takes effect when Hermes (or the Signalbox daemon) restarts."
# H6 WP10a (ADR-0019, Q-SY-H6-WP9b3-1): a module setting changed here is checked first, and a running module
# restarts to use it
CHANGE_NOTE = (
    "Change a value below and press Check: nothing changes until you apply what the check found. A running "
    "module restarts to use a new value."
)


def _edit(s: Mapping[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """How the module screen edits one declared setting: the kind of field and the value it starts with, or
    no field and why (a sensitive setting stays a hand edit, so its value is never sent through the page)."""
    if s.get("sensitive"):
        return None, "Sensitive: set it in config.toml by hand, so its value never passes through this page."
    kind, value = str(s.get("type") or ""), s.get("value")
    if kind == "boolean":
        return {"kind": "boolean", "value": "true" if value is True else "false"}, ""
    if kind == "integer":
        edit: dict[str, Any] = {"kind": "number", "value": "" if value is None else str(value)}
        for bound in ("minimum", "maximum"):
            if s.get(bound) is not None:
                edit[bound] = s[bound]
        return edit, ""
    if kind == "list":
        return {"kind": "list", "value": ", ".join(str(v) for v in _list(value))}, ""
    if s.get("choices"):
        return {
            "kind": "choice",
            "value": str(value or ""),
            "choices": [str(c) for c in _list(s["choices"])],
        }, ""
    if kind == "string":
        return {"kind": "text", "value": "" if value is None else str(value)}, ""
    return None, "This setting's type is not known to this page: change it at a terminal."


def _permissions(show: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The capabilities the module's manifest requests, each with its label and whether it is granted."""
    granted = {str(c) for c in _list(show.get("granted"))}
    return [
        {"capability": str(c), "label": labels.capability(str(c)), "granted": str(c) in granted}
        for c in _list(show.get("requested"))
    ]


def _map(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: object) -> list[Any]:
    return list(value) if isinstance(value, list | tuple) else []


def _text(value: object) -> str:
    return present._inline("", value, None)


def _count(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _error_text(value: object) -> str:
    return str(value)[:300] if isinstance(value, BaseException) else ""


@_cleaned
def panel_view(data: object, module_id: str) -> dict[str, Any]:
    """One panel or read-only action result as the page shows it: summary, labelled fields, tables."""
    return present.panel_parts(data, module_id)


def _action_row(module_id: str, a: Mapping[str, Any], running: bool) -> dict[str, Any]:
    args = [x for x in _list(a.get("args")) if isinstance(x, Mapping)]
    command = str(a.get("command") or f"module action {module_id} --action {a.get('name', '')}")
    form = False
    if a.get("model") is None:
        reason = (
            "The module does not say whether this action changes anything: run it from a terminal or in chat."
        )
    elif a.get("changes_state"):
        # H6 WP10a (ADR-0019): a change action is a form whose values become a pending change, checked
        # and applied like any other
        form = running
        reason = "" if running else "The module is not running."
    elif not a.get("model"):
        reason = "Not open to the dashboard: run it from a terminal or in chat."
    elif any(x.get("required") for x in args):
        reason = "Needs values: run it from a terminal or in chat."
    elif not running:
        reason = "The module is not running."
    else:
        reason = ""
    return {
        "name": str(a.get("name", "")),
        "meaning": str(a.get("meaning") or ""),
        "changes_state": a.get("changes_state"),
        "args": [{k: x.get(k) for k in ("name", "type", "meaning", "required")} for x in args],
        "command": PREFIX + command,
        "chat": CHAT + command,
        "button": not reason and not form,
        "form": form,
        "reason": reason,
    }


def _lifecycle(module_id: str, show: Mapping[str, Any], running: bool) -> dict[str, Any]:
    effects = _map(show.get("effects"))
    start = str(effects.get("start") or "its hooks, schedules and actions become active.")
    stop = str(effects.get("stop") or "its hooks, schedules and actions end until it starts again.")
    if running:
        start_reason = "Already running."
    elif show.get("mode") == "disabled":
        start_reason = "Start mode is Disabled: set it to Manual or Auto first."
    elif _list(show.get("missing_grants")):
        start_reason = "Needs permissions first; grant them from a terminal (commands below)."
    else:
        start_reason = ""
    mode = str(show.get("mode") or "")
    label = labels.MODES.get(mode)
    return {
        "running": running,
        "mode": mode,
        "mode_text": label.label if label else mode,
        "start": {
            "allowed": not start_reason,
            "reason": start_reason,
            "effect": f"Starting {module_id}: {start}",
        },
        "stop": {
            "allowed": running,
            "reason": "" if running else "Not running.",
            "effect": f"Stopping {module_id}: {stop}",
        },
    }


def _privileged(module_id: str, show: Mapping[str, Any]) -> list[dict[str, str]]:
    out = [
        {"what": "Every action with the values it takes", "command": PREFIX + f"module actions {module_id}"}
    ]
    for cap in _list(show.get("missing_grants")):
        out.append(
            {
                "what": f"Grant: {labels.capability(str(cap))} ({cap})",
                "command": PREFIX + f"module grant {module_id} --capability {cap}",
            }
        )
    if _list(show.get("granted")):
        out.append(
            {
                "what": "Revoke a permission",
                "command": PREFIX + f"module revoke {module_id} --capability CAPABILITY",
            }
        )
    if _map(show.get("source")).get("kind") == "git":
        out += [
            {"what": "Check for an update", "command": PREFIX + "module check_updates"},
            {
                "what": "Preview an update before applying it",
                "command": PREFIX + f"module preview {module_id} --ref REF",
            },
            {"what": "Remove the module", "command": PREFIX + f"module remove {module_id}"},
        ]
    return out


def _health(running: bool, health: object) -> tuple[str, str]:
    """(Health field, the summary's phrase) for one ``module health`` result."""
    if not running:
        return "not checked: the module is not running", ""
    if not isinstance(health, Mapping):
        return "unknown", "Running; health unknown."
    if health.get("ok") is True:
        return "ok", "Running, healthy."
    detail = str(health.get("detail") or "").strip()
    return health_cell(health), (
        f"Running, but the health check fails: {detail}."
        if detail
        else "Running, but the health check fails."
    )


def _log_section(module_id: str, audit: object, log: object) -> dict[str, Any]:
    """The module screen's Log section (H6 WP4, V-7, V-8): the newest audit records about the module and the
    newest lines of its own log, each newest first, with the commands that show more."""
    section: dict[str, Any] = {
        "available": True,
        "commands": [
            {"what": "More audit records about this module",
             "command": PREFIX + f"audit tail --module {module_id}"},
            {"what": "The module's own log", "command": PREFIX + f"module log {module_id}"},
        ],
    }  # fmt: skip
    if isinstance(audit, BaseException):
        section["audit_error"] = _error_text(audit)
        section["records"] = []
    else:
        records = [r for r in _list(audit) if isinstance(r, Mapping)]
        records.sort(key=lambda r: r["seq"] if isinstance(r.get("seq"), int) else 0, reverse=True)
        section["records"] = [
            {
                "when": present._when(str(r.get("ts", "")), None),
                "text": labels.sentence(r),
                "who": labels.actor(str(r.get("actor", ""))),
            }
            for r in records
        ]
    if isinstance(log, BaseException):
        section["log_error"] = _error_text(log)
        section["lines"] = []
    else:
        lines = [x for x in _list(_map(log).get("records")) if isinstance(x, Mapping)]
        section["lines"] = [
            {
                "when": present._when(str(x.get("ts", "")), None),
                "event": str(x.get("event", "")),
                "text": present.log_fields(x.get("fields"), None),
            }
            for x in reversed(lines)
        ]
    return section


# H6 WP5 (ADR-0018): the periods the module screen offers; ``module results --period`` takes any up to 90d.
RESULT_PERIODS = (("24h", "24 hours"), ("7d", "7 days"), ("30d", "30 days"))
_PERIOD_SECONDS = {86400: "24h", 7 * 86400: "7d", 30 * 86400: "30d"}


def _period_key(results: object) -> str:
    """The period the results cover, as one of the screen's choices (7 days when it is none of them)."""
    period = _map(_map(results).get("period"))
    since, until = period.get("since"), period.get("until")
    if isinstance(since, int) and isinstance(until, int):
        return _PERIOD_SECONDS.get(until - since, "7d")
    return "7d"


def _results_section(module_id: str, results: object, period: str) -> dict[str, Any]:
    """The module screen's Results section (H6 WP5, V-9): the standard, one sentence measuring the period
    against it, the numbers as labelled fields, any tables, and the period choice."""
    section: dict[str, Any] = {
        "periods": [{"key": k, "label": label, "current": k == period} for k, label in RESULT_PERIODS],
        "command": PREFIX + f"module results {module_id} --period {period}",
    }
    if isinstance(results, BaseException):
        return {**section, "available": False, "text": f"Could not read the results: {_error_text(results)}"}
    r = _map(results)
    section["standard"] = str(r.get("standard") or "")
    if not r.get("available"):
        return {**section, "available": False, "text": str(r.get("reason") or "No results were read.")}
    verdict = r.get("met")
    met = (
        " The standard is met."
        if verdict is True
        else " The standard is not met."
        if verdict is False
        else ""
    )
    label = str(_map(r.get("period")).get("label") or "this period")
    section.update(
        available=True,
        summary=f"{label[:1].upper()}{label[1:]}: {r.get('summary', '')}{met}",
        fields=[
            {"label": str(m.get("label", "")), "value": present._results_value(m.get("value"), m.get("unit"))}
            for m in _list(r.get("measures"))
            if isinstance(m, Mapping)
        ],
        tables=[
            {
                "title": str(t.get("title", "")),
                "columns": [str(c) for c in _list(t.get("columns"))],
                "rows": [
                    [present._results_value(c, None) for c in _list(row)] for row in _list(t.get("rows"))
                ],
            }
            for t in _list(r.get("tables"))
            if isinstance(t, Mapping)
        ],
    )
    if r.get("note"):
        section["note"] = str(r["note"])
    return section


# H6 WP10b (ADR-0019, the approved mockup): the resources registry on the resources screen. Every control
# on it adds a pending change to the WP10a change form; nothing here changes anything.
REGISTRY_STATES = (("auto", "Auto"), ("manual", "Manual"), ("disabled", "Off"))
TIERS = ("T1", "T2", "T3", "T4", "T5")


@_cleaned
def registry_view(
    models: object, pools: object, status: object, router: object, router_show: object
) -> dict[str, Any]:
    """The registry as the page lays it out: the catalog line and staged imports, each model with what it
    costs, can do and holds, its state and its pools (switched-on models first), the pools in order with who
    uses them, and the router's paid-models card."""
    if isinstance(models, BaseException):
        return {"error": _error_text(models)}
    rows_in = [r for r in _list(_map(models).get("resources")) if isinstance(r, Mapping)]
    pool_list = [p for p in _list(_map(pools).get("pools")) if isinstance(p, Mapping)]
    state_of = {str(r.get("id", "")): str(r.get("state") or "") for r in rows_in}
    member_of: dict[str, list[str]] = {}
    for p in pool_list:
        for m in _list(p.get("models")):
            if isinstance(m, Mapping):
                member_of.setdefault(str(m.get("id", "")), []).append(str(p.get("name", "")))
    rows = []
    for r in rows_in:
        rid = str(r.get("id", ""))
        context = _map(r.get("limits")).get("context")
        in_pools = member_of.get(rid, [])
        state = state_of[rid]
        rows.append(
            {
                "id": rid,
                "cost": str(r.get("cost_class") or ""),
                "can": ", ".join(str(t) for t in _list(r.get("tags"))),
                "context": f"{context:,}"
                if isinstance(context, int) and not isinstance(context, bool)
                else "",
                "state": state,
                "pools": in_pools,
                "note": "in a pool, but off" if in_pools and state == "disabled" else "",
            }
        )
    rows.sort(key=lambda m: (m["state"] == "disabled", not m["pools"], m["id"]))
    on = sum(1 for m in rows if m["state"] != "disabled")
    n_pools = len(pool_list)
    shown_pools = []
    for p in pool_list:
        members = [
            {
                "id": str(m.get("id", "")),
                "priority": m.get("priority"),
                "state": state_of.get(str(m.get("id", "")), ""),
            }
            for m in _list(p.get("models"))
            if isinstance(m, Mapping)
        ]
        consumers = [str(c) for c in _list(p.get("consumers"))]
        warning = ""
        if consumers and not any(m["state"] == "auto" for m in members):
            warning = (
                f"Used by {', '.join(consumers)} with no model switched on: the router cannot choose from it."
            )
        shown_pools.append(
            {
                "name": str(p.get("name", "")),
                "description": str(p.get("description") or ""),
                "consumers": consumers,
                "models": members,
                "warning": warning,
            }
        )
    st = _map(status)
    rt, shown = _map(router), _map(router_show)
    consumer = str(rt.get("consumer") or "main")
    granted = "llm.paid" in [str(c) for c in _list(shown.get("granted"))]
    rule = str(_map(rt.get("rules")).get(consumer) or "")
    budget = rt.get("paid_requests_per_day") if isinstance(rt.get("paid_requests_per_day"), int) else 0
    missing = []
    if not granted:
        missing.append("the router has no llm.paid permission")
    if not rule:
        missing.append(f"no paid rule for {consumer}")
    if not budget:
        missing.append("a daily budget of 0")
    if missing:
        listed = ", ".join(missing[:-1]) + (" and " if len(missing) > 1 else "") + missing[-1]
        text = f"Paid models are not allowed for {consumer}: {listed}."
    else:
        text = (
            f"Paid models are allowed for {consumer} from size class {rule} up, at most {budget} paid "
            "requests "
            "a day."
        )
    return {
        "catalog": {
            "text": f"{len(rows)} models in the registry, {on} switched on, in {n_pools} "
            + ("pool." if n_pools == 1 else "pools."),
            "pending": [
                {"id": str(i.get("import_id", "")), "source": str(i.get("source") or "")}
                for i in _list(st.get("pending_imports"))
                if isinstance(i, Mapping)
            ],
        },
        "models": rows,
        "states": [{"key": k, "label": label} for k, label in REGISTRY_STATES],
        "pools": shown_pools,
        "consumers": sorted({"main", *(c for p in shown_pools for c in p["consumers"])}),
        "paid": {
            "consumer": consumer,
            "granted": granted,
            "rule": rule,
            "budget": budget,
            "tiers": list(TIERS),
            "text": text,
        },
    }


_SECURITY_HEADINGS = (
    ("widened", "Wider than before"), ("narrowed", "Narrower than before"),
    ("running", "Modules started or stopped"), ("routing", "Routing"),
)  # fmt: skip


@_cleaned
def recap_view(recap: object) -> dict[str, Any]:
    """H6 WP10a (ADR-0019): a configuration session's security recap as the page lays it out: a title, each
    change with when and by whom, what the session did to security under its headings, every "apply anyway"
    with its reason, and whether the session can be undone as a whole."""
    r = _map(recap)
    changes = [c for c in _list(r.get("changes")) if isinstance(c, Mapping)]
    count = f"{len(changes)} change" + ("" if len(changes) == 1 else "s")
    state = "open" if r.get("open") else f"ended ({r.get('ended_by') or 'finished'})"
    security = _map(r.get("security"))
    groups = [
        {"title": title, "lines": [str(x) for x in _list(security.get(key))]}
        for key, title in _SECURITY_HEADINGS
        if _list(security.get(key))
    ]
    return {
        "title": f"Configuration session {r.get('session') or ''}, {state}: {count}",
        "changes": [
            {
                "id": str(c.get("id", "")),
                "when": _at(c.get("at")),
                "who": labels.actor(str(c.get("actor", ""))),
                "text": str(c.get("summary") or c.get("op") or ""),
                "undone": bool(c.get("undone")),
                "can_undo": bool(c.get("can_undo")),
            }
            for c in changes
        ],
        "security": groups,
        "unchanged": "What modules may do did not change." if not groups else "",
        "applied_anyway": [
            f"{a.get('summary', '')} Reason: {a.get('reason', '')}"
            for a in _list(r.get("applied_anyway"))
            if isinstance(a, Mapping)
        ],
        "can_undo_session": bool(_map(r.get("undo")).get("session")),
    }


def _at(at: object) -> str:
    try:
        return datetime.fromtimestamp(float(at)).strftime("%Y-%m-%d %H:%M")  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError, OSError):
        return "unknown time"


@_cleaned
def results_view(module_id: str, results: object) -> dict[str, Any]:
    """The Results section alone, for a period the operator picks on the module screen (H6 WP5)."""
    return {"key": "results", "title": "Results",
            **_results_section(module_id, results, _period_key(results))}  # fmt: skip


@_cleaned
def module_screen(
    module_id: str,
    show: object,
    settings: object,
    actions: object,
    health: object,
    panels: object,
    audit: object = None,
    log: object = None,
    results: object = None,
    registry: object = None,
) -> dict[str, Any]:
    """The module screen (H6 WP3): a summary line and the five ADR-0016 sections, from ``module show``,
    ``config show --module``, ``module actions``, a probing ``module health`` and the module's panels; H6 WP4
    adds the Log section from ``audit tail --module`` and ``module log``. Any input may be an error or the
    wrong shape; the screen is still built and says what it could not read."""
    shown, conf, acts, panel_data = _map(show), _map(settings), _map(actions), _map(panels)
    running = shown.get("status") == "active"
    version = str(shown.get("version") or "")
    state = labels.module_state(shown) if shown else "Unknown"
    if shown.get("status") == "failed" and shown.get("error"):
        state = f"Error ({shown['error']})"
    health_field, health_phrase = _health(running, health)

    rows = []
    for s in _list(conf.get("settings")):
        if not isinstance(s, Mapping):
            continue
        row: dict[str, Any] = {
            "key": str(s.get("key", "")),
            "value": _text(s.get("value")),
            "default": _text(s.get("default")),
            "source": str(s.get("source") or ""),
            "meaning": str(s.get("meaning") or ""),
        }
        for extra in ("range", "choices"):
            if s.get(extra):
                row[extra] = _text(s[extra])
        row["edit"], reason = _edit(s)
        if reason:
            row["edit_reason"] = reason
        rows.append(row)
    config_file = str(conf.get("config_file") or "config.toml")
    configuration: dict[str, Any] = {
        "rows": rows,
        "undeclared": [str(k) for k in _list(conf.get("undeclared"))],
        "file": config_file,
        "note": f"Settings come from the [modules.{module_id}] table in {config_file}. {CHANGE_NOTE}",
        "commands": [
            {
                "what": "Show these settings at a terminal",
                "command": PREFIX + f"config show --module {module_id}",
            }
        ],
        "permissions": _permissions(shown),
        "mode": {
            "value": str(shown.get("mode") or ""),
            "choices": [
                {"key": k, "label": labels.MODES[k].label}
                for k in ("auto", "manual", "disabled")
                if k in labels.MODES
            ],
        },
    }
    if not rows:
        configuration["empty"] = f"{module_id} declares no settings."
    if isinstance(registry, Mapping):  # H6 WP10b: only the resources screen is given one
        configuration["registry"] = dict(registry)

    action_rows = [
        _action_row(module_id, a, running) for a in _list(acts.get("actions")) if isinstance(a, Mapping)
    ]
    controls = {
        "lifecycle": _lifecycle(module_id, shown, running),
        "actions": action_rows,
        "declared": bool(acts.get("declared")),
        "commands": _privileged(module_id, shown),
    }

    mode = labels.MODES.get(str(shown.get("mode") or ""))
    fields = [
        {"label": "State", "value": state},
        {"label": "Health", "value": health_field},
        {"label": "Start mode", "value": mode.label if mode else str(shown.get("mode") or "unknown")},
        {"label": "Version", "value": version or "unknown"},
        {"label": "Hosted by process", "value": str(shown.get("host_pid") or "none")},
    ]
    missing = _list(shown.get("missing_grants"))
    if missing:
        fields.append(
            {
                "label": "Missing permissions",
                "value": ", ".join(f"{labels.capability(str(c))} ({c})" for c in missing),
            }
        )
    shown_panels: list[dict[str, Any]] = []
    for name in _list(_map(shown.get("contributes")).get("panels")):
        name = str(name)
        data = panel_data.get(name)
        if not running:
            shown_panels.append({"name": name, "text": "Shown while the module runs."})
        elif isinstance(data, BaseException):
            shown_panels.append({"name": name, "error": _error_text(data)})
        elif name not in panel_data:
            shown_panels.append({"name": name, "text": "No data."})
        else:
            shown_panels.append({"name": name, **present.panel_parts(data, module_id)})

    n_set = sum(1 for r in rows if r["source"] == "config.toml")
    parts = [f"{module_id} {version}:".replace(" :", ":"), health_phrase or f"{state}."]
    if rows:
        parts.append(
            f"{_count(len(rows), 'setting')}, "
            + (f"{n_set} set in config.toml." if n_set else "all at their defaults.")
        )
    else:
        parts.append("Declares no settings.")
    if action_rows:
        runnable = sum(1 for a in action_rows if a["button"])
        parts.append(
            f"{_count(len(action_rows), 'action')}, "
            + (f"{runnable} can run from this page." if runnable else "none can run from this page.")
        )
    else:
        parts.append("Declares no actions.")

    sections: dict[str, dict[str, Any]] = {
        "configuration": configuration,
        "controls": controls,
        "status": {"fields": fields, "panels": shown_panels},
        "results": _results_section(module_id, results, _period_key(results)),
        "log": _log_section(module_id, audit, log),
    }
    return {
        "id": module_id,
        "summary": " ".join(parts),
        "state": state,
        "running": running,
        "sections": [{"key": key, "title": title, **sections[key]} for key, title in SECTIONS],
    }


@_cleaned
def core_screen(
    config: object, modules: object, verify: object, host: object, tail: object, reports: object
) -> dict[str, Any]:
    """The core screen (H6 WP3): the control plane's own five sections, from ``config show``, ``module list``,
    ``audit verify``, ``host profile``, ``audit tail`` and the four reports."""
    conf, check, machine, shown_reports = _map(config), _map(verify), _map(host), _map(reports)
    rows_in = [m for m in _list(modules) if isinstance(m, Mapping)]
    pid = _map(conf.get("hosting")).get("pid")
    hosting = f"modules hosted by process {pid}." if pid else "no process hosts the modules."
    if not check:
        chain, chain_field = "Audit chain not checked.", "not checked"
    elif check.get("ok"):
        chain, chain_field = (
            f"Audit chain verified ({check.get('records', 0)} records).",
            f"verified, {check.get('records', 0)} records",
        )
    else:
        where = f"broken at record {check.get('first_bad_seq')}: {check.get('reason') or 'unknown reason'}"
        chain, chain_field = f"Audit chain {where}.", where
    running = sum(1 for m in rows_in if m.get("status") == "active")
    failed = sum(1 for m in rows_in if m.get("status") == "failed")
    summary = (
        f"Signalbox core: {hosting} {chain} {running} of {len(rows_in)} modules running, {failed} failed."
    )

    api = _map(conf.get("api"))
    config_file = str(conf.get("config_file") or "config.toml")
    source = str(conf.get("data_dir_source") or "")
    configuration = {
        "rows": [
            {
                "label": "Data folder",
                "value": f"{conf.get('data_dir', '')}" + (f" ({source})" if source else ""),
                "meaning": "Where Signalbox keeps its state, audit log, settings and installed modules.",
            },
            {
                "label": "Control API",
                "value": "on" if api.get("enabled") else "off",
                "meaning": "The loopback API the dashboard and the command line use while Hermes runs.",
            },
            {
                "label": "Log level",
                "value": str(_map(conf.get("log")).get("level") or ""),
                "meaning": "How much Signalbox writes to its log files.",
            },
            {
                "label": "Host profile",
                "value": str(_map(conf.get("host")).get("profile") or ""),
                "meaning": "The machine class used to pick capacity defaults; auto measures this machine.",
            },
            {
                "label": "Git",
                "value": str(_map(conf.get("tools")).get("git") or "not found"),
                "meaning": "The git program module updates run.",
            },
        ],
        "file": config_file,
        "note": f"These come from {config_file}. {RESTART_NOTE}",
        "commands": [{"what": "Show this at a terminal", "command": PREFIX + "config show"}],
    }
    controls = {
        "commands": [
            {"what": "Verify the audit chain", "command": PREFIX + "audit verify"},
            {"what": "Read the newest audit records", "command": PREFIX + "audit tail --n 50"},
            {"what": "Show a report", "command": PREFIX + "report show --kind health"},
            {"what": "List the modules", "command": PREFIX + "module list"},
        ]
    }
    ram = machine.get("ram_bytes")
    memory = f", {round(ram / 2**30)} GB memory" if isinstance(ram, int | float) and ram else ""
    status = {
        "fields": [
            {"label": "Hosting", "value": f"process {pid}" if pid else "no process"},
            {"label": "Audit chain", "value": chain_field},
            {"label": "Modules", "value": f"{running} running, {failed} failed, {len(rows_in)} in all"},
            {
                "label": "Machine",
                "value": f"{machine.get('profile_name', 'unknown')}: "
                f"{machine.get('cpu_count', '?')} CPUs{memory}",
            },
        ]
    }
    report_rows: list[dict[str, Any]] = []
    for kind in REPORT_KINDS:
        if kind not in shown_reports:
            continue
        value = shown_reports[kind]
        row: dict[str, Any] = {"kind": kind, "title": kind.capitalize()}
        if isinstance(value, BaseException):
            row["error"] = _error_text(value)
        else:
            row["headline"] = str(_map(_map(value).get("summary")).get("headline") or "")
        report_rows.append(row)
    records = [r for r in _list(tail) if isinstance(r, Mapping)]
    records.sort(key=lambda r: r["seq"] if isinstance(r.get("seq"), int) else 0, reverse=True)
    log = [
        {
            "when": present._when(str(r.get("ts", "")), None),
            "text": labels.sentence(r),
            "who": labels.actor(str(r.get("actor", ""))),
        }
        for r in records
    ]
    sections: dict[str, dict[str, Any]] = {
        "configuration": configuration,
        "controls": controls,
        "status": status,
        "results": {"available": True, "reports": report_rows},
        "log": {"available": True, "records": log},
    }
    return {
        "summary": summary,
        "sections": [{"key": key, "title": title, **sections[key]} for key, title in SECTIONS],
    }
