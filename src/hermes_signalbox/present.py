"""The human format of operation results (H5 WP2; #205, #207): what a person reads in a Hermes chat
(Markdown) and at a terminal (plain text). Summary first, plain-language labels, local times, and no JSON:
the raw payload stays available with ``json=true`` in chat and ``--json`` on the command line.

Pure functions of the result: nothing here reads state, so the same result always renders the same text.
"""

from __future__ import annotations

import re
import textwrap
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import datetime, tzinfo
from typing import Any

from hermes_signalbox import labels, reports

MARKDOWN, TEXT = "markdown", "text"
_ORDER = {"active": 0, "failed": 1}
# H5 review R-1. A result carries text that modules wrote (health detail, action output, notices, audit
# detail). It is shown as words, never as formatting: these characters would start a Markdown link, image,
# HTML tag, code span, heading, quote or emphasis in a chat reply.
_MD_ESCAPES = str.maketrans({c: "\\" + c for c in "\\`[]<>#*~@"})
# Independent review R-4. An underscore opens or closes emphasis only at the edge of a word, so the ones
# inside identifiers (``missing_grants``) stay as they are and look-ups by key keep working.
_MD_EDGE_UNDERSCORE = re.compile(r"(?<![A-Za-z0-9])_|_(?![A-Za-z0-9])")
# A bare address becomes a link in a chat reply; with the backslash it is shown as the words it is.
_MD_ADDRESS = re.compile(r"://|(?<![A-Za-z0-9])[Ww]{3}\.")
# Text that starts a line: a list item, a numbered item, or a rule (which also turns the line above it
# into a heading).
_MD_BULLET = re.compile(r"[-+](?=\s)|-+\s*$|=+\s*$")
_MD_NUMBERED = re.compile(r"(\d{1,9})([.)])(?=\s|$)")
_MAX_DEPTH = 32  # R-5: deeper than any real result; a module cannot make the formatter recurse without end
_TOO_DEEP = "(nested too deeply to show)"
_DROPPED = frozenset(
    {"Cc", "Cf", "Co", "Cs", "Cn"}
)  # control, format (bidi, zero width), private, unassigned
_BREAKS = frozenset({"Zl", "Zp"})


def _safe_text(text: str, md: bool) -> str:
    """``text`` with nothing a terminal or a Markdown renderer would act on.

    Both styles lose control and format characters (escape sequences, carriage returns, direction
    overrides). Markdown also joins the lines with `` / `` and escapes the characters that start a
    construct, so the value stays on the line the formatter gave it."""
    if not (text.isascii() and text.isprintable()):
        text = text.replace("\r\n", "\n").replace("\t", " ")
        kept = []
        for ch in text:
            category = unicodedata.category(ch)
            if ch == "\n" or category in _BREAKS:
                kept.append("\n")
            elif category not in _DROPPED:
                kept.append(ch)
        text = "".join(kept)
    if not md:
        return text
    if "\n" in text:
        text = " / ".join(part.strip() for part in text.split("\n") if part.strip())
    text = text.translate(_MD_ESCAPES)
    text = _MD_EDGE_UNDERSCORE.sub(r"\\_", text)
    text = _MD_ADDRESS.sub(lambda m: m.group(0).replace(":", "\\:").replace(".", "\\."), text)
    if text[:1] == " ":
        text = text.lstrip(" ")  # four leading spaces would make a code block
    if _MD_BULLET.match(text):
        return "\\" + text
    return _MD_NUMBERED.sub(r"\1\\\2", text, count=1) if text[:1].isdigit() else text


def plain(text: str) -> str:
    """``text`` for a terminal, on one line: no control or format characters, line breaks as `` / ``."""
    lines = _safe_text(text, False).split("\n")
    return " / ".join(part.strip() for part in lines if part.strip())


def clean(value: Any) -> Any:
    """A copy of ``value`` for a surface that shows text as text (the dashboard): every string without
    control or format characters, nothing escaped (independent review R-9)."""
    return _safe(value, False)


def _safe(value: Any, md: bool, depth: int = 0) -> Any:
    """A copy of a result with every string (keys too) passed through ``_safe_text``, cut off at
    ``_MAX_DEPTH`` levels so that nothing after it can recurse without end."""
    if isinstance(value, str):
        return _safe_text(value, md)
    if isinstance(value, Mapping | list | tuple) and depth >= _MAX_DEPTH:
        return _TOO_DEEP
    if isinstance(value, Mapping):
        return {_safe(k, md, depth + 1): _safe(v, md, depth + 1) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_safe(v, md, depth + 1) for v in value]
    return value


def _records(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(r, Mapping) for r in value)


