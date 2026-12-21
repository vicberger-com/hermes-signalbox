"""H6 WP8 (ADR-0019, "Who may start a change"): a module change action the model asks for, run only after the
person approves that exact call in Hermes's own approval prompt.

The pieces, all registered by the Hermes adapter:

* The model tool ``signalbox_request_change`` (module id, action name, arguments).
* A ``pre_tool_call`` hook for that tool. It checks the change on the ADR-0019 path and returns Hermes's
  ``{"action": "approve", "message", "rule_key"}`` directive. Hermes then asks the person through its own
  gate (CLI prompt or gateway approval), and blocks when nobody can answer or the answer is no. The message
  states the module, the action and its declared meaning, every argument, and what the check found. The rule
  key is fresh for every call, so answering "session" or "always" never approves another call.
* A ``post_approval_response`` hook. Hermes reports there what was answered for that rule key; only a
  person's "once", "session" or "always" marks the call approved. Hermes's smart approval (an auxiliary LLM,
  ``decided_by = "aux_llm"``) is not a person, so it approves nothing here.
* The tool handler applies only a call a person approved: the same session, the same call id when Hermes
  gives one, exactly the arguments approved, once, within ``APPROVAL_TTL_S``. It applies the check made for
  the prompt, so a state that moved in between refuses the apply ("check it again").

Refused before any prompt, so the person is never asked to approve what Signalbox would not run:

* approvals bypassed (``--yolo``, the gateway's ``/yolo``, ``approvals.mode: off``), or Signalbox cannot
  tell (no Hermes approval gate to ask). Then no person approves anything.
* a request that cannot be checked (no such module or action, arguments that are not an object).
* an action that changes nothing (the model runs those itself with ``signalbox_modules``).
* a high or critical finding: an "apply anyway" is a person's own decision with a reason, at the terminal or
  in the dashboard, never a yes in a prompt the model started.

The change is recorded as actor ``hermes-approved``, with ``requested_by = hermes`` and the user as approver.

What this cannot do: tell whether the person read the prompt. It relies on Hermes's gate to show it to a
person and report a person's answer; both are Hermes's own, host-owned code.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
import unicodedata
from collections.abc import Callable, Mapping
from typing import Any

from hermes_signalbox.changes import APPROVED_ACTOR
from hermes_signalbox.errors import SignalboxError

TOOL = "signalbox_request_change"
RULE_PREFIX = "signalbox-change:"
APPROVAL_TTL_S = 900.0  # the change desk's check lifetime (CHECK_TTL_S): an approval cannot outlive its check
MAX_OPEN = 50
PERSON_YES = frozenset({"once", "session", "always"})
WHY_NOT = {
    "deny": "The person denied it.",
    "timeout": "Nobody answered in time.",
    "cancelled": "The approval prompt was withdrawn before anyone answered.",
    "notify_failed": "Hermes could not show the approval prompt.",
}
_VALUE_LIMIT = 200
__all__ = ["APPROVED_ACTOR", "RULE_PREFIX", "SCHEMA", "TOOL", "ApprovedChanges"]

_clock: Callable[[], float] = time.time

SCHEMA = {
    "name": TOOL,
    "description": (
        "Ask for one Signalbox module action that changes state (for example switching a model on in the "
        "resources registry). It runs only if the user approves this exact call in Hermes's approval prompt, "
        "which shows the module, the action, every argument and what Signalbox's check found. Each approval "
        "covers one call. Refused when approvals are bypassed. Read-only actions: use signalbox_modules."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "module id"},
            "name": {
                "type": "string",
                "description": "the module action, as listed by signalbox_modules show",
            },
            "args": {"type": "object", "description": "the action's arguments"},
        },
        "required": ["id", "name", "args"],
    },
}


def _one_line(value: Any, limit: int = _VALUE_LIMIT) -> str:
    """One line of plain text for the prompt: control and format characters (terminal escapes, bidirectional
    overrides) dropped, so a model-chosen argument cannot redraw or reorder what the person reads."""
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    text = "".join(c if unicodedata.category(c) not in ("Cc", "Cf") else " " for c in text)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _fingerprint(args: Mapping[str, Any], session: str) -> str:
    raw = json.dumps(
        {"id": args.get("id"), "name": args.get("name"), "args": args.get("args"), "session": session},
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class ApprovedChanges:
    """The approval ledger between Hermes's gate and the change desk. ``bypassed`` answers whether Hermes's
    approvals are bypassed for the current session; raising means Signalbox cannot tell, which blocks."""

    def __init__(self, core: Any, bypassed: Callable[[], bool]) -> None:
        self.core = core
        self._bypassed = bypassed
        self._lock = threading.Lock()
        self._open: dict[str, dict[str, Any]] = {}  # rule key -> the asked call

    # --- the hook before the call --------------------------------------------------------------------------

    def pre_tool_call(self, **kw: Any) -> dict[str, Any] | None:
        if kw.get("tool_name") != TOOL:
            return None
        try:
            return self._ask(kw)
        except Exception as exc:  # never let the call through on an error here
            return self._block(f"Signalbox did not ask: {self._reason(exc)}")

    def _ask(self, kw: Mapping[str, Any]) -> dict[str, Any]:
        args = kw.get("args")
        if not isinstance(args, Mapping):
            return self._block("Signalbox did not ask: the request is not an object.")
        try:
            bypassed = bool(self._bypassed())
        except Exception:
            return self._block(
                "Signalbox cannot tell whether Hermes's approvals are on, so no person could approve this "
                "change. Ask the user to run it with /signalbox or the signalbox command."
            )
        if bypassed:
            return self._block(
                "Hermes's approvals are bypassed (--yolo, /yolo or approvals.mode: off), so no person would "
                "approve this change. Signalbox does not run it. Ask the user to run it with /signalbox."
            )
        module_id, name, action_args = args.get("id"), args.get("name"), args.get("args")
        if (
            not isinstance(module_id, str)
            or not isinstance(name, str)
            or not isinstance(action_args, Mapping)
        ):
            return self._block("Signalbox did not ask: give id and name as text and args as an object.")
        try:
            listed = self.core.run(
                "module", "actions", {"id": module_id, "action": name}, actor=APPROVED_ACTOR
            )
        except Exception as exc:
            return self._block(f"Signalbox did not ask: {self._reason(exc)}")
        [row] = listed["actions"]
        if row.get("changes_state") is not True:
            return self._block(
                f"{module_id} {name} changes nothing, so it needs no approval: run it with signalbox_modules "
                "(action run)."
            )
        params = {"id": module_id, "action": name, "args": dict(action_args)}
        try:
            check = self.core.run(
                "change", "check", {"op": "module action", "args": params}, actor=APPROVED_ACTOR
            )
        except Exception as exc:
            return self._block(f"Signalbox did not ask: {self._reason(exc)}")
        if check.get("highest") in ("high", "critical"):
            found = " ".join(
                _one_line(f.get("message", ""), 300)
                for f in check.get("findings", [])
                if f.get("severity") in ("high", "critical")
            )
            how = (
                "A critical finding is refused on every surface."
                if check["highest"] == "critical"
                else f"If the user wants it anyway, they run: signalbox module action {module_id} "
                f"--action {name} "
                '... --apply-anyway --reason "<why>" (or Apply anyway in the dashboard).'
            )
            return self._block(f"Signalbox did not ask: its check found: {found} {how}")
        rule_key = RULE_PREFIX + secrets.token_hex(8)
        session = str(kw.get("session_id") or "")
        entry = {
            "fingerprint": _fingerprint(args, session),
            "call": str(kw.get("tool_call_id") or ""),
            "check_id": str(check.get("check_id") or ""),
            "at": _clock(),
            "answer": "",
            "decided_by": "",
        }
        with self._lock:
            self._expire()
            while len(self._open) >= MAX_OPEN:
                self._open.pop(next(iter(self._open)))
            self._open[rule_key] = entry
        return {"action": "approve", "message": self._prompt(module_id, name, row, action_args, check),
                "rule_key": rule_key}  # fmt: skip

    def _prompt(
        self,
        module_id: str,
        name: str,
        row: Mapping[str, Any],
        args: Mapping[str, Any],
        check: Mapping[str, Any],
    ) -> str:
        meanings = {a["name"]: a.get("meaning") or "" for a in row.get("args", []) if isinstance(a, Mapping)}
        listed = "; ".join(
            f"{_one_line(k, 60)} = {_one_line(v)}"
            + (f" ({_one_line(meanings[k], 120)})" if meanings.get(k) else "")
            for k, v in args.items()
        )
        found = " ".join(
            _one_line(f.get("message", ""), 300) for f in check.get("findings", []) if isinstance(f, Mapping)
        )
        undo = "It can be undone afterwards with change undo." if check.get("can_undo") else (
            "Signalbox cannot undo it afterwards.")  # fmt: skip
        return " ".join(
            part
            for part in (
                f"The model asks Signalbox to change something: module {module_id}, action {name}:",
                _one_line(row.get("meaning") or "(no meaning declared)", 300),
                f"Arguments: {listed or 'none'}.",
                f"Signalbox's check: {_one_line(check.get('summary', ''), 300)}",
                found,
                undo,
                "Approving runs this one call only.",
            )
            if part
        )

    # --- the answer -----------------------------------------------------------------------------------------

    def post_approval_response(self, **kw: Any) -> None:
        key = str(kw.get("pattern_key") or "")
        if not key.startswith("plugin_rule:" + RULE_PREFIX):
            return
        rule_key = key[len("plugin_rule:") :]
        with self._lock:
            entry = self._open.get(rule_key)
            if entry is None or entry["answer"]:
                return  # the first answer stands
            entry["answer"] = str(kw.get("choice") or "")
            entry["decided_by"] = str(kw.get("decided_by") or "")

    # --- the call -------------------------------------------------------------------------------------------

    def tool(self, args: dict[str, Any], **kw: Any) -> str:
        session = str(kw.get("session_id") or "")
        call = str(kw.get("tool_call_id") or "")
        fingerprint = _fingerprint(args if isinstance(args, Mapping) else {}, session)
        with self._lock:
            self._expire()
            found = [
                (k, e)
                for k, e in self._open.items()
                if e["fingerprint"] == fingerprint and (not call or not e["call"] or e["call"] == call)
            ]
            answered = [(k, e) for k, e in found if e["answer"]]
            pick = answered or found
            entry: dict[str, Any] | None = None
            if pick:
                key, entry = pick[0]
                self._open.pop(key)  # used once, whatever the answer was
        if entry is None or not entry["answer"]:
            return self._refuse(
                "Not applied: no person approved this call in Hermes's approval prompt. Each approval covers "
                "one call with exactly the arguments shown."
            )
        if entry["decided_by"] == "aux_llm" or entry["answer"].startswith("smart_"):
            return self._refuse(
                "Not applied: this call was decided by Hermes's smart approval, not by a person. "
                "Signalbox runs "
                "a change the model asks for only when a person approves it."
            )
        if entry["answer"] not in PERSON_YES:
            why = WHY_NOT.get(entry["answer"], f"The approval answer was {_one_line(entry['answer'], 40)!r}.")
            return self._refuse(f"Not applied: {why} Nothing was changed.")
        try:
            result = self.core.run("change", "apply", {"check_id": entry["check_id"]}, actor=APPROVED_ACTOR)
        except Exception as exc:
            return self._refuse(self._reason(exc))
        change = result.get("change", {}) if isinstance(result, Mapping) else {}
        message = f"Applied, approved by the user: {change.get('summary', '')}"
        if change.get("can_undo"):
            message += f" To undo it: change undo {change.get('id', '')}"
        out = dict(result) if isinstance(result, Mapping) else {"result": result}
        out["message"] = message.strip()
        return json.dumps({"ok": True, "result": self.core.redactor.redact_obj(out)}, default=str)

    # --- helpers --------------------------------------------------------------------------------------------

    def _expire(self) -> None:
        now = _clock()
        for key in [k for k, e in self._open.items() if now - e["at"] >= APPROVAL_TTL_S]:
            self._open.pop(key)

    @staticmethod
    def _reason(exc: BaseException) -> str:
        if isinstance(exc, SignalboxError) and exc.args:
            return _one_line(exc.args[0], 400)
        return f"an internal error ({type(exc).__name__})"

    @staticmethod
    def _block(message: str) -> dict[str, Any]:
        return {"action": "block", "message": message}

    def _refuse(self, message: str) -> str:
        return json.dumps(
            {"ok": False, "error": "not_applied", "message": self.core.redactor.redact(message)}
        )


def hermes_bypassed() -> bool:
    """Whether Hermes's approvals are bypassed for the current session: Hermes's own canonical check (process
    ``--yolo``, the session's ``/yolo``, ``approvals.mode: off``). Raises when Hermes has no such gate, which
    the caller treats as "cannot tell"."""
    try:  # Hermes after v0.23 moved the gate into the approval package
        from approval.gate import (  # type: ignore[import-not-found, import-untyped, unused-ignore]
            is_approval_bypass_active,
        )
    except ImportError:  # Hermes v0.23 (the version CI pins)
        from tools.approval import (  # type: ignore[import-not-found, import-untyped, unused-ignore, no-redef]
            is_approval_bypass_active,
        )

    return bool(is_approval_bypass_active())
