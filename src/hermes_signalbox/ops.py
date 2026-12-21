"""The operations table: one definition per ``(noun, verb)``, shared by the CLI, the control API and the
Hermes tools so every surface behaves the same (spec section 3, CLI and Control API).

Each operation declares typed parameters; ``validate`` rejects unknown, missing or mistyped parameters with
``UsageError`` (CLI exit 2, HTTP 400). ``offline`` marks operations that are safe to run directly against the
data directory when no daemon is running (they do not need a live module instance).
"""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import hermes_signalbox
from hermes_signalbox.capabilities import CAPABILITIES
from hermes_signalbox.errors import CapabilityDenied, SignalboxError
from hermes_signalbox.errors import (
    UsageError as UsageError,  # re-exported: older imports use hermes_signalbox.ops
)
from hermes_signalbox.hostinfo import profile
from hermes_signalbox.manifest import core_compatibility, settings_in_effect

if TYPE_CHECKING:
    from hermes_signalbox.core import Core


# The actor the Hermes adapter uses for model-initiated tool calls. Human paths use other actors.
MODEL_ACTOR = "hermes"
DASHBOARD_ACTOR = (
    "dashboard"  # H6 WP4 (#242 A-4): the dashboard's requests, apart from the control API's "api"
)
# What the model actor may run at all, enforced in the core (R1 review): the adapter's tool list is not the
# only guard. Module actions are further limited to read-only ones in run_action.
MODEL_OPS = frozenset(
    {
        ("module", "list"),
        ("module", "show"),
        ("module", "activate"),
        ("module", "health"),
        ("module", "action"),
        ("audit", "verify"),
        ("audit", "tail"),
        ("host", "profile"),
        ("report", "show"),
        ("config", "show"),
        ("module", "panel"),
    }
)


@dataclass(frozen=True)
class Param:
    kind: type
    required: bool = True
    default: Any = None
    minimum: int | None = None
    maximum: int | None = None
    help: str = ""