class _Doc:
    """Collects a headline, paragraphs, bullet lists and tables, then writes them in one of the two styles."""

    def __init__(self, style: str, width: int | None = None) -> None:
        self.md = style == MARKDOWN
        self.width = None if self.md or width is None else max(40, width)  # text only: the terminal's width
        self._blocks: list[str] = []

    def code(self, text: str) -> str:
        return f"`{text}`" if self.md else text

    def bold(self, text: str) -> str:
        return f"**{text}**" if self.md else text

    def para(self, text: str) -> None:
        self._blocks.append(text)

    def bullets(self, items: Sequence[str]) -> None:
        if items:
            self._blocks.append("\n".join(f"- {item}" for item in items))

    def table(self, headers: Sequence[str], rows: Sequence[Sequence[str]]) -> None:
        if not rows:
            return
        if self.md:
            lines = [_md_row(headers), "|" + "---|" * len(headers), *(_md_row(r) for r in rows)]
        else:
            widths = [max(len(str(r[i])) for r in (headers, *rows)) for i in range(len(headers))]
            if self.width is not None and sum(widths) + 2 * (len(widths) - 1) > self.width:
                # A table wider than the terminal wraps mid-row and loses its columns, so each row becomes
                # a block instead: its first cell, then "Column: value" lines wrapped to the width.
                self._blocks.append("\n\n".join(self._row_block(headers, r) for r in rows))
                return
            lines = [
                "  ".join(str(c).ljust(w) for c, w in zip(r, widths, strict=True)).rstrip()
                for r in (headers, *rows)
            ]
        self._blocks.append("\n".join(lines))

    def _row_block(self, headers: Sequence[str], row: Sequence[str]) -> str:
        lines = [str(row[0])]
        for header, cell in zip(headers[1:], row[1:], strict=True):
            if str(cell):
                lines += textwrap.wrap(
                    f"{header}: {cell}",
                    width=self.width or 100,
                    initial_indent="  ",
                    subsequent_indent="    ",
                    break_long_words=False,
                    break_on_hyphens=False,
                )
        return "\n".join(lines)

    def text(self) -> str:
        return "\n\n".join(self._blocks)


def _md_row(cells: Sequence[str]) -> str:
    clean = [str(c).replace("|", "\\|").replace("\n", " ") for c in cells]
    return ("| " + " | ".join(clean) + " |").replace("|  |", "| |")


def _when(ts: Any, tz: tzinfo | None) -> str:
    try:
        return datetime.fromisoformat(str(ts)).astimezone(tz).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OverflowError):
        return str(ts)


def _needs(doc: _Doc, row: Mapping[str, Any]) -> str:
    return ", ".join(f"{labels.capability(c)} ({doc.code(c)})" for c in row.get("missing_grants") or ())


def start_notice(skipped: Mapping[str, Sequence[str]], prog: str) -> list[str]:
    """What the hosting process says at start-up about ``auto`` modules it could not start (#221): one
    summary line, then one line per module with what it needs and the command that grants the first one.
    Empty when nothing was skipped. Plain text: it goes to a log or a terminal."""
    if not skipped:
        return []
    count = len(skipped)
    lines = [
        f"Signalbox: {count} module{'s' if count != 1 else ''} set to start with Hermes "
        f"{'were' if count != 1 else 'was'} not started because "
        f"{'they are' if count != 1 else 'it is'} missing permissions. "
        "Grant them, or set a module's start mode to manual to stop this notice."
    ]
    for module_id in sorted(skipped):
        missing = list(skipped[module_id])
        needs = ", ".join(f"{labels.capability(c)} ({c})" for c in missing)
        lines.append(
            f"{module_id} needs {len(missing)} permission{'s' if len(missing) != 1 else ''}: {needs}. "
            f"Grant {'each' if len(missing) != 1 else 'it'} with: {prog} module grant {module_id} "
            f"--capability {missing[0]}"
        )
    return lines


def _is_module_row(value: Any) -> bool:
    return isinstance(value, Mapping) and {"id", "status", "mode", "missing_grants"} <= set(value)


def _module_table(doc: _Doc, rows: Sequence[Mapping[str, Any]], summaries: Mapping[str, str]) -> None:
    ordered = sorted(rows, key=lambda m: (_ORDER.get(str(m.get("status")), 2), str(m.get("id"))))
    body = []
    for m in ordered:
        state = labels.module_state(m)
        if m.get("status") == "failed" and m.get("error"):
            state = f"{state}: {m['error']}"
        body.append([str(m.get("id")), summaries.get(str(m.get("id")), ""), state, _needs(doc, m)])
    doc.table(["Module", "What it does", "State", "Needs"], body)


def _grant_hint(doc: _Doc, rows: Sequence[Mapping[str, Any]], prog: str) -> None:
    waiting = [m for m in rows if m.get("missing_grants") and m.get("status") != "active"]
    if waiting:
        first = min(waiting, key=lambda m: str(m.get("id")))
        command = f"{prog} module grant {first['id']} --capability {first['missing_grants'][0]}"
        doc.para(
            "Next step: a module starts once it has every permission it needs. Grant one with "
            f"{doc.code(command)}."
        )


