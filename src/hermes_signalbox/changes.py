"""H6 WP9a (ADR-0019): one change path for every surface.

Every change, whichever surface starts it (the dashboard, a typed command, a chat command), runs the same
steps here: check the change, apply it only with the person's consent to what the check found, verify the
result, audit it and keep the undo. The surface decides only how the person says "apply".

Severities act the same everywhere: ``info`` and ``warning`` apply (a warning also raises an Inbox notice);
``high`` needs "apply anyway" with a reason, which is audited and raises a notice; ``critical`` is refused. A
check that cannot be run counts as ``high``, never as passed.

A module reviews changes to its own state through a declared read-only ``check {action, args}`` action that
answers ``{summary, findings, undo}``; ``undo`` is a list of the module's own actions that put the state back,
``[]`` when nothing needs undoing, or ``null`` when it cannot be undone. A module without the action is
applied as asked and the answer says it cannot be undone from Signalbox.

What this does not do: it cannot tell who clicked or typed. Anything that can reach a surface can start a
change; the checks, the audit record and the undo limit the damage (ADR-0019, Consequences).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import secrets as _random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hermes_signalbox.capabilities import CORE_ACTOR
from hermes_signalbox.errors import CapabilityDenied, SignalboxError, UsageError
from hermes_signalbox.labels import CAPABILITIES
from hermes_signalbox.sessions import SESSION_IDLE_S, Sessions

if TYPE_CHECKING:
    from hermes_signalbox.core import Core
    from hermes_signalbox.ops import Operation

SEVERITIES = ("info", "warning", "high", "critical")
_RANK = {name: rank for rank, name in enumerate(SEVERITIES)}
# The operations that change state. ``module action`` only for actions that are not read-only.
CHANGE_OPS = frozenset({
    ("module", "grant"), ("module", "revoke"), ("module", "mode"), ("module", "activate"),
    ("module", "deactivate"), ("module", "remove"), ("module", "action"), ("config", "set"),
})  # fmt: skip
# How a person consents to a change on a typed command or an API call; never part of the change itself.
CONSENT_KEYS = ("apply_anyway", "reason", "check_id")
CHECK_TTL_S = 900.0
MAX_CHECKS = 200
KEEP_CHANGES = 500
MAX_REASON = 300
_STORE = "#changes"  # kv owner for change records; '#' cannot start a module id
_TEXT = {"summary": 300, "message": 400, "fix": 300, "code": 40}
MODEL_ACTOR = "hermes"
# H6 WP8: a module change action the model asked for and the user approved in Hermes's approval prompt
APPROVED_ACTOR = "hermes-approved"
APPROVED_BY = "the user, in Hermes's approval prompt"
__all__ = ["APPROVED_ACTOR", "SESSION_IDLE_S", "ChangeDesk"]

_clock: Callable[[], float] = time.time


class ChangeRefused(CapabilityDenied):
    """A critical finding: refused on every surface, whatever consent is given (exit 3, API 403). ``check`` is
    the public check, for a surface to show."""

    def __init__(self, message: str, check: Mapping[str, Any]) -> None:
        super().__init__(message)
        self.check = dict(check)


class ChangeNotApplied(SignalboxError):
    """The check found something the person has not consented to: a high finding without "apply anyway".
    ``check`` is the public check, for a surface to show."""

    def __init__(self, message: str, check: Mapping[str, Any]) -> None:
        super().__init__(message)
        self.check = dict(check)


@dataclass
class Plan:
    noun: str
    verb: str
    params: dict[str, Any]
    module: str
    summary: str
    findings: list[dict[str, str]]
    undo: list[dict[str, Any]] | None  # steps: {"op": "module grant", "params": {...}}
    state: str = ""  # what the check saw, for the consent binding
    before: dict[str, tuple[bool, str]] = field(default_factory=dict)  # readiness before the change

    @property
    def op(self) -> str:
        return f"{self.noun} {self.verb}"

    @property
    def highest(self) -> str:
        if not self.findings:
            return "none"
        return max((f["severity"] for f in self.findings), key=lambda s: _RANK[s])

    def fingerprint(self) -> str:
        body = [self.op, self.params, self.summary, self.findings, self.undo, self.state]
        return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def next_step(highest: str) -> str:
    """What the dashboard's Check button becomes: Apply, Apply anyway (with a reason), or nothing."""
    return {"critical": "none", "high": "apply anyway"}.get(highest, "apply")


