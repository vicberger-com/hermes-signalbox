"""Per-stream JSON Lines logs under ``<data_dir>/logs`` (Q&A question 8).

One file per stream (``<stream>.jsonl``), user-only permissions, every string redacted before writing.
Lines longer than ``MAX_LINE_BYTES`` keep their header and replace ``fields`` with ``{"truncated": true}``.
No prompt or completion text is logged unless a module's debug stream is turned on (DESIGN.md section 7).
"""

from __future__ import annotations

import json
import os
import re
import stat
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hermes_signalbox.errors import SignalboxError, UsageError

MAX_LINE_BYTES = 16 * 1024
MAX_HEADER_CHARS = 256  # module, stream and event are cut to this before serialising (H1 B-4)
MAX_STREAM_BYTES = 20 * 1024 * 1024
_STREAM = re.compile(r"[a-z][a-z0-9_.-]{0,63}\Z")


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _redact_all(value: Any, redact: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [_redact_all(v, redact) for v in value]
    if isinstance(value, dict):
        # Keys too (H1 B-23): a module may use a secret as a field name. Keys that redact to the same text are
        # kept apart with a numeric suffix, so no field is silently dropped.
        out: dict[Any, Any] = {}
        for k, v in value.items():
            key = redact(k) if isinstance(k, str) else k
            n = 2
            base = key
            while key in out:
                key = f"{base}#{n}"
                n += 1
            out[key] = _redact_all(v, redact)
        return out
    return value


class JsonlLogSink:
    """Satisfies ``context.LogSink``."""

    def __init__(
        self,
        directory: Path,
        *,
        redact: Callable[[str], str] | None = None,
        clock: Callable[[], str] = _utc_now,
    ) -> None:
        self.directory = directory
        self._redact = redact or (lambda s: s)
        self._clock = clock
        self._lock = threading.Lock()
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    def write(self, module_id: str, stream: str, event: str, fields: Mapping[str, Any]) -> None:
        if not isinstance(stream, str) or not _STREAM.match(stream) or ".." in stream:
            raise UsageError(f"invalid log stream name {stream!r}")
        record: dict[str, Any] = {
            "ts": self._clock(), "module": str(module_id)[:MAX_HEADER_CHARS], "stream": stream,
            "event": str(event)[:MAX_HEADER_CHARS],
        }  # fmt: skip
        # default=str turns paths and other objects into text before redaction sees them
        record["fields"] = json.loads(json.dumps(dict(fields), default=str))
        record = _redact_all(record, self._redact)
        line = json.dumps(record, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"
        if len(line) > MAX_LINE_BYTES:
            # The header is bounded, so the whole record re-serialised with only the marker always fits and
            # stays valid JSON (H1 B-4: slicing bytes produced broken lines).
            record["fields"] = {"truncated": True}
            line = json.dumps(record, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)
        path = self.directory / f"{stream}.jsonl"
        with self._lock:
            # Bounded per stream (R1 review): at MAX_STREAM_BYTES the file becomes <stream>.1.jsonl, replacing
            # the previous one, so a stream never holds more than twice the limit on disk.
            try:
                if path.stat().st_size + len(line) > MAX_STREAM_BYTES:
                    os.replace(path, self.directory / f"{stream}.1.jsonl")
            except OSError:
                pass  # missing, or held open by another process (Windows): keep appending, rotate later
            fd = os.open(path, flags, 0o600)
            try:
                os.write(fd, line)
            finally:
                os.close(fd)


# reading (H6 WP4, V-8) ------------------------------------------------------------------------------------

_READ_LIMIT = MAX_STREAM_BYTES + MAX_LINE_BYTES  # a file the sink wrote is never larger


def _read_tail(path: Path) -> bytes | None:
    """The file's bytes, at most the last ``_READ_LIMIT``; ``None`` when there is no such file. Anything there
    that is not a regular file (a folder, a link, a device) is refused, not followed."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise SignalboxError(f"{path.name} in the logs folder is not a regular file; not read")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        size = os.fstat(fd).st_size
        if size > _READ_LIMIT:
            os.lseek(fd, size - _READ_LIMIT, os.SEEK_SET)
        chunks, left = [], min(size, _READ_LIMIT)
        while left > 0:
            chunk = os.read(fd, min(left, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        data = b"".join(chunks)
    finally:
        os.close(fd)
    if size > _READ_LIMIT:
        data = data.split(b"\n", 1)[1] if b"\n" in data else b""  # the first line was cut: drop it
    return data


def _when(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def read_module_log(
    directory: Path, module_id: str, streams: list[str], n: int, since: datetime | None = None
) -> tuple[list[dict[str, Any]], int]:
    """The last ``n`` records ``module_id`` wrote to ``streams`` (its declared ones), oldest first, and the
    number of lines that could not be read. Only ``<stream>.1.jsonl`` and ``<stream>.jsonl`` in ``directory``
    are opened, and only records the core stamped with ``module_id`` are kept: stream names are not owned, so
    another module may write to a file of the same name."""
    found: list[tuple[datetime, int, dict[str, Any]]] = []
    skipped = 0
    order = 0
    for stream in streams:
        if not _STREAM.match(stream) or ".." in stream:
            raise UsageError(f"invalid log stream name {stream!r}")
        for name in (f"{stream}.1.jsonl", f"{stream}.jsonl"):  # the rotated file holds the older records
            data = _read_tail(directory / name)
            if data is None:
                continue
            for raw in data.split(b"\n"):
                if not raw.strip():
                    continue
                try:
                    rec = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    skipped += 1
                    continue
                if not isinstance(rec, dict) or rec.get("module") != module_id:
                    continue
                when = _when(rec.get("ts"))
                if when is None:
                    skipped += 1
                    continue
                if since is not None and when < since:
                    continue
                fields = rec.get("fields")
                order += 1
                found.append((when, order, {
                    "ts": rec["ts"], "stream": str(rec.get("stream", stream)),
                    "event": str(rec.get("event", "")),
                    "fields": fields if isinstance(fields, dict) else {},
                }))  # fmt: skip
    found.sort(key=lambda item: (item[0], item[1]))
    return [rec for _, _, rec in found[-n:]], skipped