def _module_list(
    doc: _Doc, rows: Sequence[Mapping[str, Any]], summaries: Mapping[str, str], prog: str
) -> None:
    if not rows:
        doc.para(doc.bold("No modules are installed."))
        return
    doc.para(doc.bold(reports.summarize({"kind": "health", "modules": list(rows)})["headline"]))
    _module_table(doc, rows, summaries)
    _grant_hint(doc, rows, prog)


def _module_show(doc: _Doc, m: Mapping[str, Any], prog: str) -> None:
    doc.para(f"{doc.bold(str(m['id']))} {m.get('version', '')}: {labels.module_state(m)}".replace("  ", " "))
    if m.get("summary"):
        doc.para(str(m["summary"]))
    mode = labels.MODES.get(str(m.get("mode")))
    items = []
    if m.get("error"):
        items.append(f"Error: {m['error']}")
    if mode:
        items.append(f"Start mode: {mode.label}. {mode.meaning}")
    if m.get("granted"):
        granted = ", ".join(f"{labels.capability(c)} ({doc.code(c)})" for c in m["granted"])
        items.append(f"Permissions granted: {granted}")
    if m.get("missing_grants"):
        items.append(f"Permissions still needed: {_needs(doc, m)}")
    if m.get("isolation"):
        where = "in its own process" if m["isolation"] == "subprocess" else "inside the Signalbox process"
        items.append(f"Runs {where}")
    for key, title in (
        ("net_hosts", "Network hosts"),
        ("secrets", "Secrets it may use"),
        ("programs", "Programs it may run"),
    ):
        value = m.get(key)
        if value:
            items.append(f"{title}: {value if isinstance(value, str) else ', '.join(map(str, value))}")
    source = m.get("source")
    if isinstance(source, Mapping) and source.get("kind") == "git":
        ref = doc.code(str(source.get("ref") or "?")[:7])
        items.append(f"Source: git, {source.get('url')} at {ref} (channel {source.get('channel')})")
    elif isinstance(source, Mapping) and source.get("kind") == "bundled":
        items.append("Source: bundled with Signalbox")
    if isinstance(m.get("update"), Mapping):
        items.append(f"Update: {labels.update_state(m['update'])}")
    raw_links = m.get("links")
    links: Mapping[str, Any] = raw_links if isinstance(raw_links, Mapping) else {}
    for key, title in (("homepage", "Homepage"), ("docs", "Documentation")):
        if links.get(key):
            items.append(f"{title}: {links[key]}")
    for entry in m.get("based_on") or ():
        if isinstance(entry, Mapping):
            extra = ", ".join(str(v) for v in (entry.get("license"), entry.get("url")) if v)
            items.append(f"Based on: {entry.get('name')}" + (f" ({extra})" if extra else ""))
    panels = m.get("panels")
    if panels:
        names = [str(p.get("id", p)) if isinstance(p, Mapping) else str(p) for p in panels]
        items.append(f"Dashboard panels: {', '.join(names)}")
    if m.get("requires_core_note"):
        items.append(f"Compatibility: {m['requires_core_note']}")
    if m.get("license"):
        items.append(f"License: {m['license']}")
    if m.get("host_pid"):
        items.append(f"Hosted by process {m['host_pid']}")
    doc.bullets(items)
    _grant_hint(doc, [m], prog)


def _audit_table(doc: _Doc, records: Sequence[Mapping[str, Any]], tz: tzinfo | None) -> None:
    rows = [
        [_when(r.get("ts"), tz), labels.actor(str(r.get("actor", ""))), labels.sentence(r)]
        for r in reversed(records)
    ]
    doc.table(["When", "Who", "What happened"], rows)


def log_fields(fields: Any, tz: tzinfo | None) -> str:
    """A module log record's fields as ``Label: value`` pairs (H6 WP4); never braces or Python values."""
    if not isinstance(fields, Mapping) or not fields:
        return ""
    return ", ".join(f"{_label(k)}: {_inline(k, v, tz)}" for k, v in fields.items())


def _module_log(doc: _Doc, r: Mapping[str, Any], subject: str, tz: tzinfo | None) -> None:
    """``module log``: a summary line, then one row per record, oldest first (H6 WP4, V-8)."""
    streams = [str(s) for s in _list_of(r.get("streams"))]
    named = " and ".join(streams) if len(streams) < 3 else ", ".join(streams[:-1]) + " and " + streams[-1]
    plural = "streams" if len(streams) != 1 else "stream"
    records = [x for x in _list_of(r.get("records")) if isinstance(x, Mapping)]
    if not records:
        doc.para(doc.bold(f"{subject} has written no log records ({named} {plural})."))
    else:
        count = f"{len(records)} record{'s' if len(records) != 1 else ''}"
        doc.para(doc.bold(f"{subject} log: {count} from the {named} {plural}, oldest first."))
        doc.table(
            ["When", "Event", "Details"],
            [
                [_when(x.get("ts"), tz), str(x.get("event", "")), log_fields(x.get("fields"), tz)]
                for x in records
            ],
        )
    skipped = r.get("skipped")
    if isinstance(skipped, int) and skipped:
        doc.para(
            f"{skipped} line{'s' if skipped != 1 else ''} could not be read and "
            f"{'were' if skipped != 1 else 'was'} left out."
        )