def _finding(severity: str, code: str, message: str, fix: str = "") -> dict[str, str]:
    return {"severity": severity, "code": code, "message": message, "fix": fix}


def _line(value: Any, limit: int) -> str:
    return " ".join(str(value).split())[:limit]


def read_config_text(core: Core) -> str:
    """``config.toml`` as it is on disk now (empty when there is none): a hand edit counts at once."""
    path = Path(core.config_file)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return ""
    except OSError as exc:
        raise SignalboxError(f"{path}: cannot read config: {exc}") from exc
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise SignalboxError(f"{path}: not UTF-8 text") from None


class ChangeDesk:
    """Holds the open checks and runs every change. Called by ``Core.run`` under the core lock."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self._checks: dict[str, tuple[Plan, str, float]] = {}
        self.sessions = Sessions(self)  # H6 WP9b-2: a run of changes is one configuration session

    # --- which operations are changes ---------------------------------------------------------------------

    def is_change(self, noun: str, verb: str, clean: Mapping[str, Any]) -> bool:
        if (noun, verb) not in CHANGE_OPS:
            return False
        if (noun, verb) == ("module", "action"):
            try:
                action = self.core.actions.get(str(clean["id"]), str(clean["action"]))
            except SignalboxError:
                return False  # unknown action: the operation itself says so
            # H6 WP9b-2: the declared ``changes_state`` decides (ADR-0017). ``read_only`` says whether the
            # model may call an action, so an operator-only read (the Inbox's ``list``) was recorded as a
            # change and opened a configuration session. Without a declaration the registration decides, as
            # before. A module that declares a change as a read gains nothing it could not with ``read_only``.
            with contextlib.suppress(SignalboxError):
                declared = self.core.manager.manifest(str(clean["id"])).actions.get(str(clean["action"]))
                if declared is not None:
                    return bool(declared.changes_state)
            return not action.read_only
        return True

    # --- planning (no side effects) -----------------------------------------------------------------------

    def plan(self, noun: str, verb: str, clean: dict[str, Any]) -> Plan:
        module_id = str(clean.get("module", "") if noun == "config" else clean.get("id", ""))
        if module_id not in self.core.manager.ids():
            # an unknown module is left to the operation itself, which says so (and audits a refused grant)
            plan = Plan(noun, verb, clean, module_id, f"{noun} {verb} {module_id}.", [], [])
            plan.state = "unknown"
            return plan
        if (noun, verb) == ("module", "action"):
            from hermes_signalbox.ops import _typed_args

            args = _typed_args(self.core, module_id, str(clean["action"]), dict(clean.get("args") or {}))
            plan = self._plan_action(module_id, str(clean["action"]), dict(args))
        elif noun == "config":
            plan = self._plan_setting(module_id, clean)
        else:
            plan = self._plan_core(verb, module_id, clean)
        plan.noun, plan.verb, plan.params = noun, verb, clean
        plan.before = self._readiness()
        return plan

    def _module_state(self, module_id: str) -> dict[str, Any]:
        info = self.core.manager.info(module_id)
        return {
            "status": info.status.value,
            "mode": info.mode,
            "granted": sorted(self.core.policy.granted(module_id)),
        }

    def _plan_core(self, verb: str, module_id: str, clean: Mapping[str, Any]) -> Plan:
        state = self._module_state(module_id)
        manifest = self.core.manager.manifest(module_id)
        findings: list[dict[str, str]] = []
        undo: list[dict[str, Any]] | None = []
        summary = ""
        if verb in ("grant", "revoke"):
            from hermes_signalbox.ops import _known_capability

            cap = _known_capability(str(clean["capability"]))  # an unknown name is a usage error (H1 D-26)
            label = CAPABILITIES.get(cap)
            had = cap in state["granted"]
            if verb == "grant":
                summary = f"Grant {module_id} {label.label.lower() if label else cap} ({cap})."
                refusal = self.core.policy.grant_refusal(module_id, cap)
                if refusal == "not requested in the manifest":
                    findings.append(_finding(
                        "critical", "not_requested",
                        f"{cap} is not requested in the manifest of {module_id}; a module gets only what its "
                        "manifest asks for.",
                        "Nothing to do here: if the module needs it, its manifest must request it.",
                    ))  # fmt: skip
                elif refusal is not None:
                    findings.append(_finding(
                        "critical", "policy_denied", f"{cap} cannot be granted to {module_id}: {refusal}.",
                    ))  # fmt: skip
                else:
                    if label is not None:
                        findings.append(_finding(
                            "info", "allows",
                            f"{module_id} will be able to {label.label.lower()}: {label.meaning}",
                        ))  # fmt: skip
                    if cap == "process.spawn" and manifest.programs is None:
                        findings.append(_finding(
                            "warning", "any_program",
                            f"{module_id}'s manifest lists no programs, so it may run any program "
                            "as your user.",
                            "Grant it only if you trust the module, or ask its author to list its programs.",
                        ))  # fmt: skip
                    if cap == "llm.paid":
                        findings.append(_finding(
                            "warning", "paid",
                            "Paid models cost money. The router uses them within its daily limit, or, when "
                            "no limit is set, as the paid rules and the daily paid request budget allow.",
                            "Set a daily limit on the router before relying on it.",
                        ))  # fmt: skip
                undo = (
                    [] if had else [{"op": "module revoke", "params": {"id": module_id, "capability": cap}}]
                )
            else:
                summary = f"Revoke {cap} from {module_id}."
                needed = cap in manifest.requested and cap not in manifest.optional
                if needed and state["status"] == "active":
                    findings.append(_finding(
                        "info", "stops",
                        f"{module_id} stops now: it cannot run without {cap}, so its hooks and jobs "
                        "are removed.",
                    ))  # fmt: skip
                undo = []
                if had:
                    undo.append({"op": "module grant", "params": {"id": module_id, "capability": cap}})
                    if needed and state["status"] == "active":
                        undo.append({"op": "module activate", "params": {"id": module_id}})
        elif verb == "mode":
            summary = f"Set {module_id}'s start mode from {state['mode']} to {clean['mode']}."
            undo = [{"op": "module mode", "params": {"id": module_id, "mode": state["mode"]}}]
        elif verb == "activate":
            summary = f"Start {module_id}."
            if manifest.start_effect:
                findings.append(_finding("info", "start_effect", manifest.start_effect))
            findings += self._needs(module_id)
            undo = (
                []
                if state["status"] == "active"
                else [{"op": "module deactivate", "params": {"id": module_id}}]
            )
        elif verb == "deactivate":
            summary = f"Stop {module_id}."
            if manifest.stop_effect:
                findings.append(_finding("info", "stop_effect", manifest.stop_effect))
            undo = (
                [{"op": "module activate", "params": {"id": module_id}}]
                if state["status"] == "active"
                else []
            )
        elif verb == "remove":
            summary = f"Remove {module_id}."
            undo = None
            if clean.get("keep_data"):
                findings.append(_finding(
                    "info", "removed_kept",
                    f"{module_id} is removed and its grants are dropped; its data is kept. "
                    "Signalbox cannot undo a removal.",
                ))  # fmt: skip
            else:
                findings.append(_finding(
                    "warning", "removed",
                    f"Removing {module_id} deletes its data and drops its grants; this cannot be undone.",
                    "Keep its data (keep_data) if you may want it back.",
                ))  # fmt: skip
        revoked = str(clean.get("capability", ""))
        stops = state["status"] == "active" and (
            verb in ("deactivate", "remove")
            or (verb == "revoke" and revoked in manifest.requested and revoked not in manifest.optional
                and revoked in state["granted"])
        )  # fmt: skip
        if stops:
            findings += self._needed_by(module_id)
        return Plan("", "", {}, module_id, summary, findings, undo, json.dumps(state, sort_keys=True))

    # --- declared dependencies (H6 WP9b-3) -----------------------------------------------------------------

    def _needed_by(self, module_id: str) -> list[dict[str, str]]:
        """A high finding when running modules declare that they need ``module_id`` (ADR-0019's example:
        stopping a module another running module depends on)."""
        users = sorted(
            info.id for info in self.core.manager.modules()
            if info.id != module_id and info.status.value == "active"
            and module_id in self.core.manager.manifest(info.id).depends_on
        )  # fmt: skip
        if not users:
            return []
        names = ", ".join(users)
        return [_finding(
            "high", "needed_by",
            f"{names} need{'s' if len(users) == 1 else ''} {module_id} running and cannot do "
            f"{'its' if len(users) == 1 else 'their'} work without it.",
            f"Stop {names} first, or apply anyway with a reason.",
        )]  # fmt: skip

    def _needs(self, module_id: str) -> list[dict[str, str]]:
        """A warning for each module ``module_id`` declares it needs that is not running."""
        found = []
        installed = set(self.core.manager.ids())
        for dep in self.core.manager.manifest(module_id).depends_on:
            if dep not in installed:
                found.append(_finding(
                    "warning", "needs", f"{module_id} needs {dep}, which is not installed.",
                    f"Install {dep}, or {module_id} cannot do its work.",
                ))  # fmt: skip
            elif self.core.manager.info(dep).status.value != "active":
                found.append(_finding(
                    "warning", "needs", f"{module_id} needs {dep}, which is not running.",
                    f"Start {dep} too.",
                ))  # fmt: skip
        return found

    # --- settings (H6 WP9b-3, Q-SY-H6-WP9b3-1) -------------------------------------------------------------

    def _plan_setting(self, module_id: str, clean: Mapping[str, Any]) -> Plan:
        from hermes_signalbox import configwrite

        manifest = self.core.manager.manifest(module_id)
        key = str(clean["key"])
        spec = manifest.settings.get(key)
        if spec is None:
            raise UsageError(
                f"{module_id} declares no setting {key[:64]!r}; see 'config show --module {module_id}'"
            )
        text = read_config_text(self.core)
        status = self.core.manager.info(module_id).status.value
        state = hashlib.sha256(f"{status}\n{text}".encode()).hexdigest()  # a hand edit since moves it
        if spec.sensitive:
            refused = _finding(
                "critical", "sensitive",
                f"{module_id}'s {key} is sensitive, so Signalbox does not set it: its value would be kept in "
                "the change records and the undo.",
                f"Set it in config.toml by hand ({self.core.config_file}).",
            )  # fmt: skip
            return Plan("", "", {}, module_id, f"Set {module_id}'s {key}.", [refused], None, state)
        reset = bool(clean.get("reset"))
        if reset and clean.get("value"):
            raise UsageError("give a value or reset, not both")
        new = None if reset else configwrite.parse_setting(spec, str(clean.get("value", "")))
        current = configwrite.current_value(text, module_id, key)
        configwrite.set_key(text, module_id, key, new)  # a layout it cannot change is refused before apply
        default = configwrite.toml_value(spec.default) if spec.has_default else (spec.default_text or "none")
        was = "its default" if current is None else configwrite.toml_value(current)
        if reset:
            summary = f"Reset {module_id}'s {key} from {was} to its default ({default})."
        else:
            summary = f"Set {module_id}'s {key} from {was} to {configwrite.toml_value(new)}."
        if status == "active":
            findings = [_finding("info", "restarts", f"{module_id} restarts to use the new value.")]
        else:
            findings = [_finding(
                "info", "next_start", f"{module_id} is not running; the new value applies when it starts.",
            )]  # fmt: skip
        back: dict[str, Any] = {"module": module_id, "key": key}
        back.update({"reset": True} if current is None else {"value": configwrite.as_text(current)})
        undo = [{"op": "config set", "params": back}]
        return Plan("", "", {}, module_id, _line(summary, _TEXT["summary"]), findings, undo, state)

    def _plan_action(self, module_id: str, name: str, args: dict[str, Any]) -> Plan:
        from hermes_signalbox.ops import run_action

        try:
            self.core.actions.get(module_id, "check")
        except SignalboxError:
            message = (f"{module_id} does not check its changes, so Signalbox applies this as asked "
                       "and it cannot be undone from Signalbox.")  # fmt: skip
            return Plan(
                "", "", {}, module_id, f"{module_id}: {name}.", [_finding("info", "unchecked", message)], None
            )
        try:
            raw = run_action(self.core, module_id, "check", {"action": name, "args": json.dumps(args)},
                             actor=CORE_ACTOR, read_only_only=True, audit=False)  # fmt: skip
            return self._module_answer(module_id, name, raw)
        except Exception as exc:  # a check that cannot run never counts as passed
            reason = exc.args[0] if isinstance(exc, SignalboxError) and exc.args else type(exc).__name__
            failed = _finding(
                "high", "check_failed",
                f"Signalbox could not check this change: {module_id}'s check failed ({_line(reason, 200)}).",
                "Apply it anyway only if you know what it changes.",
            )  # fmt: skip
            return Plan("", "", {}, module_id, f"{module_id}: {name}.", [failed], None)

    def _module_answer(self, module_id: str, name: str, raw: Any) -> Plan:
        if not isinstance(raw, Mapping) or not isinstance(raw.get("findings", []), list):
            raise SignalboxError("the check answered in another form")
        findings = []
        for f in raw.get("findings", [])[:20]:
            if not isinstance(f, Mapping) or f.get("severity") not in SEVERITIES:
                raise SignalboxError("the check answered in another form")
            findings.append(_finding(
                str(f["severity"]), _line(f.get("code", ""), _TEXT["code"]),
                _line(f.get("message", ""), _TEXT["message"]), _line(f.get("fix", ""), _TEXT["fix"]),
            ))  # fmt: skip
        undo_raw = raw.get("undo")
        undo: list[dict[str, Any]] | None = None
        if isinstance(undo_raw, list):
            undo = []
            for step in undo_raw[:20]:
                if not isinstance(step, Mapping) or not isinstance(step.get("action"), str):
                    raise SignalboxError("the check answered in another form")
                params = {"id": module_id, "action": step["action"], "args": dict(step.get("args") or {})}
                undo.append({"op": "module action", "params": params})
        summary = _line(raw.get("summary") or f"{module_id}: {name}.", _TEXT["summary"])
        return Plan("", "", {}, module_id, summary, findings, undo)

    def _readiness(self) -> dict[str, tuple[bool, str]]:
        """Can each running module that declares ``readiness`` do its work? (ADR-0018). Asking changes
        nothing; used to say, after a change, which module it left unable to work."""
        from hermes_signalbox.ops import run_action

        out: dict[str, tuple[bool, str]] = {}
        for info in self.core.manager.modules():
            if (
                info.status.value != "active"
                or "readiness" not in self.core.manager.manifest(info.id).actions
            ):
                continue
            try:
                answer = run_action(self.core, info.id, "readiness", {}, actor=CORE_ACTOR,
                                    read_only_only=True, audit=False)  # fmt: skip
                if isinstance(answer, Mapping) and isinstance(answer.get("ok"), bool):
                    out[info.id] = (answer["ok"], _line(answer.get("reason", ""), 300))
            except Exception:  # noqa: S112 # nosec B112 - one module's broken answer must not stop the change
                continue
        return out

    # --- the public check ---------------------------------------------------------------------------------

    def _public_check(self, check_id: str, plan: Plan) -> dict[str, Any]:
        highest = plan.highest
        return {
            "check_id": check_id, "op": plan.op, "module": plan.module, "summary": plan.summary,
            "findings": plan.findings, "highest": highest, "next": next_step(highest),
            "can_undo": plan.undo is not None, "expires_in_s": int(CHECK_TTL_S),
        }  # fmt: skip

    def check(self, noun: str, verb: str, clean: dict[str, Any], actor: str) -> dict[str, Any]:
        if not self.is_change(noun, verb, clean):
            raise UsageError(f"'{noun} {verb}' with these arguments is not a change; run it directly")
        plan = self.plan(noun, verb, clean)
        if plan.state == "unknown":
            raise UsageError(f"unknown module {plan.module[:100]!r}")
        now = _clock()
        self._checks = {k: v for k, v in self._checks.items() if now - v[2] < CHECK_TTL_S}
        while len(self._checks) >= MAX_CHECKS:
            self._checks.pop(next(iter(self._checks)))
        check_id = _random.token_hex(8)
        self._checks[check_id] = (plan, actor, now)
        return self._public_check(check_id, plan)

    # --- consent and apply ----------------------------------------------------------------------------------

    def _consent(
        self, plan: Plan, consent: Mapping[str, Any], public: Mapping[str, Any], actor: str
    ) -> tuple[str, str]:
        highest = plan.highest
        reason = _line(consent.get("reason") or "", MAX_REASON)
        if highest == "critical":
            critical = [f for f in plan.findings if f["severity"] == "critical"]
            message = (f"Not applied: {plan.summary} The check found a critical problem: "
                       f"{' '.join(f['message'] for f in critical)} A critical finding is refused on every "
                       "surface.")  # fmt: skip
            if plan.op == "module grant":  # the same refusal record the policy writes (policy.grant_refused)
                refusal = self.core.policy.grant_refusal(plan.module, str(plan.params["capability"]))
                self.core.policy.refuse_grant(
                    plan.module, str(plan.params["capability"]), actor, refusal or "refused by the check"
                )
            else:
                self.core.audit.append(actor=actor, action="change.refused", module=plan.module, detail={
                    "op": plan.op, "findings": ",".join(f["code"] for f in critical)[:200],
                })  # fmt: skip
            raise ChangeRefused(message, public)
        if highest == "high":
            if not consent.get("apply_anyway"):
                lines = " ".join(
                    f"{f['message']} {f['fix']}".strip() for f in plan.findings if f["severity"] == "high"
                )
                raise ChangeNotApplied(
                    f"Not applied: {plan.summary} The check found: {lines} To apply it anyway, repeat it "
                    'with --apply-anyway --reason "<why>" (in the dashboard: Apply anyway).',
                    public,
                )
            if not reason:
                raise UsageError("applying anyway needs a reason (--reason); it is kept in the audit log")
            return "apply anyway", reason
        return "apply", reason

    def run(self, operation: Operation, clean: dict[str, Any], consent: Mapping[str, Any], actor: str) -> Any:
        """A typed or API change: check, then apply with the consent given in the same request (or the
        consent bound to an earlier check, ``check_id``)."""
        check_id = consent.get("check_id")
        if check_id:
            plan, _, _ = self._take(str(check_id))
            if (plan.noun, plan.verb, plan.params) != (operation.noun, operation.verb, clean):
                raise SignalboxError("not the change that was checked; check this change first")
            return self._apply_checked(str(check_id), plan, consent, actor)
        plan = self.plan(operation.noun, operation.verb, clean)
        public = self._public_check("", plan)
        return self._apply(plan, consent, actor, public)

    def apply(self, check_id: str, consent: Mapping[str, Any], actor: str) -> Any:
        plan, _, _ = self._take(check_id)
        return self._apply_checked(check_id, plan, consent, actor)

    def _take(self, check_id: str) -> tuple[Plan, str, float]:
        entry = self._checks.pop(check_id, None)
        if entry is None or _clock() - entry[2] >= CHECK_TTL_S:
            raise SignalboxError(f"no check {check_id[:20]!r} is open (each check is used once, for 15 "
                                 "minutes); check the change again")  # fmt: skip
        return entry

    def _apply_checked(self, check_id: str, plan: Plan, consent: Mapping[str, Any], actor: str) -> Any:
        now = self.plan(plan.noun, plan.verb, plan.params)
        if now.fingerprint() != plan.fingerprint():
            raise SignalboxError(
                f"Not applied: {plan.summary} What it changes has changed since it was checked; "
                "check it again."
            )
        return self._apply(now, consent, actor, self._public_check(check_id, plan))

    def _apply(self, plan: Plan, consent: Mapping[str, Any], actor: str, public: Mapping[str, Any],
               undoes: str = "") -> Any:  # fmt: skip
        from hermes_signalbox.ops import lookup

        how, reason = self._consent(plan, consent, public, actor)
        operation = lookup(plan.noun, plan.verb)
        session = self.sessions.begin()  # before the change, so the session's "before" is the state it found
        result = operation.fn(self.core, dict(plan.params), actor)
        after = self._verify(plan)
        return self._record(plan, after, how, reason, actor, result, undoes, session)

    def _verify(self, plan: Plan) -> list[dict[str, str]]:
        found = []
        for module_id, (ok, reason) in self._readiness().items():
            if ok:
                continue
            was_ok = plan.before.get(module_id, (True, ""))[0]
            if was_ok:
                found.append(_finding(
                    "warning", "cannot_work", f"After this change {module_id} cannot do its work: {reason}",
                    "Undo the change, or fix what the module needs.",
                ))  # fmt: skip
        return found

    def _record(self, plan: Plan, after: list[dict[str, str]], how: str, reason: str, actor: str, result: Any,
                undoes: str, session: str) -> Any:  # fmt: skip
        change_id = _random.token_hex(8)
        findings = plan.findings + after
        highest = Plan("", "", {}, "", "", findings, None).highest
        record = {
            "id": change_id, "at": _clock(), "actor": actor, "op": plan.op, "module": plan.module,
            "summary": plan.summary, "findings": findings, "highest": highest, "consent": how,
            "reason": reason,
            "undo": plan.undo, "undone": False, "undoes": undoes, "session": session,
        }  # fmt: skip
        self._store(record)
        self.sessions.note(change_id)
        detail = {
            "change": change_id, "op": plan.op, "highest": highest, "consent": how,
            "findings": ",".join(f["code"] for f in findings)[:200],
            "undo": "yes" if plan.undo is not None else "no",
        }  # fmt: skip
        if plan.verb == "action":
            detail["action"] = str(plan.params.get("action", ""))
        if reason:
            detail["reason"] = reason
        if undoes:
            detail["undoes"] = undoes
        if actor == APPROVED_ACTOR:  # H6 WP8: the model asked, the person approved
            detail["requested_by"] = MODEL_ACTOR
            detail["approved_by"] = APPROVED_BY
        self.core.audit.append(actor=actor, action="change.applied", module=plan.module, detail=detail)
        self._notify(plan, findings, highest, how, reason)
        public = {
            "id": change_id, "applied": True, "op": plan.op, "module": plan.module, "summary": plan.summary,
            "findings": findings, "highest": highest, "consent": how, "can_undo": plan.undo is not None,
        }  # fmt: skip
        if undoes:
            public["undoes"] = undoes
        if isinstance(result, Mapping):
            return {**result, "change": public}
        return {"result": result, "change": public}

    def _notify(
        self, plan: Plan, findings: list[dict[str, str]], highest: str, how: str, reason: str
    ) -> None:
        if highest not in ("warning", "high"):
            return
        worth = [f for f in findings if f["severity"] in ("warning", "high")]
        detail = " ".join(f"{f['message']} {f['fix']}".strip() for f in worth)
        if how == "apply anyway":
            title, severity, detail = (
                "Change applied anyway",
                "high",
                f"{plan.summary} {detail} Reason: {reason}",
            )
        else:
            title, severity, detail = "Change applied with a warning", "medium", f"{plan.summary} {detail}"
        # the change is applied and audited; a notice that cannot be raised must not undo that
        with contextlib.suppress(SignalboxError):
            self.core.notify.send(plan.module or "core", severity, title, detail.strip())

    # --- the record and undo --------------------------------------------------------------------------------

    def _store(self, record: Mapping[str, Any]) -> None:
        store = self.core.store
        store.core_execute("INSERT OR REPLACE INTO kv VALUES (?, ?, ?)",
                           (_STORE, record["id"], json.dumps(record, default=str)))  # fmt: skip
        rows = store.core_query("SELECT key, value FROM kv WHERE module_id = ?", (_STORE,))
        if len(rows) > KEEP_CHANGES:
            oldest = sorted(rows, key=lambda r: json.loads(r[1]).get("at", 0))[: len(rows) - KEEP_CHANGES]
            for key, _ in oldest:
                store.core_execute("DELETE FROM kv WHERE module_id = ? AND key = ?", (_STORE, key))

    def _load(self, change_id: str) -> dict[str, Any]:
        rows = self.core.store.core_query(
            "SELECT value FROM kv WHERE module_id = ? AND key = ?", (_STORE, change_id[:40])
        )
        if not rows:
            raise SignalboxError(f"no change {change_id[:40]!r} is recorded")
        loaded: dict[str, Any] = json.loads(rows[0][0])
        return loaded

    def undo(self, change_id: str, consent: Mapping[str, Any], actor: str) -> Any:
        from hermes_signalbox.ops import lookup

        record = self._load(change_id)
        if record.get("undone"):
            raise SignalboxError(f"change {change_id} is already undone")
        steps = record.get("undo")
        if steps is None:
            raise SignalboxError(
                f"change {change_id} ({record.get('summary', '')}) cannot be undone from Signalbox"
            )
        plans = []
        for step in steps:
            noun, verb = str(step["op"]).split(" ", 1)
            plans.append(self.plan(noun, verb, lookup(noun, verb).validate(step["params"])))
        combined = Plan(
            "change", "undo", {"id": change_id}, str(record.get("module", "")),
            f"Undo: {record.get('summary', '')}", [f for p in plans for f in p.findings],
            None if any(p.undo is None for p in plans)
            else [s for p in reversed(plans) for s in (p.undo or [])],
        )  # fmt: skip
        public = self._public_check("", combined)
        how, reason = self._consent(combined, consent, public, actor)
        before = self._readiness()
        session = self.sessions.begin()
        for p in plans:
            lookup(p.noun, p.verb).fn(self.core, dict(p.params), actor)
        combined.before = before
        after = self._verify(combined)
        record["undone"] = True
        self._store(record)
        return self._record(combined, after, how, reason, actor, {"undone": change_id}, change_id, session)

    def _all(self) -> list[dict[str, Any]]:
        """Every kept change record, newest first."""
        rows = self.core.store.core_query("SELECT value FROM kv WHERE module_id = ?", (_STORE,))
        records = [json.loads(v) for (v,) in rows]
        return sorted(records, key=lambda r: float(r.get("at", 0)), reverse=True)

    def recent(self, n: int = 50) -> list[dict[str, Any]]:
        """The latest ``n`` changes, newest first, each with the configuration session it belongs to."""
        self.sessions.roll()
        return [
            {"id": r["id"], "at": r.get("at"), "actor": r.get("actor", ""), "op": r.get("op", ""),
             "module": r.get("module", ""), "summary": r.get("summary", ""),
             "highest": r.get("highest", "none"), "consent": r.get("consent", ""),
             "session": r.get("session", ""),
             "can_undo": r.get("undo") is not None and not r.get("undone"), "undone": bool(r.get("undone"))}
            for r in self._all()[:n]
        ]  # fmt: skip

    def undo_session(self, session_id: str, consent: Mapping[str, Any], actor: str) -> dict[str, Any]:
        """Undo every change of a session that is not undone yet, newest first. When one of them cannot be
        undone, nothing is: the person decides what to do with a session that is only partly reversible."""
        records = [r for r in self.sessions.changes_of(session_id) if not r.get("undone")]
        if not records:
            raise SignalboxError(f"configuration session {session_id[:40]} has nothing left to undo")
        stuck = [r for r in records if r.get("undo") is None]
        if stuck:
            names = "; ".join(str(r.get("summary", r["id"])) for r in stuck)
            raise SignalboxError(
                f"configuration session {session_id[:40]} cannot be undone as a whole, because these changes "
                f"cannot be undone: {names}. Undo the others one by one with 'change undo <id>'."
            )
        undone = []
        for r in reversed(records):  # the session keeps its changes in the order they were applied
            undone.append(self.undo(str(r["id"]), consent, actor)["change"])
        return {"session": session_id, "undone": undone}


def split_consent(params: Mapping[str, Any], actor: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Separate how the person consents from the change itself. The model never gives consent: a change it may
    start (an auto module's start) applies only as far as the plain rules allow."""
    consent = {k: params[k] for k in CONSENT_KEYS if k in params}
    if consent and actor == MODEL_ACTOR:
        raise CapabilityDenied("the model cannot give consent to a change; a person applies it")
    for key in ("apply_anyway",):
        if key in consent and not isinstance(consent[key], bool):
            raise UsageError(f"parameter {key!r} must be bool")
    for key in ("reason", "check_id"):
        if key in consent and not isinstance(consent[key], str):
            raise UsageError(f"parameter {key!r} must be str")
    return {k: v for k, v in params.items() if k not in CONSENT_KEYS}, consent
