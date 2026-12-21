"""H6 WP9b-3 (ADR-0019, Q-SY-H6-WP9b3-1 1a): write one module setting into ``config.toml``.

Python reads TOML (``tomllib``) but cannot write it, and Signalbox has no runtime dependencies. The file is
the operator's own, with comments and an order they chose, so it is never rewritten: only the one key's line
in ``[modules.<id>]`` changes (its trailing comment kept), a new key goes at the end of that table, and a
missing table is added at the end of the file. Every other byte stays as it was.

Each result is read back with ``tomllib`` and must equal the old document with exactly that one key changed.
When it does not (an inline table, dotted keys, a value written over several lines), nothing is written and
the error says to edit the file by hand.
"""

from __future__ import annotations

import copy
import json
import os
import re
import secrets
import shutil
import time
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hermes_signalbox.errors import ConfigError, UsageError

if TYPE_CHECKING:
    from hermes_signalbox.manifest import Setting

KEEP_BACKUPS = 20

_HEADER = re.compile(r"^\s*\[")
_KEY = re.compile(r"^[A-Za-z0-9_-]+\Z")


def toml_value(value: Any) -> str:
    """``value`` (a setting: integer, boolean, string or list of strings) written as TOML."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)  # a JSON string is a valid TOML basic string
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return "[" + ", ".join(json.dumps(v, ensure_ascii=False) for v in value) + "]"
    raise ConfigError(f"cannot write a value of type {type(value).__name__}")


_YES, _NO = ("true", "yes", "1", "on"), ("false", "no", "0", "off")


def parse_setting(spec: Setting, raw: str) -> Any:
    """A typed value (the settings command's ``--value``, a dashboard field) read by the setting's declared
    type and checked against its range and choices (ADR-0017). A list is a JSON array or comma-separated
    text."""
    text = raw.strip()
    value: Any
    if spec.type == "integer":
        try:
            value = int(text, 10)
        except ValueError:
            raise UsageError(f"{spec.key}: expected an integer, got {_short(raw)}") from None
    elif spec.type == "boolean":
        if text.lower() not in _YES + _NO:
            raise UsageError(f"{spec.key}: expected true or false, got {_short(raw)}")
        value = text.lower() in _YES
    elif spec.type == "list":
        if text.startswith("["):
            try:
                value = json.loads(text)
            except ValueError:
                raise UsageError(
                    f"{spec.key}: expected a JSON array of strings or comma-separated text"
                ) from None
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise UsageError(f"{spec.key}: expected a list of strings")
        else:
            value = [part.strip() for part in text.split(",") if part.strip()]
    else:
        value = raw
    if spec.type == "integer" and (
        (spec.minimum is not None and value < spec.minimum)
        or (spec.maximum is not None and value > spec.maximum)
    ):
        low = "any" if spec.minimum is None else spec.minimum
        high = "any" if spec.maximum is None else spec.maximum
        raise UsageError(f"{spec.key}: must be from {low} to {high}, got {value}")
    if spec.choices and not set([value] if spec.type == "string" else value) <= set(spec.choices):
        raise UsageError(f"{spec.key}: must be one of {', '.join(spec.choices)}")
    return value


def as_text(value: Any) -> str:
    """``value`` as the text ``parse_setting`` reads back to the same value (the undo of a change)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _short(raw: str) -> str:
    return repr(raw[:40])


def write_atomically(path: Path, text: str, backups: Path, keep: int = KEEP_BACKUPS) -> None:
    """Replace ``path`` with ``text`` in one step, keeping a copy of the file it replaces in ``backups``."""
    if path.exists():
        backups.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
        shutil.copy2(path, backups / f"config-{stamp}-{secrets.token_hex(3)}.toml")
        for old in sorted(backups.glob("config-*.toml"), key=lambda p: p.stat().st_mtime)[:-keep]:
            old.unlink(missing_ok=True)
    temp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        with open(temp, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _parse(text: str) -> dict[str, Any]:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"config.toml cannot be read: {exc}") from None


def current_value(text: str, module_id: str, key: str) -> Any | None:
    """The value ``[modules.<module_id>] <key>`` has in ``text``; None when it is not set."""
    table = _parse(text).get("modules", {}).get(module_id, {})
    return table.get(key) if isinstance(table, dict) else None


def _header_for(line: str, module_id: str) -> bool:
    """Whether ``line`` opens ``[modules.<id>]`` (bare or quoted id, spaces allowed, a comment after it)."""
    body = line.split("#", 1)[0].strip()
    if not (body.startswith("[") and body.endswith("]")) or body.startswith("[["):
        return False
    parts = [p.strip().strip('"').strip("'") for p in body[1:-1].split(".")]
    return parts == ["modules", module_id]


def _comment(line: str, key: str) -> str:
    """The trailing comment of ``key = value  # comment``, with the spaces before it; empty when none. A ``#``
    inside a string is not a comment: the first ``#`` whose left side reads as TOML on its own is."""
    for i, ch in enumerate(line):
        if ch != "#":
            continue
        try:
            tomllib.loads(line[:i])
        except tomllib.TOMLDecodeError:
            continue
        start = len(line[:i].rstrip())
        return line[start:]
    return ""


def _key_of(line: str) -> str | None:
    head, eq, _ = line.partition("=")
    if not eq:
        return None
    name = head.strip().strip('"').strip("'")
    return name if _KEY.match(name) else None


def set_key(text: str, module_id: str, key: str, value: Any | None) -> str:
    """``text`` with ``[modules.<module_id>] <key>`` set to ``value``, or removed when ``value`` is None."""
    old = _parse(text)
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    start = next((i for i, line in enumerate(lines) if _header_for(line, module_id)), None)
    if start is None:
        if value is None:
            out = text
        else:
            body = text if not text or text.endswith(("\n", "\r\n")) else text + newline
            gap = newline if body.strip() else ""
            out = f"{body}{gap}[modules.{module_id}]{newline}{key} = {toml_value(value)}{newline}"
    else:
        end = next((i for i in range(start + 1, len(lines)) if _HEADER.match(lines[i])), len(lines))
        found = next((i for i in range(start + 1, end) if _key_of(lines[i]) == key), None)
        if found is not None:
            line = lines[found]
            ending = line[len(line.rstrip("\r\n")) :] or newline
            if value is None:
                del lines[found]
            else:
                indent = line[: len(line) - len(line.lstrip())]
                comment = _comment(line.rstrip("\r\n"), key)
                lines[found] = f"{indent}{key} = {toml_value(value)}{comment}{ending}"
        elif value is not None:
            last = end
            while last > start + 1 and not lines[last - 1].strip():
                last -= 1
            if not lines[last - 1].endswith(("\n", "\r")):
                lines[last - 1] += newline
            lines.insert(last, f"{key} = {toml_value(value)}{newline}")
        out = "".join(lines)
    expected = copy.deepcopy(old)
    table = expected.setdefault("modules", {}).setdefault(module_id, {})
    if value is None:
        table.pop(key, None)
        if not table and module_id not in old.get("modules", {}):
            del expected["modules"][module_id]
        if not expected["modules"] and "modules" not in old:
            del expected["modules"]
    else:
        table[key] = value
    try:
        got = tomllib.loads(out)
    except tomllib.TOMLDecodeError:
        got = None
    if got != expected:
        raise ConfigError(
            f"Signalbox cannot change modules.{module_id}.{key} in config.toml safely, because of how the "
            "file writes that table (an inline table, dotted keys, or a value over several lines). Edit it "
            "by hand."
        )
    return out