def _list_of(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list | tuple) else []


def _results_value(value: Any, unit: Any) -> str:
    text = _yes_no(value) if isinstance(value, bool) else "-" if value is None else str(value)
    return f"{text} {unit}" if isinstance(unit, str) and unit and value is not None else text


def _yes_no(value: bool) -> str:
    return "yes" if value else "no"


def _module_results(doc: _Doc, r: Mapping[str, Any], subject: str) -> None:
    """``module results``: one sentence against the standard first, then the standard, the numbers and any
    tables (H6 WP5, V-9; ADR-0018)."""
    standard = str(r.get("standard") or "")
    if not r.get("available"):
        doc.para(doc.bold(str(r.get("reason") or f"{subject} has no results to show.")))
        if standard:
            doc.para(f"Standard: {standard}")
        return
    raw_period = r.get("period")
    period: Mapping[str, Any] = raw_period if isinstance(raw_period, Mapping) else {}
    verdict = r.get("met")
    met = (
        " The standard is met."
        if verdict is True
        else " The standard is not met."
        if verdict is False
        else ""
    )
    doc.para(doc.bold(f"{subject}, {period.get('label', 'this period')}: {r.get('summary', '')}{met}"))
    if standard:
        doc.para(f"Standard: {standard}")
    for m in _list_of(r.get("measures")):
        if isinstance(m, Mapping):
            doc.para(f"{m.get('label', '')}: {_results_value(m.get('value'), m.get('unit'))}")
    for t in _list_of(r.get("tables")):
        if isinstance(t, Mapping):
            doc.para(doc.bold(str(t.get("title", ""))))
            columns = [str(c) for c in _list_of(t.get("columns"))]
            rows = [[_results_value(c, None) for c in _list_of(row)] for row in _list_of(t.get("rows"))]
            if rows:
                doc.table(columns, rows)
            else:
                doc.para("None.")
    if r.get("note"):
        doc.para(str(r["note"]))


def _audit_verify(doc: _Doc, r: Mapping[str, Any]) -> str:
    if r.get("ok"):
        return f"{doc.bold('Audit log intact')}: {r.get('records')} records, chain verified."
    reason = r.get("reason") or "no reason recorded"
    return (
        f"{doc.bold('AUDIT LOG PROBLEM')}: the chain breaks at record {r.get('first_bad_seq')} ({reason}). "
        "Treat this as tampering until it is explained."
    )


def _report(
    doc: _Doc, r: Mapping[str, Any], summaries: Mapping[str, str], prog: str, tz: tzinfo | None
) -> None:
    kind = str(r.get("kind"))
    summary = r.get("summary") or reports.summarize(dict(r))
    doc.para(doc.bold(f"{kind.capitalize()} report: {summary['headline']}"))
    if r.get("purpose"):
        doc.para(f"This report answers: {r['purpose']}")
    if summary["lines"] and kind != "changes":
        doc.para("Needs attention:")
        doc.bullets(summary["lines"])
    if kind == "health":
        _module_table(doc, r.get("modules") or [], summaries)
        _grant_hint(doc, r.get("modules") or [], prog)
    elif kind == "usage":
        for name, _action in reports._USAGE_SOURCES:
            data = r.get(name)
            if isinstance(data, Mapping) and "unavailable" not in data:
                doc.para(doc.bold(name.capitalize()))
                doc.bullets(_flat(doc, data))
    elif kind == "security":
        _audit_table(doc, r.get("recent_denials") or [], tz)
    elif kind == "changes":
        _audit_table(doc, r.get("changes") or [], tz)


def _flat(doc: _Doc, data: Mapping[str, Any], prefix: str = "") -> list[str]:
    out: list[str] = []
    for key, value in data.items():
        name = f"{prefix}{key}"
        if value is None or value == "" or value == [] or value == {}:
            continue  # an empty field tells the reader nothing
        if isinstance(value, Mapping):
            out += _flat(doc, value, f"{name}.")
        elif isinstance(value, list | tuple):
            out.append(f"{doc.bold(name + ':')} {', '.join(_scalar(v) for v in value)}")
        else:
            out.append(f"{doc.bold(name + ':')} {_scalar(value)}")
    return out