@dataclass(frozen=True)
class Operation:
    noun: str
    verb: str
    description: str
    fn: Callable[[Core, dict[str, Any], str], Any]
    params: Mapping[str, Param] = field(default_factory=dict)
    offline: bool = False
    # H1 B-2: False for operations that do network work (git) and take the core lock only where they need it
    locked: bool = True

    def validate(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        unknown = set(raw) - set(self.params)
        if unknown:
            raise UsageError(f"unknown parameter(s) {sorted(unknown)} for '{self.noun} {self.verb}'")
        out: dict[str, Any] = {}
        for name, spec in self.params.items():
            if name not in raw:
                if spec.required:
                    raise UsageError(f"missing parameter {name!r} for '{self.noun} {self.verb}'")
                out[name] = spec.default
                continue
            value = raw[name]
            if not isinstance(value, spec.kind) or (spec.kind is int and isinstance(value, bool)):
                raise UsageError(f"parameter {name!r} must be {spec.kind.__name__}")
            number = value if isinstance(value, int) else 0
            if spec.kind is int and (
                (spec.minimum is not None and number < spec.minimum)
                or (spec.maximum is not None and number > spec.maximum)
            ):
                raise UsageError(f"parameter {name!r} must be between {spec.minimum} and {spec.maximum}")
            out[name] = value
        return out


OPERATIONS: dict[tuple[str, str], Operation] = {}

ID = Param(str, help="module id")
CAP = Param(str, help="capability id")


def op(
    noun: str, verb: str, description: str, *, offline: bool = False, locked: bool = True, **params: Param
) -> Callable[..., Any]:
    def register(
        fn: Callable[[Core, dict[str, Any], str], Any],
    ) -> Callable[[Core, dict[str, Any], str], Any]:
        OPERATIONS[(noun, verb)] = Operation(noun, verb, description, fn, params, offline, locked)
        return fn

    return register


def _info(core: Core, module_id: str) -> dict[str, Any]:
    info = core.manager.info(module_id)
    manifest = core.manager.manifest(module_id)
    granted = core.policy.granted(module_id)
    return {
        "id": info.id,
        "version": info.version,
        "status": info.status.value,
        "mode": info.mode,
        "isolation": info.isolation,
        "error": info.error,
        "requested": sorted(manifest.requested),
        "granted": sorted(granted),
        # H1 D-8: what the module needs to start and does not hold yet
        "missing_grants": sorted(set(manifest.requested) - set(manifest.optional) - granted),
    }


def _source(core: Core, module_id: str) -> dict[str, Any]:
    """Where a module comes from (H5 WP3, #210)."""
    manifest = core.manager.manifest(module_id)
    if manifest.update_source != "git":
        return {"kind": "bundled"}
    return {
        "kind": "git",
        "url": manifest.update_url,
        "ref": core.updates.installed_ref(module_id),
        "channel": manifest.update_channel,
    }


def _update_state(core: Core, module_id: str) -> dict[str, Any]:
    """Whether an update is known, from the last check only. It never contacts the network: checks are made
    by the ``updates`` module or ``module check_updates`` (H5 WP3, #210)."""
    if core.manager.manifest(module_id).update_source != "git":
        return {"state": "bundled"}  # updates together with Signalbox
    installed = core.updates.installed_ref(module_id)
    last = core.updates.last_check(module_id)
    if last is None:
        return {"state": "not_checked", "installed": installed}
    age, row = last
    out: dict[str, Any] = {
        "state": "up_to_date",
        "installed": installed,
        "checked_minutes_ago": int(age // 60),
    }
    if "available" not in row or row.get("error"):
        out["state"] = "check_failed"
    elif row["available"] != installed:
        out["state"] = "available"
        out["available"] = row["available"]
    return out


def _known_capability(name: str) -> str:
    """An unknown capability name is a usage error (exit 2), not a denial (H1 D-26)."""
    if name not in CAPABILITIES:
        raise UsageError(f"unknown capability {name!r}; known: {', '.join(sorted(CAPABILITIES))}")
    return name


@op("module", "list", "List every discovered module with status, mode and capabilities.", offline=True)
def _module_list(core: Core, p: dict[str, Any], actor: str) -> Any:
    return [_info(core, i) for i in core.manager.ids()]


@op(
    "module",
    "show",
    "Show one module, including its declared contributions and live panels.",
    offline=True,
    id=ID,
)
def _module_show(core: Core, p: dict[str, Any], actor: str) -> Any:
    manifest = core.manager.manifest(p["id"])
    return {
        **_info(core, p["id"]),
        "summary": manifest.summary,
        "license": manifest.license,
        # H5 WP3 (#210): where it comes from, its links (https only, by schema), the last known update state
        "source": _source(core, p["id"]),
        "links": {k: v for k, v in (("homepage", manifest.homepage), ("docs", manifest.docs)) if v},
        "based_on": [dict(entry) for entry in manifest.based_on],
        "update": _update_state(core, p["id"]),
        # H6 WP3: shown before Start and Stop are confirmed (ADR-0017)
        "effects": {"start": manifest.start_effect, "stop": manifest.stop_effect},
        "contributes": {k: list(v) for k, v in manifest.contributes.items()},
        "net_hosts": list(manifest.net_hosts),
        "secrets": list(manifest.secrets),
        # H1 B-10: what process.spawn may run; "any" is the blanket grant the prompt must show.
        "programs": ("any" if manifest.programs is None else list(manifest.programs))
        if "process.spawn" in manifest.requested
        else [],
        # H1 A-20: the 1.0 transition note ("outdated") for a module still on the old template's "<1"
        "requires_core": manifest.requires_core,
        "requires_core_note": core_compatibility(manifest.requires_core, hermes_signalbox.__version__)[1],
        "panels": core.panels.panels(p["id"]),
        # H4 R1-F8: the process that runs the modules; None when nobody hosts this data directory
        "host_pid": core.host_pid(),
    }


@op("module", "grant", "Grant a requested capability to a module.", offline=True, id=ID, capability=CAP)
def _module_grant(core: Core, p: dict[str, Any], actor: str) -> Any:
    core.policy.grant(p["id"], _known_capability(p["capability"]), actor=actor)
    return {"granted": sorted(core.policy.granted(p["id"]))}


@op("module", "revoke", "Revoke a capability from a module.", offline=True, id=ID, capability=CAP)
def _module_revoke(core: Core, p: dict[str, Any], actor: str) -> Any:
    core.policy.revoke(p["id"], _known_capability(p["capability"]), actor=actor)
    stopped = False
    manifest = core.manager.manifest(p["id"])
    if (p["capability"] in manifest.requested and p["capability"] not in manifest.optional
            and core.manager.info(p["id"]).status.value == "active"):  # fmt: skip
        # Hooks, gates, middleware and jobs were registered under the old grant; stopping the module removes
        # them all (M6 review). Optional capabilities are checked at run time instead.
        core.manager.deactivate(p["id"], actor=actor, reason=f"revoked {p['capability']}")
        stopped = True
    return {"granted": sorted(core.policy.granted(p["id"])), "deactivated": stopped}


@op("module", "mode", "Set activation mode: manual, auto or disabled.", offline=True, id=ID, mode=Param(str))
def _module_mode(core: Core, p: dict[str, Any], actor: str) -> Any:
    core.manager.set_mode(p["id"], p["mode"], actor=actor)
    return {"mode": core.manager.info(p["id"]).mode}


def _require_host(core: Core) -> None:
    if not core.hosting:
        raise SignalboxError(
            "this process does not host modules; use the one that does (daemon or hosting Hermes session)"
        )


@op("module", "activate", "Start a module (needs the hosting process: daemon or Hermes session).", id=ID)
def _module_activate(core: Core, p: dict[str, Any], actor: str) -> Any:
    _require_host(core)
    mode = core.manager.info(p["id"]).mode
    if actor == MODEL_ACTOR and mode != "auto":
        # H1 C-6 (decision D8): a module the operator keeps manual or disabled is started by the operator only
        core.audit.append(actor=actor, action="policy.denied", module=p["id"],
                          detail={"operation": "module activate", "reason": f"mode {mode}"})  # fmt: skip
        raise CapabilityDenied(
            f"module {p['id']!r} is in {mode} mode: only the operator can start it (the model may start auto "
            "modules)"
        )
    core.manager.activate(p["id"], actor=actor)
    return _info(core, p["id"])


@op("module", "deactivate", "Stop a running module.", id=ID)
def _module_deactivate(core: Core, p: dict[str, Any], actor: str) -> Any:
    _require_host(core)
    core.manager.deactivate(p["id"], actor=actor)
    return _info(core, p["id"])


@op(
    "module", "health", "Run a module's health check.", id=ID,
    probe=Param(bool, required=False, default=False,
                help="report a check that raises without stopping the module (what the dashboard reads)"),
)  # fmt: skip
def _module_health(core: Core, p: dict[str, Any], actor: str) -> Any:
    _require_host(core)
    # #242 A-7: a read must not change state, so the dashboard probes; an explicit check still fails closed
    ok, detail = core.manager.health(p["id"], fail_closed=not p.get("probe"))
    return {"ok": ok, "detail": detail, "host_pid": core.host_pid()}


@op(
    "module",
    "panel",
    "Show one of a running module's panels as labelled fields and tables.",
    id=ID,
    panel=Param(str),
)
def _module_panel(core: Core, p: dict[str, Any], actor: str) -> Any:
    _require_host(core)
    if core.manager.info(p["id"]).status.value != "active":
        raise SignalboxError(f"module {p['id']!r} is not active; start it with 'module activate {p['id']}'")
    return core.panels.render(p["id"], p["panel"])


@op(
    "module", "remove", "Stop and forget a module; drops its grants, and its data unless keep_data is true.",
    offline=True, id=ID, keep_data=Param(bool, required=False, default=False),
)  # fmt: skip
def _module_remove(core: Core, p: dict[str, Any], actor: str) -> Any:
    host = None if core.hosting else core.host_pid()
    if host is not None:
        # H4 R1-F9: the hosting process would keep running the module, with its hooks, on grants and data
        # this process just dropped. The daemon's own API runs this in the host; Hermes's restricted API and
        # the offline path cannot, so the operator removes it where it runs.
        raise SignalboxError(
            f"process {host} hosts this data directory and may be running {p['id']!r}; remove it there "
            f"('/signalbox module remove {p['id']}' in a Hermes chat), or stop that process first"
        )
    core.manager.remove(p["id"], actor=actor, keep_data=p["keep_data"])
    return {"removed": p["id"]}


@op(
    "module", "action", "Run an action a running module registered (ADR-0002).", id=ID,
    action=Param(str, help="action name"), args=Param(dict, required=False, help="action arguments (JSON)"),
)  # fmt: skip
def _module_action(core: Core, p: dict[str, Any], actor: str) -> Any:
    _require_host(core)
    args = _typed_args(core, p["id"], p["action"], p["args"] or {})
    return run_action(core, p["id"], p["action"], args, actor=actor,
                      read_only_only=actor == MODEL_ACTOR)  # fmt: skip


# H6 WP9a (ADR-0019): the change path. A change runs through ``core.changes`` whichever operation names it;
# these three let a surface check first and apply what was checked (the dashboard's Check, then Apply), and
# undo a recorded change. A check is held by the process that made it (the daemon), for 15 minutes, and is
# used once; so check and apply are live operations, while undo reads the change record and runs offline.
@op(
    "change", "check", "Check a change and show what it would do, without applying it.",
    op=Param(str, help='the operation, such as "module grant"'),
    args=Param(dict, help="its arguments (JSON), as the operation takes them"),
)  # fmt: skip
def _change_check(core: Core, p: dict[str, Any], actor: str) -> Any:
    noun, _, verb = str(p["op"]).strip().partition(" ")
    operation = lookup(noun, verb)
    if any(k in p["args"] for k in ("apply_anyway", "reason", "check_id")):
        raise UsageError("a check takes the change only; consent is given when it is applied")
    return core.changes.check(noun, verb, operation.validate(p["args"]), actor)


@op(
    "change", "apply", "Apply a change that was checked, as it was checked.",
    check_id=Param(str, help="the check the change was shown in"),
    apply_anyway=Param(bool, required=False, default=False, help="apply despite a high finding"),
    reason=Param(str, required=False, default="", help="why it is applied anyway (kept in the audit log)"),
)  # fmt: skip
def _change_apply(core: Core, p: dict[str, Any], actor: str) -> Any:
    return core.changes.apply(
        p["check_id"], {"apply_anyway": p["apply_anyway"], "reason": p["reason"]}, actor
    )


@op(
    "change", "undo", "Undo a recorded change, checked like any other change.", offline=True,
    id=Param(str, help="the change id"),
    apply_anyway=Param(bool, required=False, default=False, help="apply despite a high finding"),
    reason=Param(str, required=False, default="", help="why it is applied anyway (kept in the audit log)"),
)  # fmt: skip
def _change_undo(core: Core, p: dict[str, Any], actor: str) -> Any:
    return core.changes.undo(p["id"], {"apply_anyway": p["apply_anyway"], "reason": p["reason"]}, actor)


# H6 WP9b-2 (ADR-0019): configuration sessions. Reading and ending them is for the person (not in MODEL_OPS).
@op(
    "change", "list", "List recent changes, newest first, with the configuration session of each.",
    offline=True,
    n=Param(int, required=False, default=50, minimum=1, maximum=500),
)  # fmt: skip
def _change_list(core: Core, p: dict[str, Any], actor: str) -> Any:
    return {"changes": core.changes.recent(p["n"]), "sessions": core.changes.sessions.summaries()}


@op(
    "change", "recap", "The security recap of a configuration session (the open or latest one by default).",
    offline=True,
    session=Param(str, required=False, default="", help="the session id"),
    since=Param(int, required=False, default=0, minimum=0, help="every change since then (Unix seconds)"),
)  # fmt: skip
def _change_recap(core: Core, p: dict[str, Any], actor: str) -> Any:
    if p["session"] and p["since"]:
        raise UsageError("give a session or a period (since), not both")
    return core.changes.sessions.recap(p["session"], p["since"])


@op("change", "finish", "Finish the open configuration session and show its recap.", offline=True)
def _change_finish(core: Core, p: dict[str, Any], actor: str) -> Any:
    core.changes.sessions.roll()
    return core.changes.sessions.close("finish")


@op(
    "change", "undo_session", "Undo every change of a configuration session, newest first.", offline=True,
    id=Param(str, help="the session id"),
    apply_anyway=Param(bool, required=False, default=False, help="apply despite a high finding"),
    reason=Param(str, required=False, default="", help="why it is applied anyway (kept in the audit log)"),
)  # fmt: skip
def _change_undo_session(core: Core, p: dict[str, Any], actor: str) -> Any:
    return core.changes.undo_session(
        p["id"], {"apply_anyway": p["apply_anyway"], "reason": p["reason"]}, actor
    )


_WHOLE = re.compile(r"-?\d{1,18}\Z")
_YES, _NO = ("true", "yes", "1", "on"), ("false", "no", "0", "off")


def _typed_args(core: Core, module_id: str, name: str, raw: Any) -> Any:
    """H6 WP2: text values (``--arg KEY=VALUE``, chat ``key=value``) converted by the action's declared
    argument types (ADR-0017). Values that are not text, undeclared actions and undeclared arguments pass
    unchanged, so
    ``run_action`` keeps checking them exactly as before."""
    if not isinstance(raw, Mapping):
        return raw
    try:
        declared = core.manager.manifest(module_id).actions.get(name)
    except SignalboxError:
        return raw
    if declared is None:
        return raw
    out = dict(raw)
    for key, value in raw.items():
        arg = declared.args.get(key)
        if arg is None or not isinstance(value, str):
            continue
        if arg.type == "integer":
            if not _WHOLE.match(value.strip()):
                raise UsageError(
                    f"argument {key!r} of action {name!r} must be a whole number, got {value[:40]!r}"
                )
            out[key] = int(value)
        elif arg.type == "boolean":
            word = value.strip().lower()
            if word not in _YES + _NO:
                raise UsageError(
                    f"argument {key!r} of action {name!r} must be true or false, got {value[:40]!r}"
                )
            out[key] = word in _YES
    return out


def _placeholder(arg: str) -> str:
    """A value placeholder no shell reads specially (``<x>`` is a redirection; ``$X`` an expansion)."""
    return arg.upper()


@op(
    "module", "actions",
    "List what a module's actions do, whether each changes something, and the exact command (ADR-0017).",
    offline=True, id=ID, action=Param(str, required=False, help="show this one action with every argument"),
)  # fmt: skip
def _module_actions(core: Core, p: dict[str, Any], actor: str) -> Any:
    module_id = p["id"]
    manifest = core.manager.manifest(module_id)
    names = list(manifest.contributes["commands"])
    wanted = p.get("action")
    if wanted:
        if wanted not in names:
            raise UsageError(
                f"{wanted!r} is not an action of {module_id!r}; it has: {', '.join(names) or 'none'}"
            )
        names = [wanted]
    rows = []
    for name in names:
        spec = manifest.actions.get(name)
        args = list(spec.args.values()) if spec else []
        required = "".join(f" --arg {a.name}={_placeholder(a.name)}" for a in args if a.required)
        rows.append({
            "name": name,
            "meaning": spec.meaning if spec else None,
            "changes_state": spec.changes_state if spec else None,
            "model": spec.model if spec else None,
            "args": [
                {"name": a.name, "type": a.type, "meaning": a.meaning, "required": a.required} for a in args
            ],
            "command": f"module action {module_id} --action {name}{required}",
        })  # fmt: skip
    return {"module": module_id, "declared": bool(manifest.actions), "actions": rows}


def _check_arguments(action: Any, args: Mapping[str, Any]) -> None:
    """A missing argument is found by binding to the handler's signature, not by reading a ``TypeError``
    message: a ``TypeError`` raised inside the handler is the handler failing (H1 B-25)."""
    try:
        inspect.signature(action.handler).bind(**args)
    except TypeError:
        raise UsageError(f"missing argument for action {action.name!r}") from None
    except ValueError:  # no signature available (some builtins): let the call decide
        pass


def call_action_handler(action: Any, args: Mapping[str, Any]) -> Any:
    """Run ``action.handler(**args)``; failures keep only the exception class (messages may carry data)."""
    _check_arguments(action, args)
    try:
        return action.handler(**args)
    except SignalboxError:
        raise
    except Exception as exc:
        raise SignalboxError(f"action {action.name!r} failed: {type(exc).__name__}") from None


def _audited_args(core: Core, module_id: str, name: str, args: Mapping[str, Any]) -> dict[str, str]:
    """The values of the arguments the module declares ``audit = true`` (H6 WP4, #242 A-4), redacted and cut
    to 200 characters. ``action`` is never overwritten."""
    try:
        spec = core.manager.manifest(module_id).actions.get(name)
    except (SignalboxError, AttributeError):  # no manager (a stand-in core) or no such module: name nothing
        return {}
    out: dict[str, str] = {}
    for arg in spec.args.values() if spec else ():
        if arg.audit and arg.name in args and arg.name != "action":
            out[arg.name] = core.redactor.redact(str(args[arg.name]))[:200]
    return out


def run_action(
    core: Core,
    module_id: str,
    name: str,
    raw: Mapping[str, Any],
    *,
    actor: str,
    read_only_only: bool,
    audit_detail: Mapping[str, str] | None = None,
    audit: bool = True,
) -> Any:
    """Validate and run one module action; shared by ``module action`` and ``ctx.call`` (ADR-0004).
    ``audit=False`` only for cross-module read-only calls the core records in aggregate (1.1 #124)."""
    action = core.actions.get(module_id, name)
    if read_only_only and not action.read_only:
        raise SignalboxError(f"action {action.name!r} is not read-only; run it from /signalbox or the CLI")
    if not isinstance(raw, Mapping):
        raise UsageError("action arguments must be an object")
    p = {"id": module_id}
    unknown = sorted(set(raw) - set(action.params))
    if unknown:
        raise UsageError(f"unknown argument(s) {unknown} for action {action.name!r}")
    args: dict[str, Any] = {}
    for name, kind in action.params.items():
        if name not in raw:
            continue
        value = raw[name]
        if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
            raise UsageError(f"argument {name!r} must be {kind.__name__}")
        args[name] = value
    if audit and not (actor == DASHBOARD_ACTOR and action.read_only):
        # Before argument binding, so a refused call is recorded too (as in 1.0; 1.1 acceptance S3-5). H6 WP4
        # (#242 A-4): a read-only action the dashboard runs to fill a page (the Inbox list on every load) is
        # a read, not a change, and is not recorded; a command an operator types and every call by the
        # model still are (1.1 #124). Declared ``audit = true`` arguments are named, so an acknowledgement
        # says which notice.
        detail = {"action": action.name, **_audited_args(core, module_id, action.name, args)}
        detail.update(audit_detail or {})
        core.audit.append(actor=actor, action="module.action", module=p["id"], detail=detail)
    result = call_action_handler(action, args)  # binds the arguments first (H1 B-25)
    try:
        json.dumps(result)
    except (TypeError, ValueError):
        raise SignalboxError(f"action {action.name!r} returned data that is not JSON") from None
    # Redact the values, not the JSON text: escaping (quotes, backslashes, non-ASCII) would hide a match.
    return core.redactor.redact_obj(result)


@op("module", "update", "Update a git-installed module to a pinned commit; rolls back if it fails.",
    locked=False, id=ID, ref=Param(str, help="full 40-character commit SHA"),
    digest=Param(str, required=False, help="tree digest from module preview; refuses different files"),
    accept_wider=Param(bool, required=False, default=False,
                       help="accept new capabilities, hosts, secrets or weaker isolation"),
    allow_downgrade=Param(bool, required=False, default=False,
                          help="install a version older than the installed one"))  # fmt: skip
def _module_update(core: Core, p: dict[str, Any], actor: str) -> Any:
    _require_host(core)
    return core.updates.update(
        p["id"], p["ref"], actor=actor, digest=p.get("digest"), accept_wider=bool(p.get("accept_wider")),
        allow_downgrade=bool(p.get("allow_downgrade")),
    ).to_dict()  # fmt: skip


@op("module", "preview", "Stage a commit without applying it: SBOM delta, patch notes and tree digest.",
    locked=False, id=ID, ref=Param(str, help="full 40-character commit SHA"))  # fmt: skip
def _module_preview(core: Core, p: dict[str, Any], actor: str) -> Any:
    _require_host(core)
    return core.updates.preview(p["id"], p["ref"], actor=actor)


@op("module", "check_updates", "Compare git-installed modules with the head of their update channel.",
    locked=False)  # fmt: skip
def _module_check_updates(core: Core, p: dict[str, Any], actor: str) -> Any:
    _require_host(core)
    return {"modules": core.updates.check_all()}


@op("module", "rollback", "Restore the previous version of a git-installed module.", id=ID,
    accept_wider=Param(bool, required=False, default=False,
                       help="accept a previous version that may do more than the current one"))  # fmt: skip
def _module_rollback(core: Core, p: dict[str, Any], actor: str) -> Any:
    _require_host(core)
    return core.updates.rollback(p["id"], actor=actor, accept_wider=bool(p.get("accept_wider")))


@op("audit", "verify", "Verify the audit hash chain against the stored head anchor.", offline=True)
def _audit_verify(core: Core, p: dict[str, Any], actor: str) -> Any:
    result = core.verify_audit()
    return {
        "ok": result.ok,
        "records": result.records,
        "first_bad_seq": result.first_bad_seq,
        "reason": result.reason,
    }


@op("audit", "ack", "Acknowledge a recorded audit-chain failure after investigating it (operator only).",
    offline=True)  # fmt: skip
def _audit_ack(core: Core, p: dict[str, Any], actor: str) -> Any:
    return core.ack_audit(actor=actor)


_SINCE = re.compile(r"(\d{1,5})([mhd])\Z")
_SINCE_UNITS = {"m": "minutes", "h": "hours", "d": "days"}
_FILTER_MODULE = re.compile(r"[a-z][a-z0-9_]{1,31}\Z")
_FILTER_ACTION = re.compile(r"[a-z][a-z0-9_.-]{0,63}\Z")


def parse_since(text: str, *, now: datetime | None = None) -> datetime:
    """``--since``: a duration back from now (``30m``, ``6h``, ``2d``) or a date or time
    (``2026-11-29``, ``2026-11-29T08:30``); without an offset it is this computer's local time (H6 WP4)."""
    raw = str(text).strip()
    now = now or datetime.now(UTC)
    m = _SINCE.match(raw)
    if m:
        count = int(m.group(1))
        if count < 1:
            raise UsageError(f"since must be a positive duration such as 30m, 6h or 2d; got {raw[:40]!r}")
        return now - timedelta(**{_SINCE_UNITS[m.group(2)]: count})
    try:
        when = datetime.fromisoformat(raw) if any(c in raw for c in "-:") else None
    except ValueError:
        when = None
    if when is None:
        raise UsageError(
            f"since must be a duration such as 30m, 6h or 2d, or a date such as 2026-11-29; got {raw[:40]!r}"
        )
    return when if when.tzinfo else when.astimezone()


def _since(p: Mapping[str, Any]) -> datetime | None:
    return parse_since(p["since"]) if p.get("since") else None


@op("audit", "tail", "Show the most recent audit records, optionally for one module, action or period.",
    offline=True, n=Param(int, required=False, default=20, minimum=1, maximum=1000),
    module=Param(str, required=False, help="only records about this module"),
    action=Param(str, required=False, help="only this action, or every action under a prefix ending in '.'"),
    since=Param(str, required=False, help="only records since then: 30m, 6h, 2d or a date"))  # fmt: skip
def _audit_tail(core: Core, p: dict[str, Any], actor: str) -> Any:
    module, action = p.get("module"), p.get("action")
    if module is not None and not _FILTER_MODULE.match(module):
        raise UsageError(f"module must be a module id such as router; got {str(module)[:40]!r}")
    if action is not None and not _FILTER_ACTION.match(action):
        raise UsageError(f"action must be an audit action such as module.activated; got {str(action)[:40]!r}")
    return core.audit_log.tail(p["n"], module=module, action=action, since=_since(p))


@op("module", "log", "Show a module's own log records, oldest first (its declared log streams only).",
    offline=True, id=ID, stream=Param(str, required=False, help="only this one of the module's log streams"),
    n=Param(int, required=False, default=50, minimum=1, maximum=1000),
    since=Param(str, required=False, help="only records since then: 30m, 6h, 2d or a date"))  # fmt: skip
def _module_log(core: Core, p: dict[str, Any], actor: str) -> Any:
    from hermes_signalbox.logs import read_module_log

    module_id = p["id"]
    streams = list(core.manager.manifest(module_id).contributes["log_streams"])
    wanted = p.get("stream")
    if wanted is not None:
        if wanted not in streams:
            raise UsageError(
                f"{wanted!r} is not a log stream of {module_id!r}; it has: {', '.join(streams) or 'none'}"
            )
        streams = [wanted]
    records, skipped = read_module_log(core.data_dir / "logs", module_id, streams, p["n"], _since(p))
    return {"module": module_id, "streams": streams, "records": records, "skipped": skipped}


# H6 WP5 (ADR-0018): what a module did over a period, against the standard it states in its manifest.
_PERIOD = re.compile(r"(\d{1,4})([hd])\Z")
MAX_PERIOD_DAYS = 90
_RESULT_LIMITS = {
    "measures": 30,
    "tables": 5,
    "rows": 200,
    "columns": 12,
    "text": 400,
    "label": 80,
    "value": 200,
}
_NOT_RESULTS = "The module answered, but not in the results form."


def parse_period(text: str) -> tuple[int, str]:
    """``--period``: a length back from now, ``1h`` to ``90d``; returns seconds and a label such as
    "last 7 days"."""
    raw = str(text).strip()
    m = _PERIOD.match(raw)
    count = int(m.group(1)) if m else 0
    seconds = count * (3600 if m and m.group(2) == "h" else 86400)
    if not m or not 3600 <= seconds <= MAX_PERIOD_DAYS * 86400:
        raise UsageError(
            f"period must be a length from 1h to {MAX_PERIOD_DAYS}d, such as 24h, 7d or 30d; got {raw[:40]!r}"
        )
    word = "hour" if m.group(2) == "h" else "day"
    return seconds, f"last {count} {word}{'' if count == 1 else 's'}"


def _cell(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | float):
        return value
    return " ".join(str(value).split())[: _RESULT_LIMITS["value"]]


def _results_form(raw: Any) -> dict[str, Any]:
    """A module's ``results`` answer in the one shape every surface shows; anything else is said plainly.
    Module text is third-party text: lengths and counts are capped here, and the views render it as text."""
    if not isinstance(raw, Mapping) or not isinstance(raw.get("summary"), str):
        return {"summary": _NOT_RESULTS, "met": None, "measures": [], "tables": []}
    lim = _RESULT_LIMITS
    met = raw.get("met")
    measures = []
    for m in list(raw.get("measures") or [])[: lim["measures"]]:
        if isinstance(m, Mapping) and isinstance(m.get("label"), str):
            row = {"label": " ".join(m["label"].split())[: lim["label"]], "value": _cell(m.get("value"))}
            if isinstance(m.get("unit"), str) and m["unit"]:
                row["unit"] = m["unit"][:20]
            measures.append(row)
    tables = []
    for t in list(raw.get("tables") or [])[: lim["tables"]]:
        if isinstance(t, Mapping) and isinstance(t.get("title"), str) and isinstance(t.get("columns"), list):
            columns = [_cell(c) for c in t["columns"][: lim["columns"]]]
            rows = [[_cell(c) for c in r[: len(columns)]] for r in list(t.get("rows") or [])[: lim["rows"]]
                    if isinstance(r, list)]  # fmt: skip
            tables.append({"title": t["title"][: lim["label"]], "columns": columns, "rows": rows})
    out: dict[str, Any] = {
        "summary": " ".join(raw["summary"].split())[: lim["text"]],
        "met": met if isinstance(met, bool) else None,
        "measures": measures,
        "tables": tables,
    }
    if isinstance(raw.get("note"), str) and raw["note"].strip():
        out["note"] = " ".join(raw["note"].split())[: lim["text"]]
    return out


@op("module", "results", "What a module did over a period, measured against the standard it states.",
    id=ID, period=Param(str, required=False, default="7d",
                        help="how far back: 24h, 7d, 30d (up to 90d)"))  # fmt: skip
def _module_results(core: Core, p: dict[str, Any], actor: str) -> Any:
    module_id = p["id"]
    manifest = core.manager.manifest(module_id)  # an unknown module is refused here
    seconds, label = parse_period(p["period"])
    until = int(datetime.now(UTC).timestamp())
    out: dict[str, Any] = {
        "module": module_id,
        "standard": manifest.results_standard,
        "period": {"since": until - seconds, "until": until, "label": label},
    }
    if "results" not in manifest.actions:
        return {**out, "available": False, "reason": f"{module_id} does not report results yet."}
    if core.manager.info(module_id).status.value != "active":
        return {
            **out,
            "available": False,
            "reason": f"{module_id} is not running; its results are read while it runs.",
        }
    _require_host(core)
    raw = run_action(core, module_id, "results", {"since": until - seconds, "until": until}, actor=actor,
                     read_only_only=True)  # fmt: skip
    return {**out, "available": True, **_results_form(raw)}


@op("report", "show", "Operator report: health, usage, security or changes (redacted; M9).",
    kind=Param(str, required=True))  # fmt: skip
def _report_show(core: Core, p: dict[str, Any], actor: str) -> Any:
    from hermes_signalbox import reports

    if p["kind"] not in reports.KINDS:
        raise UsageError(f"kind must be one of {list(reports.KINDS)}")
    return core.redactor.redact_obj(reports.build(lambda n, v, q: core.run(n, v, q, actor=actor), p["kind"]))


@op("host", "profile", "Show the host profile used to pick capacity defaults.", offline=True)
def _host_profile(core: Core, p: dict[str, Any], actor: str) -> Any:
    return profile(data_dir=core.data_dir, override=core.config.host_profile).to_dict()


@op(
    "config",
    "show",
    "Show the effective core configuration (no secret values exist in it); with --module, that module's "
    "declared settings: value in effect, default, source and meaning.",
    offline=True,
    module=Param(str, required=False, help="module id: show its declared settings instead (ADR-0017)"),
)
def _config_show(core: Core, p: dict[str, Any], actor: str) -> Any:
    if p.get("module"):
        return _module_settings(core, str(p["module"]))
    c = core.config
    return {
        "data_dir": str(core.data_dir),
        "data_dir_source": core.data_dir_source,
        "config_file": str(core.config_file),  # H6 WP3: the core screen names the file to edit
        "api": {"enabled": c.api.enabled, "port": c.api.port},
        "log": {"level": c.log_level},
        "host": {"profile": c.host_profile},
        # H4 R1-F8: whether this process hosts the modules, and the pid of the one that does
        "hosting": {"here": core.hosting, "pid": core.host_pid()},
        # H1 D-2: which git the update operations run, and whether it was configured
        "tools": {"git_configured": c.git, "git": _git_in_use(core)},
    }


def _module_settings(core: Core, module_id: str) -> dict[str, Any]:
    """H6 WP1 (ADR-0017): a module's declared settings as they are in effect now. Values come from
    ``[modules.<id>]`` in config.toml; a setting marked sensitive shows only whether it is set."""
    manifest = core.manager.manifest(module_id)
    rows, undeclared = settings_in_effect(manifest.settings, core.config.modules.get(module_id, {}))
    return {
        "module": module_id,
        "config_file": str(core.config_file),
        "settings": rows,
        "undeclared": undeclared,
    }


def _git_in_use(core: Core) -> str | None:
    executable = getattr(core.updates.fetcher, "executable", None)  # GitFetcher; test fetchers have none
    return executable() if callable(executable) else None


# H6 WP9b-3 (ADR-0019, Q-SY-H6-WP9b3-1 1a 2a): one declared setting, on the change path. Only that key's line
# in config.toml changes (configwrite); a running module restarts to use it, and a value the module refuses
# puts the old file back. The change desk checks it first: the declared type, range and choices, and a
# sensitive setting is refused (its value would be kept in the change record and the undo).
@op(
    "config", "set", "Change one declared module setting in config.toml; a running module restarts to use "
    "it.",
    offline=True,
    module=Param(str, help="module id"),
    key=Param(str, help="the setting, as 'config show --module <id>' lists it"),
    value=Param(str, required=False, default="", help="the new value; a list is a JSON array or a,b,c"),
    reset=Param(bool, required=False, default=False, help="remove the key, so the default applies"),
)  # fmt: skip
def _config_set(core: Core, p: dict[str, Any], actor: str) -> Any:
    import dataclasses
    import tomllib

    from hermes_signalbox import configwrite
    from hermes_signalbox.changes import read_config_text
    from hermes_signalbox.config import parse_config

    module_id, key = str(p["module"]), str(p["key"])
    manifest = core.manager.manifest(module_id)
    spec = manifest.settings.get(key)
    if spec is None or spec.sensitive:  # the change desk refuses both before this runs
        raise UsageError(f"{module_id}'s {key[:64]!r} cannot be set here")
    host = None if core.hosting else core.host_pid()
    if host is not None:
        # like module remove (H4 R1-F9): the hosting process runs the module with the settings it read, and
        # only it can restart the module to use the new value
        raise SignalboxError(
            f"process {host} hosts this data directory and runs its modules; change the setting there "
            f"('/signalbox config set --module {module_id} --key {key}' in a Hermes chat), or stop that "
            "process"
        )
    new = None if p["reset"] else configwrite.parse_setting(spec, str(p["value"]))
    path = Path(core.config_file)
    old_text = read_config_text(core)
    new_text = configwrite.set_key(old_text, module_id, key, new)
    parsed = parse_config(tomllib.loads(new_text))  # the whole file must still be a valid configuration
    backups = core.data_dir / "config-backups"

    def use(text: str, modules: Mapping[str, Mapping[str, Any]]) -> None:
        configwrite.write_atomically(path, text, backups)
        core.config = dataclasses.replace(core.config, modules=modules)

    old_modules = core.config.modules
    existed = path.exists()
    running = core.manager.info(module_id).status.value == "active"
    use(new_text, parsed.modules)
    if running:
        core.manager.deactivate(module_id, actor=actor, reason="setting changed")
        core.manager.activate(module_id, actor=actor)
        info = core.manager.info(module_id)
        if info.status.value != "active":
            error = info.error or "it did not start"
            if existed:
                use(old_text, old_modules)
            else:
                path.unlink(missing_ok=True)
                core.config = dataclasses.replace(core.config, modules=old_modules)
            core.manager.activate(module_id, actor=actor)
            back = core.manager.info(module_id).status.value == "active"
            raise SignalboxError(
                f"{module_id} did not accept the new value ({error}); config.toml is as it was"
                + (
                    f" and {module_id} runs with the old value."
                    if back
                    else f", but {module_id} did not start again."
                )
            )
    return {
        "module": module_id, "key": key, "value": new, "source": "default" if new is None else "config.toml",
        "restarted": running, "config_file": str(path),
    }  # fmt: skip


def lookup(noun: str, verb: str) -> Operation:
    operation = OPERATIONS.get((noun, verb))
    if operation is None:
        raise UsageError(f"unknown operation '{noun} {verb}'")
    return operation
