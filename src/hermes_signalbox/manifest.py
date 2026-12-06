"""Load and validate ``module.toml`` against the packaged schema (spec section 3, Manifest).

Standard library only. ``check`` supports exactly the JSON Schema keywords the schema uses and raises on any
other keyword, so the schema cannot quietly rely on something this validator ignores. ``pattern`` follows
JSON Schema (ECMA-262) semantics for a trailing ``$``: it does not match before a final newline.

Cross-field rules enforced in addition to the schema:

* ``net.outbound`` is requested if and only if ``capabilities.net_hosts`` is non-empty.
* ``secrets.read`` is requested if and only if ``capabilities.secrets`` is non-empty.
* ``license_class = "proprietary-connector"`` requires ``isolation = "subprocess"``.
* ``update.source = "git"`` requires ``update.url`` and a full commit SHA in ``update.ref``.
* ``lifecycle.idle_stop_seconds`` above zero requires ``activation = "auto"``.
* ``module.id`` may not contain ``__`` (it would collide with state-store table prefixes ``m_<id>__``).
* ``[settings.<key>]`` declarations follow ``check_settings`` (ADR-0017): a type, a meaning, and a default
  that fits the type, range and choices, or a ``default_text`` when the default is computed.

Core checks in ``load_manifest``: file size limit, no empty dotted parts in ``entry``, and the entry module
file must exist inside the module directory after resolving symlinks.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from functools import cache
from importlib import resources
from pathlib import Path
from types import MappingProxyType
from typing import Any

from hermes_signalbox.errors import ManifestError

# Programs a manifest may not list in capabilities.programs (1.1 acceptance S1-7), compared by program_key.
SHELLS_AND_INTERPRETERS = frozenset(
    {
        "cmd",
        "command",
        "powershell",
        "powershell_ise",
        "pwsh",
        "sh",
        "bash",
        "zsh",
        "dash",
        "ksh",
        "fish",
        "csh",
        "tcsh",
        "busybox",
        "wsl",
        "python",
        "python3",
        "pythonw",
        "py",
        "pyw",
        "node",
        "nodejs",
        "deno",
        "bun",
        "perl",
        "ruby",
        "php",
        "lua",
        "tclsh",
        "java",
        "javaw",
        "osascript",
        "env",
        "xargs",
        "sudo",
        "doas",
        "runas",
        "su",
        "cscript",
        "wscript",
        "mshta",
        "rundll32",
        "regsvr32",
        "msiexec",
        "wmic",
        "conhost",
        "start",
        "forfiles",
    }
)

MANIFEST_NAME = "module.toml"
MAX_MANIFEST_BYTES = 64 * 1024
MAX_REQUIRES_CORE_CHARS = 128  # a requires_core spec is short; longer ones are refused (1.1 acceptance S1-3)
CONTRIBUTION_KINDS: tuple[str, ...] = (
    "hooks", "tools", "commands", "panels", "policies", "triggers", "log_streams", "secret_backends",
)  # fmt: skip

_TYPES: dict[str, type] = {"string": str, "integer": int, "boolean": bool, "array": list, "object": dict}
_ANNOTATIONS = {"$schema", "$id", "title", "description"}
_SUPPORTED = _ANNOTATIONS | {
    "type", "const", "enum", "pattern", "minimum", "items", "uniqueItems",
    "properties", "required", "additionalProperties",
}  # fmt: skip

RESERVED_IDS = frozenset({"core", "hermes", "api", "cli", "signalbox", "dashboard"})


@cache
def load_schema() -> dict[str, Any]:
    """The normative schema shipped inside the package."""
    text = (
        resources.files("hermes_signalbox")
        .joinpath("schemas", "module.schema.json")
        .read_text(encoding="utf-8")
    )
    schema: dict[str, Any] = json.loads(text)
    return schema


@cache
def _compile(pattern: str) -> re.Pattern[str]:
    # ECMA-262 `$` (without the m flag) matches only at the very end; Python's also matches before "\n".
    if pattern.endswith("$") and not pattern.endswith("\\$"):
        pattern = pattern[:-1] + r"\Z"
    return re.compile(pattern)


def check(value: Any, schema: Mapping[str, Any], path: str = "$") -> list[str]:
    """Return a list of human-readable errors for ``value`` against ``schema`` (empty when valid)."""
    unknown = set(schema) - _SUPPORTED
    if unknown:
        raise ValueError(f"{path}: unsupported schema keyword(s): {sorted(unknown)}")

    kind = schema.get("type")
    if kind is not None and (
        not isinstance(value, _TYPES[kind]) or (kind == "integer" and isinstance(value, bool))
    ):
        return [f"{path}: expected {kind}, got {type(value).__name__}"]

    errors: list[str] = []
    if "const" in schema and (value != schema["const"] or isinstance(value, bool)):
        errors.append(f"{path}: must be {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} is not one of {schema['enum']}")
    if "pattern" in schema and isinstance(value, str) and not _compile(schema["pattern"]).search(value):
        errors.append(f"{path}: {value!r} does not match {schema['pattern']}")
    if "minimum" in schema and isinstance(value, int) and value < schema["minimum"]:
        errors.append(f"{path}: must be >= {schema['minimum']}")

    if isinstance(value, list):
        if schema.get("uniqueItems") and len({json.dumps(v, sort_keys=True) for v in value}) != len(value):
            errors.append(f"{path}: items must be unique")
        if "items" in schema:
            for i, item in enumerate(value):
                errors.extend(check(item, schema["items"], f"{path}[{i}]"))

    if isinstance(value, dict):
        props: Mapping[str, Any] = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing required key {key!r}")
        for key, item in value.items():
            if key in props:
                errors.extend(check(item, props[key], f"{path}.{key}"))
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}: unknown key {key!r}")
    return errors


def _section(doc: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = doc.get(key)
    return value if isinstance(value, Mapping) else {}


MAX_DEPENDS_ON = 16


def cross_field(doc: Mapping[str, Any]) -> list[str]:
    """Rules that span fields. Tolerates missing sections; the schema reports those."""
    errors: list[str] = []
    module, caps, life, update = (_section(doc, k) for k in ("module", "capabilities", "lifecycle", "update"))
    raw = caps.get("request")
    requested: list[Any] = raw if isinstance(raw, list) else []

    optional = caps.get("optional")
    if isinstance(optional, list) and not set(optional) <= set(requested):
        errors.append("$.capabilities: every 'optional' capability must also be in 'request'")
    provides_backends = bool(_section(doc, "contributes").get("secret_backends"))
    if provides_backends and "secrets.read" not in requested:
        errors.append("$.contributes: a module with 'secret_backends' must request 'secrets.read'")
    for cap, field in (("net.outbound", "net_hosts"), ("secrets.read", "secrets")):
        listed = bool(caps.get(field))
        if field == "secrets" and provides_backends and not listed:
            listed = (
                "secrets.read" in requested
            )  # a backend provider needs the grant, not a name list (ADR-0002)
        if (cap in requested) != listed:
            errors.append(f"$.capabilities: {cap!r} must be requested exactly when {field!r} is non-empty")
    programs = caps.get("programs")
    if programs and "process.spawn" not in requested:  # H1 B-10
        errors.append("$.capabilities: 'programs' needs 'process.spawn' in 'request'")
    if isinstance(programs, list):  # 1.1 acceptance S1-7: listing one of these lets the module run any code
        from hermes_signalbox.capabilities import program_key

        voiding = sorted(
            {p for p in programs if isinstance(p, str) and program_key(p) in SHELLS_AND_INTERPRETERS}
        )
        if voiding:
            errors.append(
                f"$.capabilities.programs: {', '.join(map(repr, voiding))} is a shell or interpreter; "
                "listing it would let the module run any code"
            )
    spec = module.get("requires_core")
    if isinstance(spec, str) and len(spec) > MAX_REQUIRES_CORE_CHARS:  # 1.1 acceptance S1-3
        errors.append(f"$.module.requires_core: longer than {MAX_REQUIRES_CORE_CHARS} characters")
    elif isinstance(spec, str):  # H1 A-20: enforced at discovery, so it must be readable
        try:
            parse_requires_core(spec)
        except ValueError as exc:
            errors.append(f"$.module.requires_core: {exc}")
    if module.get("license_class") == "proprietary-connector" and module.get("isolation") != "subprocess":
        errors.append("$.module: a proprietary-connector must use isolation = 'subprocess'")
    if update.get("source") == "git" and not (update.get("url") and update.get("ref")):
        errors.append("$.update: source = 'git' requires 'url' and a full commit SHA in 'ref'")
    if life.get("idle_stop_seconds", 0) and life.get("activation") != "auto":
        errors.append("$.lifecycle: idle_stop_seconds > 0 requires activation = 'auto'")
    needs = life.get("depends_on")
    if isinstance(needs, list):  # H6 WP9b-3: the modules this one needs running (ADR-0019)
        if module.get("id") in needs:
            errors.append("$.lifecycle.depends_on: a module cannot depend on itself")
        if len(needs) > MAX_DEPENDS_ON:
            errors.append(f"$.lifecycle.depends_on: at most {MAX_DEPENDS_ON} modules")
    if "__" in str(module.get("id", "")):
        errors.append("$.module.id: must not contain '__'")
    if module.get("id") in RESERVED_IDS:  # event sources and actors the core uses (M9 review)
        errors.append(f"$.module.id: {module.get('id')!r} is reserved")
    from hermes_signalbox.capabilities import CAPABILITIES  # local: capabilities imports this module

    policies = _section(doc, "contributes").get("policies")
    for rule in policies if isinstance(policies, list) else []:  # H1 A-19: same grammar as parse_policies
        verb, _, cap = str(rule).partition(":")
        if verb != "deny" or cap not in CAPABILITIES:
            errors.append(
                f"$.contributes.policies: unsupported policy {rule!r} (M0 accepts 'deny:<capability>')"
            )
    return errors


def validate_document(doc: Mapping[str, Any]) -> list[str]:
    """Validate a parsed manifest. Returns all errors."""
    return check(doc, load_schema()) + cross_field(doc) + check_settings(doc) + check_actions(doc)


# ADR-0017: settings a module declares, so the operator can see each one in effect without reading code.
SETTING_TYPES = ("integer", "boolean", "string", "list")
_SETTING_KEY = re.compile(r"^[a-z][a-z0-9_]{0,40}\Z")
_SETTING_FIELDS = frozenset(
    {"type", "meaning", "default", "default_text", "minimum", "maximum", "choices", "sensitive"}
)
MAX_MEANING = 300


@dataclass(frozen=True)
class Setting:
    """One declared setting of a module (ADR-0017). ``has_default`` tells an absent default from ``None``."""

    key: str
    type: str
    meaning: str
    default: Any = None
    has_default: bool = False
    default_text: str = ""
    minimum: int | None = None
    maximum: int | None = None
    choices: tuple[str, ...] = ()
    sensitive: bool = False


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _fits(kind: str, value: Any) -> bool:
    if kind == "integer":
        return _is_int(value)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "string":
        return isinstance(value, str)
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _check_bounds(where: str, kind: str, spec: Mapping[str, Any]) -> list[str]:
    low, high = spec.get("minimum"), spec.get("maximum")
    if low is None and high is None:
        return []
    if kind != "integer":
        return [f"{where}: minimum and maximum apply to integers only"]
    if any(b is not None and not _is_int(b) for b in (low, high)):
        return [f"{where}: minimum and maximum must be integers"]
    if low is not None and high is not None and low > high:
        return [f"{where}: minimum is above maximum"]
    return []


def _check_choices(where: str, kind: str, choices: Any) -> tuple[list[str], list[str] | None]:
    if choices is None:
        return [], None
    if kind not in ("string", "list"):
        return [f"{where}: choices apply to strings and lists only"], None
    if (
        not isinstance(choices, list)
        or not choices
        or not all(isinstance(c, str) for c in choices)
        or len(set(choices)) != len(choices)
    ):
        return [f"{where}.choices: must be a non-empty list of distinct strings"], None
    return [], choices


def _check_default(where: str, kind: str, spec: Mapping[str, Any], choices: list[str] | None) -> list[str]:
    errors: list[str] = []
    if "default" in spec and "default_text" in spec:
        errors.append(f"{where}: give default or default_text, not both")
    text = spec.get("default_text")
    if "default_text" in spec and (not isinstance(text, str) or not text.strip()):
        errors.append(f"{where}.default_text: must be a non-empty string")
    if "default" not in spec:
        return errors
    default = spec["default"]
    low, high = spec.get("minimum"), spec.get("maximum")
    if not _fits(kind, default):
        errors.append(f"{where}.default: must be {kind}" + (" of strings" if kind == "list" else ""))
    elif kind == "integer" and ((_is_int(low) and default < low) or (_is_int(high) and default > high)):
        errors.append(f"{where}: default is outside minimum and maximum")
    elif choices is not None and not set([default] if kind == "string" else default) <= set(choices):
        errors.append(f"{where}: default is not one of the choices")
    return errors


def _check_setting(key: str, spec: Mapping[str, Any]) -> list[str]:
    where = f"settings.{key}"
    unknown = sorted(set(spec) - _SETTING_FIELDS)
    errors = [f"{where}: unknown field(s) {unknown}"] if unknown else []
    kind = spec.get("type")
    if kind not in SETTING_TYPES:
        return [*errors, f"{where}.type: must be one of {list(SETTING_TYPES)}"]
    meaning = spec.get("meaning")
    if not isinstance(meaning, str) or not meaning.strip() or len(meaning) > MAX_MEANING:
        errors.append(f"{where}.meaning: required, one plain sentence of at most {MAX_MEANING} characters")
    errors += _check_bounds(where, kind, spec)
    choice_errors, choices = _check_choices(where, kind, spec.get("choices"))
    errors += choice_errors
    if "sensitive" in spec and not isinstance(spec["sensitive"], bool):
        errors.append(f"{where}.sensitive: must be true or false")
    return errors + _check_default(where, kind, spec, choices)


def check_settings(doc: Mapping[str, Any]) -> list[str]:
    """Errors in a manifest's ``[settings]`` declarations (ADR-0017). A manifest without them is valid."""
    if "settings" not in doc:
        return []
    table = doc["settings"]
    if not isinstance(table, Mapping):
        return ["settings: expected a table of [settings.<name>] tables"]
    errors: list[str] = []
    for key, spec in table.items():
        if not isinstance(key, str) or not _SETTING_KEY.match(key):
            errors.append(f"settings.{key}: not a valid setting name (lower case, digits and _)")
        elif not isinstance(spec, Mapping):
            errors.append(f"settings.{key}: expected a table")
        else:
            errors.extend(_check_setting(key, spec))
    return errors