def _scalar(value: Any) -> str:
    if isinstance(value, Mapping):
        return ", ".join(f"{k}={_scalar(v)}" for k, v in value.items() if v is not None)
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def _generic(doc: _Doc, result: Any) -> None:
    if result is None:
        doc.para("Done.")
    elif isinstance(result, Mapping):
        if doc.md:
            doc.bullets(_flat(doc, result) or ["Nothing to show."])
        else:  # the terminal form keeps one "key: value" per line, nested settings as dotted keys (H1 D-26)
            doc.para("\n".join(_plain_lines(result)) or "Nothing to show.")
    elif isinstance(result, list | tuple):
        if result and all(isinstance(r, Mapping) for r in result):
            keys = [k for k in result[0] if any(r.get(k) not in (None, "", [], {}) for r in result)]
            doc.table(
                keys, [[_scalar(r.get(k)) if r.get(k) is not None else "" for k in keys] for r in result]
            )
        elif result:
            doc.bullets([_scalar(r) for r in result])
        else:
            doc.para("Nothing to show.")
    else:
        doc.para(str(result))


def _plain_lines(result: Mapping[str, Any]) -> list[str]:
    lines = []
    for key, value in result.items():
        if isinstance(value, Mapping) and value and all(not isinstance(v, Mapping) for v in value.values()):
            lines += [f"{key}.{sub}: {inner}" for sub, inner in value.items()]
        else:
            lines.append(f"{key}: {value}")
    return lines


def _setting_value(value: Any) -> str:
    if value is None:
        return "(none)"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ", ".join(str(v) for v in value) or "(empty list)"
    return str(value) if value != "" else "(empty)"


def _module_settings(doc: _Doc, r: Mapping[str, Any]) -> None:
    """H6 WP1 (ADR-0017): ``config show --module``. Summary first, then one row per declared setting."""
    module, rows = str(r.get("module", "The module")), list(r.get("settings") or [])
    undeclared = list(r.get("undeclared") or [])
    if not rows:
        doc.para(doc.bold(f"{module} declares no settings."))
    else:
        set_here = sum(1 for row in rows if row.get("source") == "config.toml")
        noun = "setting" if len(rows) == 1 else "settings"
        counts = f"{set_here} set in config.toml, {len(rows) - set_here} at its default."
        doc.para(doc.bold(f"{module} has {len(rows)} {noun}: {counts}"))
        table = []
        for row in rows:
            limits = row.get("range") or ", ".join(row.get("choices") or [])
            meaning = str(row.get("meaning", "")) + (f" ({limits})" if limits else "")
            table.append(
                [str(row.get("key")), _setting_value(row.get("value")), _setting_value(row.get("default")),
                 str(row.get("source")), meaning]
            )  # fmt: skip
        doc.table(["Setting", "Value", "Default", "Source", "Meaning"], table)
    if undeclared:
        doc.para(
            f"Not declared by {module}, so it refuses to start: {', '.join(undeclared)}. "
            f"Remove them from [modules.{module}]."
        )
    if rows or undeclared:
        doc.para(
            f"To change a setting, edit [modules.{module}] in {r.get('config_file')} and restart the module."
        )


_ARG_TYPE = {"integer": "whole number", "boolean": "yes or no", "string": "text"}


def _module_actions(doc: _Doc, r: Mapping[str, Any], prog: str) -> None:
    """H6 WP2 (V-5): ``module actions``. Summary first, then one row per action with the exact command."""
    module, rows = str(r.get("module", "The module")), list(r.get("actions") or [])
    noun = "action" if len(rows) == 1 else "actions"
    if not r.get("declared"):
        doc.para(doc.bold(f"{module} has {len(rows)} {noun}.") + " It does not declare what its actions do.")
        doc.table(["Action", "Command"], [[str(a["name"]), f"{prog} {a['command']}"] for a in rows])
        doc.para(f"Arguments go as {doc.code('--arg KEY=VALUE')}; the module's README describes them.")
        return
    changing = sum(1 for a in rows if a.get("changes_state"))
    model = sum(1 for a in rows if a.get("model"))
    if len(rows) == 1:
        a = rows[0]
        doc.para(doc.bold(f"{module} {a['name']}: {a['meaning']}"))
        state = "Changes state." if a.get("changes_state") else "Only reads; changes nothing."
        who = " The Hermes model may run it." if a.get("model") else " Only you can run it."
        doc.para(state + who)
        doc.para(doc.code(f"{prog} {a['command']}"))
        args = list(a.get("args") or [])
        if args:
            doc.bullets([
                f"{x['name']} ({_ARG_TYPE.get(x['type'], x['type'])}, "
                f"{'required' if x['required'] else 'optional'}): {x['meaning']}" for x in args
            ])  # fmt: skip
            doc.para(f"Each argument goes as {doc.code('--arg KEY=VALUE')}.")
        else:
            doc.para("It takes no arguments.")
        return
    reading = len(rows) - changing
    doc.para(doc.bold(
        f"{module} has {len(rows)} {noun}: {changing} change{'s' if changing == 1 else ''} something, "
        f"{reading} only read{'s' if reading == 1 else ''}. The Hermes model may run {model}."
    ))  # fmt: skip
    if doc.md:
        doc.table(
            ["Action", "What it does", "Changes state", "Command"],
            [
                [str(a["name"]), str(a.get("meaning") or ""), "yes" if a.get("changes_state") else "no",
                 doc.code(f"{prog} {a['command']}")]
                for a in rows
            ],
        )  # fmt: skip
    else:
        # The command line is never wrapped: a command split over two lines cannot be copied (H6 WP2).
        doc.para("\n".join(
            f"{a['name']} ({'changes state' if a.get('changes_state') else 'only reads'}): "
            f"{a.get('meaning') or ''}"
            f"\n  {prog} {a['command']}"
            for a in rows
        ))  # fmt: skip
    doc.para(
        "Capital words are values to fill in. Every argument of one action: "
        + doc.code(f"{prog} module actions {module} --action ACTION")
    )


_ACRONYMS = {"llm": "LLM", "usd": "USD", "api": "API", "id": "ID", "ids": "IDs", "url": "URL", "ttl": "TTL"}
_TIME_KEYS = (
    "at",
    "ts",
    "since",
    "until",
    "last_run",
    "last_seen",
    "first_seen",
    "expires",
    "started",
    "ended",
)
_PANEL_DEPTH = 3


def _label(key: Any, *, first: bool = True) -> str:
    """``paid_today`` as "Paid today" (``first=False``: "paid today"); known abbreviations stay capitals."""
    words = [_ACRONYMS.get(w.lower(), w) for w in str(key).replace("_", " ").split()] or [str(key)]
    head = words[0]
    if head not in _ACRONYMS.values():
        head = head[:1].upper() + head[1:] if first else head[:1].lower() + head[1:]
    return " ".join([head, *words[1:]])


def _is_time_key(key: Any) -> bool:
    k = str(key).lower()
    return k in _TIME_KEYS or k.endswith("_at")


def _time_text(value: Any, tz: tzinfo | None) -> str | None:
    if (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and 1_000_000_000 <= value < 10_000_000_000
    ):
        return datetime.fromtimestamp(value, tz).strftime("%Y-%m-%d %H:%M")
    if isinstance(value, str) and value[:4].isdigit() and "-" in value:
        shown = _when(value, tz)
        return shown if shown != value else None
    return None


def _number(value: float) -> str:
    return f"{value:.6g}"


def _inline(key: Any, value: Any, tz: tzinfo | None, depth: int = 0) -> str:
    """One value as plain words: never a Python representation (no braces, brackets, quotes, True or None)."""
    if value is None or value == "" or value == [] or value == {}:
        return "none"
    if _is_time_key(key):
        shown = _time_text(value, tz)
        if shown:
            return shown
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return _number(value)
    if isinstance(value, Mapping):
        if depth >= _PANEL_DEPTH:
            return "more detail with --json"
        parts = [f"{_label(k, first=False)} {_inline(k, v, tz, depth + 1)}" for k, v in value.items()]
        return ", ".join(parts)
    if isinstance(value, list | tuple):
        if depth >= _PANEL_DEPTH:
            return "more detail with --json"
        return ", ".join(_inline(key, v, tz, depth + 1) for v in value)
    return str(value)


def _is_table(value: Any) -> bool:
    """A list of records, or a mapping of names to records: shown as a table."""
    if isinstance(value, list) and value and all(isinstance(v, Mapping) for v in value):
        return True
    return isinstance(value, Mapping) and bool(value) and all(isinstance(v, Mapping) for v in value.values())


def panel_parts(data: Any, module: str, tz: tzinfo | None = None) -> dict[str, Any]:
    """H6 WP2/WP3 (V-3): a module's panel as a summary, labelled fields and tables. One builder for the
    command line, chat and the dashboard's module screen, so a panel reads the same everywhere."""
    if not isinstance(data, Mapping):
        return {"summary": f"{module} reports:", "fields": [{"label": "", "value": _inline("", data, tz)}],
                "tables": []}  # fmt: skip
    if not data:
        return {"summary": f"{module} reports nothing.", "fields": [], "tables": []}
    fields = [{"label": _label(k), "value": _inline(k, v, tz)} for k, v in data.items() if not _is_table(v)]
    tables = []
    for key, value in data.items():
        if not _is_table(value):
            continue
        if isinstance(value, Mapping):
            records = [{"name": name, **row} for name, row in value.items()]
        else:
            records = list(value)
        columns: list[str] = []
        for record in records:
            columns += [str(k) for k in record if str(k) not in columns]
        tables.append({
            "title": f"{_label(key)} ({len(records)})",
            "columns": [_label(c) for c in columns],
            "rows": [[_inline(c, record.get(c), tz, 1) for c in columns] for record in records],
        })  # fmt: skip
    return {"summary": f"{module} reports:", "fields": fields, "tables": tables}