def _settings(doc: Mapping[str, Any]) -> Mapping[str, Setting]:
    out: dict[str, Setting] = {}
    for key, spec in _section(doc, "settings").items():
        out[key] = Setting(
            key=key,
            type=spec["type"],
            meaning=spec["meaning"],
            default=spec.get("default"),
            has_default="default" in spec,
            default_text=spec.get("default_text", ""),
            minimum=spec.get("minimum"),
            maximum=spec.get("maximum"),
            choices=tuple(spec.get("choices", ())),
            sensitive=bool(spec.get("sensitive", False)),
        )
    return MappingProxyType(out)


def settings_in_effect(
    declared: Mapping[str, Setting], configured: Mapping[str, Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Rows for ``config show --module``: each declared setting with the value in effect, its default, where
    the value came from and what it means; plus configured keys the module does not declare (it refuses to
    start with them). A ``sensitive`` setting shows only whether it is set, never its value."""
    rows: list[dict[str, Any]] = []
    for key, spec in declared.items():
        is_set = key in configured
        default: Any = spec.default if spec.has_default else (spec.default_text or None)
        value: Any = configured[key] if is_set else default
        if spec.sensitive:
            default = "set by default" if spec.has_default and spec.default not in ("", []) else "not set"
            value = "set" if is_set and configured[key] not in ("", []) else default
        row: dict[str, Any] = {
            "key": key,
            "type": spec.type,
            "value": value,
            "default": default,
            "source": "config.toml" if is_set else "default",
            "meaning": spec.meaning,
            "sensitive": spec.sensitive,  # H6 WP10a: a surface offers no field for it
        }
        if spec.minimum is not None or spec.maximum is not None:
            low = "any" if spec.minimum is None else str(spec.minimum)
            high = "any" if spec.maximum is None else str(spec.maximum)
            row["range"] = f"{low} to {high}"
            row["minimum"], row["maximum"] = spec.minimum, spec.maximum
        if spec.choices:
            row["choices"] = list(spec.choices)
        rows.append(row)
    return rows, sorted(k for k in configured if k not in declared)


# ADR-0017, second part: each action a module registers is declared with what it does, its arguments, whether
# it changes state and whether the Hermes model (and other modules) may run it. ``context.register_action``
# refuses a registration that differs from its declaration.
ARG_TYPES = ("integer", "boolean", "string")
_ACTION_KEY = re.compile(r"^[a-z][a-z0-9_-]{0,63}\Z")
_ARG_KEY = re.compile(r"^[a-z][a-z0-9_]{0,63}\Z")
_ACTION_FIELDS = frozenset({"meaning", "changes_state", "model", "args"})
_ARG_FIELDS = frozenset({"type", "meaning", "required", "audit"})


@dataclass(frozen=True)
class ActionArg:
    """One declared argument of an action (ADR-0017). ``audit``: its value is named in the audit record of
    each run (H6 WP4, #242 A-4), for an identifier such as a notice id; never for free text or a secret."""

    name: str
    type: str
    meaning: str
    required: bool = False
    audit: bool = False


@dataclass(frozen=True)
class ActionSpec:
    """One declared action (ADR-0017). ``model``: the Hermes model and other modules may run it; it never
    changes state."""

    name: str
    meaning: str
    changes_state: bool
    model: bool
    args: Mapping[str, ActionArg]


def _check_meaning(where: str, value: Any) -> list[str]:
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_MEANING:
        return [f"{where}.meaning: required, one plain sentence of at most {MAX_MEANING} characters"]
    return []


def _check_arg(where: str, spec: Any) -> list[str]:
    if not isinstance(spec, Mapping):
        return [f"{where}: expected a table"]
    unknown = sorted(set(spec) - _ARG_FIELDS)
    errors = [f"{where}: unknown field(s) {unknown}"] if unknown else []
    if spec.get("type") not in ARG_TYPES:
        errors.append(f"{where}.type: must be one of {list(ARG_TYPES)}")
    errors += _check_meaning(where, spec.get("meaning"))
    if "required" in spec and not isinstance(spec["required"], bool):
        errors.append(f"{where}.required: must be true or false")
    if "audit" in spec and not isinstance(spec["audit"], bool):
        errors.append(f"{where}.audit: must be true or false")
    return errors


def _check_action(where: str, spec: Mapping[str, Any]) -> list[str]:
    unknown = sorted(set(spec) - _ACTION_FIELDS)
    errors = [f"{where}: unknown field(s) {unknown}"] if unknown else []
    errors += _check_meaning(where, spec.get("meaning"))
    changes = spec.get("changes_state")
    if not isinstance(changes, bool):
        errors.append(f"{where}.changes_state: required, true or false")
    model = spec.get("model", False)
    if not isinstance(model, bool):
        errors.append(f"{where}.model: must be true or false")
    elif model and changes is True:
        errors.append(f"{where}: the model may not run an action that changes state (ADR-0002)")
    args = spec.get("args", {})
    if not isinstance(args, Mapping):
        return [*errors, f"{where}.args: expected a table"]
    for name, arg in args.items():
        if not isinstance(name, str) or not _ARG_KEY.match(name):
            errors.append(f"{where}.args.{name}: not a valid argument name (lower case, digits and _)")
        else:
            errors.extend(_check_arg(f"{where}.args.{name}", arg))
    return errors


def check_actions(doc: Mapping[str, Any]) -> list[str]:
    """Errors in a manifest's ``[actions]`` declarations (ADR-0017). A manifest without them is valid."""
    if "actions" not in doc:
        return []
    table = doc["actions"]
    if not isinstance(table, Mapping):
        return ["actions: expected a table of [actions.<name>] tables"]
    commands = set(_section(doc, "contributes").get("commands", ()))
    errors: list[str] = []
    for name, spec in table.items():
        where = f"actions.{name}"
        if not isinstance(name, str) or not _ACTION_KEY.match(name) or name not in commands:
            errors.append(f"{where}: not in contributes.commands")
        elif not isinstance(spec, Mapping):
            errors.append(f"{where}: expected a table")
        else:
            errors.extend(_check_action(where, spec))
    return errors


def _actions(doc: Mapping[str, Any]) -> Mapping[str, ActionSpec]:
    out: dict[str, ActionSpec] = {}
    for name, spec in _section(doc, "actions").items():
        args = {
            arg: ActionArg(
                arg, a["type"], a["meaning"], bool(a.get("required", False)), bool(a.get("audit", False))
            )
            for arg, a in spec.get("args", {}).items()
        }
        out[name] = ActionSpec(
            name, spec["meaning"], spec["changes_state"], spec.get("model", False), MappingProxyType(args)
        )
    return MappingProxyType(out)


def _read(path: Path) -> dict[str, Any]:
    return _read_raw(path)[0]


def _read_raw(path: Path) -> tuple[dict[str, Any], bytes]:
    """The parsed manifest and the exact bytes it was parsed from (one bounded read; 1.1 acceptance S1-6)."""
    from hermes_signalbox.paths import read_limited

    try:
        raw = read_limited(path, MAX_MANIFEST_BYTES)
    except OSError as exc:
        raise ManifestError(path, [f"cannot read manifest: {exc}"]) from exc
    if raw is None:
        raise ManifestError(path, [f"manifest too large (limit {MAX_MANIFEST_BYTES} bytes)"])
    try:
        return tomllib.loads(raw.decode("utf-8")), raw
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ManifestError(path, [f"cannot read manifest: {exc}"]) from exc


def validate_file(path: Path) -> list[str]:
    """Validate a manifest file; read failures are reported as a single error."""
    try:
        doc = _read(path)
    except ManifestError as exc:
        return [f"{path}: {e}" for e in exc.errors]
    return validate_document(doc)


# requires_core (H1 A-20, Q-SY-1.1-3 (a)) ----------------------------------------------------------------
# A comma-separated list of comparisons with the core version: ``>=1.0,<2``. Versions are 1 to 3 numbers;
# missing parts count as 0. A pre-release core (``1.1.0-rc.1``) compares as its release.
_REQ_CLAUSE = re.compile(r"\s*(>=|<=|==|!=|>|<)\s*(\d+(?:\.\d+){0,2})\s*\Z")
_TRANSITION_UNTIL = (2, 0, 0)  # the 1.0 transition for the old template's "<1" ends at core 2.0


def _version_tuple(text: str) -> tuple[int, int, int]:
    parts = [int(p) for p in text.split(".")] + [0, 0]
    return (parts[0], parts[1], parts[2])


def parse_requires_core(spec: str) -> list[tuple[str, tuple[int, int, int]]]:
    """``[(operator, (major, minor, patch)), ...]``; ``ValueError`` when ``spec`` is not of that form."""
    clauses = []
    for part in spec.split(","):
        m = _REQ_CLAUSE.match(part)
        if m is None:
            raise ValueError(f"cannot read {part.strip()!r}: use comparisons like '>=1.0,<2'")
        clauses.append((m.group(1), _version_tuple(m.group(2))))
    return clauses


def _holds(op: str, have: tuple[int, int, int], bound: tuple[int, int, int]) -> bool:
    return {
        ">=": have >= bound, "<=": have <= bound, "==": have == bound,
        "!=": have != bound, ">": have > bound, "<": have < bound,
    }[op]  # fmt: skip


def core_compatibility(spec: str, core_version: str) -> tuple[str, str]:
    """``("ok", "")``, ``("outdated", note)`` or ``("incompatible", reason)`` for this core.

    ``outdated`` is the 1.0 transition: the only failing clause is the old module template's ``<1`` upper
    bound and the core is older than 2.0. Such a module still loads, with a warning. Anything else that
    fails is ``incompatible`` and the module is refused.
    """
    have = _version_tuple(core_version.split("-", 1)[0].split("+", 1)[0])
    try:
        clauses = parse_requires_core(spec)
    except ValueError as exc:
        return "incompatible", f"requires_core {spec!r}: {exc}"
    failing = [(op, bound) for op, bound in clauses if not _holds(op, have, bound)]
    if not failing:
        return "ok", ""
    if have < _TRANSITION_UNTIL and all(op == "<" and bound == (1, 0, 0) for op, bound in failing):
        return "outdated", (
            f"requires_core {spec!r} is outdated (the pre-1.0 module template); it loads until core 2.0. "
            "Change it to '>=1.0,<2'."
        )
    return "incompatible", f"module requires core {spec}; this core is {core_version}"


@dataclass(frozen=True)
class Manifest:
    """A validated module manifest. Built only by ``load_manifest``."""

    path: Path
    directory: Path
    id: str
    name: str
    version: str
    license: str
    license_class: str
    summary: str
    requires_core: str
    isolation: str
    entry_module: str
    entry_class: str
    entry_file: Path
    requested: frozenset[str]
    net_hosts: tuple[str, ...]
    secrets: tuple[str, ...]
    contributes: Mapping[str, tuple[str, ...]]
    activation: str
    idle_stop_seconds: int
    update_source: str
    update_url: str | None
    update_ref: str | None
    optional: frozenset[str] = frozenset()  # requested, but not needed to start (auto activation)
    update_channel: str = "main"  # branch whose head scheduled checks compare with (ADR-0011)
    # Programs process.spawn may run (bare names). None: no list, any program (H1 B-10); empty: none (S1-4).
    programs: tuple[str, ...] | None = None
    # SHA-256 of the manifest bytes this object was loaded from (1.1 acceptance S1-6).
    digest: str = ""
    # H5 WP3 (#210): optional links shown to the operator. The schema accepts plain https URLs only (no
    # credentials, spaces, quotes or angle brackets), because a manifest is third-party text.
    homepage: str | None = None
    docs: str | None = None
    based_on: tuple[Mapping[str, str], ...] = ()
    # H6 WP1 (ADR-0017): declared settings; empty for a manifest that declares none
    settings: Mapping[str, Setting] = dataclass_field(default_factory=lambda: MappingProxyType({}))
    # H6 WP1 (ADR-0017): declared actions; empty for a manifest that declares none (no registration check)
    actions: Mapping[str, ActionSpec] = dataclass_field(default_factory=lambda: MappingProxyType({}))
    # H6 WP3 (ADR-0017): what starting and stopping the module does, shown before the operator confirms;
    # one plain line each, empty when not declared (the dashboard then says it in general terms)
    start_effect: str = ""
    stop_effect: str = ""
    # H6 WP5 (ADR-0018): the standard the module's results are measured against; empty when not declared
    results_standard: str = ""
    # H6 WP9b-3 (ADR-0019): the modules this one needs running to do its work; empty when not declared
    depends_on: tuple[str, ...] = ()


def _entry_file(directory: Path, entry_module: str) -> Path:
    parts = entry_module.split(".")
    if any(not p for p in parts):
        raise ValueError(f"entry {entry_module!r} has an empty dotted part")
    base = directory.joinpath(*parts)
    # H1 A-3: Python imports a package directory before a same-named .py file, so with both present the
    # file that runs would not be the file checked here (a junction or symlink could point it anywhere).
    if base.with_suffix(".py").exists() and (base.is_dir() or base.is_symlink() or _is_junction(base)):
        raise ValueError(f"entry module {entry_module!r}: both {base.name}.py and {base.name}/ exist")
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if candidate.is_file():
            if not candidate.resolve().is_relative_to(directory.resolve()):
                raise ValueError(f"entry module {entry_module!r} resolves outside the module directory")
            return candidate
    raise ValueError(f"entry module {entry_module!r} not found in the module directory")


def _is_junction(path: Path) -> bool:
    is_junction = getattr(os.path, "isjunction", None)  # Python 3.12+
    if is_junction is not None:
        return bool(is_junction(path))
    try:
        return bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400)  # reparse point (Windows)
    except OSError:
        return False


def loaded_inside(module: Any, directory: Path) -> bool:
    """True when an imported module's file resolves inside ``directory`` (H1 A-3, checked after import)."""
    file = getattr(module, "__file__", None)
    if not file:
        return False
    try:
        return Path(file).resolve().is_relative_to(Path(directory).resolve())
    except OSError:
        return False


def load_manifest(path: Path) -> Manifest:
    """Load ``path`` (a ``module.toml`` or its directory). ``ManifestError`` lists every problem."""
    path = path / MANIFEST_NAME if path.is_dir() else path
    doc, raw = _read_raw(path)
    errors = validate_document(doc)
    if errors:
        raise ManifestError(path, errors)

    module, caps, life = doc["module"], doc["capabilities"], doc["lifecycle"]
    update = _section(doc, "update")
    directory = path.parent
    entry_module, entry_class = module["entry"].split(":", 1)
    try:
        entry_file = _entry_file(directory, entry_module)
    except ValueError as exc:
        raise ManifestError(path, [str(exc)]) from None

    contributes = _section(doc, "contributes")
    return Manifest(
        path=path,
        directory=directory,
        id=module["id"],
        name=module["name"],
        version=module["version"],
        license=module["license"],
        license_class=module["license_class"],
        summary=module["summary"],
        requires_core=module["requires_core"],
        isolation=module["isolation"],
        entry_module=entry_module,
        entry_class=entry_class,
        entry_file=entry_file,
        requested=frozenset(caps["request"]),
        optional=frozenset(caps.get("optional", ())),
        net_hosts=tuple(caps.get("net_hosts", ())),
        secrets=tuple(caps.get("secrets", ())),
        programs=tuple(caps["programs"]) if "programs" in caps else None,
        digest=hashlib.sha256(raw).hexdigest(),
        contributes=MappingProxyType({k: tuple(contributes.get(k, ())) for k in CONTRIBUTION_KINDS}),
        activation=life["activation"],
        idle_stop_seconds=life.get("idle_stop_seconds", 0),
        update_source=update.get("source", "bundled"),
        update_url=update.get("url"),
        update_ref=update.get("ref"),
        update_channel=update.get("channel", "main"),
        homepage=module.get("homepage"),
        docs=module.get("docs"),
        based_on=tuple(MappingProxyType(dict(entry)) for entry in module.get("based_on", ())),
        settings=_settings(doc),
        actions=_actions(doc),
        start_effect=life.get("start_effect", ""),
        stop_effect=life.get("stop_effect", ""),
        results_standard=dict(doc.get("results") or {}).get("standard", ""),
        depends_on=tuple(life.get("depends_on", ())),
    )