def _panel(doc: _Doc, data: Any, module: str, tz: tzinfo | None) -> None:
    """H6 WP2 (V-3): a module's panel as labelled fields and tables, in the shared formatter."""
    parts = panel_parts(data, module, tz)
    doc.para(doc.bold(parts["summary"]))
    lines = [f"{f['label']}: {f['value']}" if f["label"] else f["value"] for f in parts["fields"]]
    if lines:
        if doc.md and isinstance(data, Mapping):
            doc.bullets(lines)
        else:
            doc.para("\n".join(lines))
    for table in parts["tables"]:
        doc.para(doc.bold(table["title"]))
        doc.table(table["columns"], table["rows"])


def render(
    noun: str,
    verb: str,
    result: Any,
    *,
    style: str = MARKDOWN,
    summaries: Mapping[str, str] | None = None,
    prog: str = "hermes signalbox",
    subject: str | None = None,
    tz: tzinfo | None = None,
    width: int | None = None,
) -> str:
    """``result`` of operation ``noun verb`` for a human reader. ``summaries`` maps module ids to their
    one-line descriptions; ``prog`` is the command prefix used in next-step hints; ``subject`` is the module
    the command named, for results that do not repeat it; ``tz`` is the reader's time zone (the local one
    when ``None``); ``width`` is the terminal's width for the text style (a table that does not fit is written
    as one block per row; ``None`` never reshapes, and Markdown ignores it)."""
    doc = _Doc(style, width)
    result = _safe(result, doc.md)  # H5 review R-1: a copy; the caller's payload is not changed
    names = _safe(dict(summaries or {}), doc.md)
    op = (noun, verb)
    # H6 WP9a (ADR-0019): a change result carries what its check found; it is written after the result itself
    change = result.get("change") if isinstance(result, Mapping) else None
    if isinstance(change, Mapping):
        result = {k: v for k, v in result.items() if k != "change"}
        if op == ("module", "action") and set(result) == {"result"}:
            result = result["result"]
    else:
        change = None
    if op == ("change", "check") and isinstance(result, Mapping) and "check_id" in result:
        _change(doc, result, prog, checked_only=True)
        return doc.text()
    if change is not None and not result:
        _change(doc, change, prog)
        return doc.text()
    recap_op = op in (("change", "finish"), ("change", "recap"))
    if recap_op and isinstance(result, Mapping) and "security" in result:
        _recap(doc, result, prog, tz)
        return doc.text()
    if op == ("module", "list") and _records(result):
        _module_list(doc, result, names, prog)
    elif op == ("module", "health") and isinstance(result, Mapping) and "ok" in result:
        target = result.get("id") or subject or "The module"
        detail = str(result.get("detail") or "")
        if result["ok"]:
            doc.para(doc.bold(f"{target} is healthy") + (f": {detail}" if detail and detail != "ok" else "."))
        else:
            doc.para(doc.bold(f"{target} reports a problem") + f": {detail or 'no detail given'}")
    elif op == ("audit", "tail") and _records(result):
        if result:
            doc.para(doc.bold(f"Last {len(result)} audit records, newest first"))
            _audit_table(doc, result, tz)
        else:
            doc.para(doc.bold("The audit log is empty."))
    elif op == ("audit", "verify") and isinstance(result, Mapping):
        return _audit_verify(doc, result)
    elif op == ("report", "show") and isinstance(result, Mapping) and "kind" in result:
        _report(doc, result, names, prog, tz)
    elif op == ("module", "check_updates") and isinstance(result, list):
        if not result:
            return (
                f"{doc.bold('No git-installed modules to check.')} "
                "Bundled modules update together with Signalbox."
            )
        _generic(doc, result)
    elif op == ("config", "show") and isinstance(result, Mapping) and "settings" in result:
        _module_settings(doc, result)
    elif op == ("module", "actions") and isinstance(result, Mapping) and "actions" in result:
        _module_actions(doc, result, prog)
    elif op == ("module", "panel"):
        _panel(doc, result, subject or "The module", tz)
    elif op == ("module", "log") and isinstance(result, Mapping) and "records" in result:
        _module_log(doc, result, subject or str(result.get("module") or "The module"), tz)
    elif op == ("module", "results") and isinstance(result, Mapping) and "available" in result:
        _module_results(doc, result, str(result.get("module") or subject or "The module"))
    elif _is_module_row(result):
        _module_show(
            doc, {**result, "summary": result.get("summary") or names.get(str(result["id"]), "")}, prog
        )
    else:
        _generic(doc, result)
    if op in (("module", "list"), ("audit", "tail"), ("report", "show"), ("module", "log"),
              ("module", "results")) or _is_module_row(result):  # fmt: skip
        doc.para(f"Raw data: add {doc.code('json=true' if doc.md else '--json')}.")
    if change is not None:
        _change(doc, change, prog)
    return doc.text()


_SEVERITY_WORDS = {
    "info": ("note", "notes"), "warning": ("warning", "warnings"), "high": ("high finding", "high findings"),
    "critical": ("critical finding", "critical findings"),
}  # fmt: skip


_SECURITY_HEADINGS = (
    ("widened", "Wider than before"), ("narrowed", "Narrower than before"),
    ("running", "Modules started or stopped"), ("routing", "Routing"),
)  # fmt: skip


def _recap(doc: _Doc, recap: Mapping[str, Any], prog: str, tz: tzinfo | None) -> None:
    """The security recap of a configuration session or a period, in sentences (H6 WP9b-2, ADR-0019)."""
    changes = [c for c in _list_of(recap.get("changes")) if isinstance(c, Mapping)]
    session = str(recap.get("session") or "")
    if session:
        state = "open" if recap.get("open") else f"ended ({recap.get('ended_by') or 'finished'})"
        count = f"{len(changes)} change" + ("" if len(changes) == 1 else "s")
        title = f"Configuration session {session}, {state}: {count}"
    else:
        title = f"Configuration sessions since {_at(recap.get('since'), tz)}: {len(changes)} changes"
    doc.para(doc.bold(title))
    doc.bullets([
        f"{_at(c.get('at'), tz)}, {c.get('actor') or 'unknown'}: {c.get('summary') or c.get('op')}"
        + (" (undone)" if c.get("undone") else "")
        for c in changes
    ])  # fmt: skip
    raw_security = recap.get("security")
    security: Mapping[str, Any] = raw_security if isinstance(raw_security, Mapping) else {}
    said = False
    for key, heading in _SECURITY_HEADINGS:
        lines = [str(x) for x in _list_of(security.get(key))]
        if lines:
            said = True
            doc.para(doc.bold(heading))
            doc.bullets([f"{line}." for line in lines])
    if not said:
        doc.para("What modules may do did not change.")
    for a in _list_of(recap.get("applied_anyway")):
        if isinstance(a, Mapping):
            doc.para(f"Applied anyway: {a.get('summary', '')} Reason: {a.get('reason', '')}")
    raw_undo = recap.get("undo")
    undo: Mapping[str, Any] = raw_undo if isinstance(raw_undo, Mapping) else {}
    if undo.get("session"):
        doc.para(f"Undo the whole session: {doc.code(f'{prog} ' + str(undo['session']))}")
    each = [str(u) for u in _list_of(undo.get("each"))]
    if each:
        doc.para("Undo one change:")
        doc.bullets([doc.code(f"{prog} {u}") for u in each])


def _at(at: Any, tz: tzinfo | None) -> str:
    """A change record's time (Unix seconds) in the reader's time zone."""
    try:
        return datetime.fromtimestamp(float(at), tz).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return "an unknown time"


def _change(doc: _Doc, change: Mapping[str, Any], prog: str, *, checked_only: bool = False) -> None:
    """What the check of a change found, in plain words, and how to undo it (H6 WP9a, ADR-0019)."""
    findings = [f for f in _list_of(change.get("findings")) if isinstance(f, Mapping)]
    counts = []
    for severity, (one, many) in _SEVERITY_WORDS.items():
        n = sum(1 for f in findings if f.get("severity") == severity)
        if n:
            counts.append(f"{n} {one if n == 1 else many}")
    found = ", ".join(counts) if counts else "nothing to note"
    if checked_only:
        doc.para(doc.bold(f"Not applied yet: {change.get('summary', '')}") + f" Checked: {found}.")
    else:
        doc.para(f"Checked: {found}.")
    doc.bullets([
        f"{_SEVERITY_WORDS.get(str(f.get('severity')), ('note', ''))[0].capitalize()}: "
        f"{' '.join(str(x) for x in (f.get('message', ''), f.get('fix', '')) if x)}"
        for f in findings
    ])  # fmt: skip
    if checked_only:
        nxt = change.get("next")
        if nxt == "none":
            doc.para("It cannot be applied: a critical finding is refused on every surface.")
        else:
            anyway = ' --apply-anyway --reason "<why>"' if nxt == "apply anyway" else ""
            command = f"{prog} change apply --check-id {change.get('check_id')}{anyway}"
            doc.para(f"Apply it: {doc.code(command)}")
        return
    if change.get("can_undo"):
        command = f"{prog} change undo {change.get('id')}"
        doc.para(f"Undo: {doc.code(command)}")
    else:
        doc.para("This change cannot be undone from Signalbox.")
