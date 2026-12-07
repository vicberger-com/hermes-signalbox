"""H6 WP1 (ADR-0017): a module declares its settings in its manifest, and the operator can see each setting in
effect, its default, where the value came from and what it means (``config show --module``)."""

from __future__ import annotations

import ast
import json
import re
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from hermes_signalbox.core import Core
from hermes_signalbox.errors import SignalboxError
from hermes_signalbox.manifest import Setting, check_settings, settings_in_effect
from hermes_signalbox.present import TEXT, render

ROOT = Path(__file__).resolve().parents[2]
MODULES = ROOT / "src" / "hermes_signalbox" / "modules"
BUNDLED = sorted(p.name for p in MODULES.iterdir() if (p / "module.toml").is_file())


def _doc(settings: Any) -> dict[str, Any]:
    return {"settings": settings}


# --- the contract --------------------------------------------------------------------------------------


def test_h6_wp1_a_valid_declaration_is_accepted() -> None:
    settings = {
        "retention_days": {"type": "integer", "default": 90, "minimum": 7, "maximum": 3650,
                           "meaning": "Days of daily rows kept."},
        "mode": {"type": "string", "default": "low", "choices": ["low", "high"], "meaning": "Lowest level."},
        "tools": {"type": "list", "default": [], "meaning": "Tool names the module trims."},
        "hard_stop": {"type": "boolean", "default": False, "meaning": "Block the next turn."},
        "cache": {"type": "string", "default_text": "Hermes's models.dev cache", "meaning": "Price file."},
        "token_env": {"type": "string", "default": "TOKEN", "sensitive": True, "meaning": "A variable."},
    }  # fmt: skip
    assert check_settings(_doc(settings)) == []
    assert check_settings({}) == []  # a manifest without settings stays valid (third-party modules)


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ("x", "settings: expected a table"),
        ({"Bad-Key": {"type": "string", "meaning": "m"}}, "settings.Bad-Key: not a valid setting name"),
        ({"k": "x"}, "settings.k: expected a table"),
        ({"k": {"type": "string", "meaning": "m", "colour": 1}}, "settings.k: unknown field(s) ['colour']"),
        ({"k": {"type": "float", "meaning": "m"}}, "settings.k.type: must be one of"),
        ({"k": {"type": "string"}}, "settings.k.meaning: required"),
        ({"k": {"type": "string", "meaning": ""}}, "settings.k.meaning: required"),
        ({"k": {"type": "integer", "default": "5", "meaning": "m"}}, "settings.k.default: must be integer"),
        ({"k": {"type": "integer", "default": True, "meaning": "m"}}, "settings.k.default: must be integer"),
        ({"k": {"type": "list", "default": [1], "meaning": "m"}}, "settings.k.default: must be list"),
        ({"k": {"type": "integer", "minimum": 5, "maximum": 1, "meaning": "m"}}, "minimum is above maximum"),
        ({"k": {"type": "integer", "default": 0, "minimum": 1, "meaning": "m"}}, "default is outside"),
        ({"k": {"type": "string", "minimum": 1, "meaning": "m"}}, "minimum and maximum apply to integers"),
        ({"k": {"type": "integer", "choices": ["a"], "meaning": "m"}}, "choices apply to strings and lists"),
        (
            {"k": {"type": "string", "default": "c", "choices": ["a"], "meaning": "m"}},
            "default is not one of",
        ),
        ({"k": {"type": "string", "default": "a", "default_text": "t", "meaning": "m"}}, "not both"),
        ({"k": {"type": "string", "sensitive": "yes", "meaning": "m"}}, "settings.k.sensitive: must be true"),
        ({"k": {"type": "integer", "minimum": 1.5, "meaning": "m"}}, "minimum and maximum must be integers"),
        ({"k": {"type": "list", "choices": [], "meaning": "m"}}, "choices: must be a non-empty list"),
        ({"k": {"type": "list", "choices": ["a", "a"], "meaning": "m"}}, "choices: must be a non-empty list"),
        ({"k": {"type": "string", "default_text": " ", "meaning": "m"}}, "default_text: must be a non-empty"),
        (
            {"k": {"type": "list", "default": ["b"], "choices": ["a"], "meaning": "m"}},
            "default is not one of",
        ),
    ],
)
def test_h6_wp1_b_bad_declarations_are_refused_with_the_reason(settings: Any, message: str) -> None:
    errors = check_settings(_doc(settings))
    assert any(message in e for e in errors), errors


def test_h6_wp1_c_the_schema_accepts_a_settings_table() -> None:
    schema = json.loads(
        (ROOT / "src" / "hermes_signalbox" / "schemas" / "module.schema.json").read_text("utf-8")
    )
    assert schema["properties"]["settings"] == {"type": "object", "description": schema["properties"][
        "settings"]["description"]}  # fmt: skip


# --- every bundled module declares exactly what its code reads ------------------------------------------


def _declared(module: str) -> dict[str, dict[str, Any]]:
    doc = tomllib.loads((MODULES / module / "module.toml").read_text(encoding="utf-8"))
    assert check_settings(doc) == [], module
    return dict(doc.get("settings", {}))


def _code(module: str) -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted((MODULES / module).glob("*.py")))


def _accepted_keys(module: str) -> set[str]:
    """The keys the module's activate() accepts: the set literal it subtracts from ``set(cfg)``."""
    tree = ast.parse(_code(module))
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub) and isinstance(node.left, ast.Call):
            call = node.left
            if isinstance(call.func, ast.Name) and call.func.id == "set" and isinstance(node.right, ast.Set):
                return {e.value for e in node.right.elts if isinstance(e, ast.Constant)}
            if isinstance(call.func, ast.Name) and call.func.id == "set" and isinstance(node.right, ast.Name):
                for other in ast.walk(tree):  # known = {...}; set(cfg) - known
                    if (
                        isinstance(other, ast.Assign)
                        and isinstance(other.value, ast.Set)
                        and any(isinstance(t, ast.Name) and t.id == node.right.id for t in other.targets)
                    ):
                        return {e.value for e in other.value.elts if isinstance(e, ast.Constant)}
    return set()  # activation: refuses any setting


@pytest.mark.parametrize("module", BUNDLED)
def test_h6_wp1_d_every_setting_the_code_accepts_is_declared_and_nothing_else(module: str) -> None:
    assert set(_declared(module)) == _accepted_keys(module)


@pytest.mark.parametrize("module", BUNDLED)
def test_h6_wp1_e_declared_defaults_and_ranges_match_the_code(module: str) -> None:
    code, tree = _code(module), ast.parse(_code(module))
    calls: dict[str, tuple[Any, ...]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
        args = [a.value if isinstance(a, ast.Constant) else None for a in node.args]
        if name in ("_int_setting", "_int") and len(args) == 5 and isinstance(args[1], str):
            calls[args[1]] = ("range", args[2], args[3], args[4])
        elif name == "get" and len(args) == 2 and isinstance(args[0], str) and args[1] is not None:
            calls.setdefault(args[0], ("default", args[1]))
        elif (
            name == "get"
            and len(node.args) == 2
            and isinstance(node.args[1], ast.List)
            and not node.args[1].elts
            and isinstance(args[0], str)
        ):
            calls.setdefault(args[0], ("default", []))
    for key, spec in _declared(module).items():
        found = calls.get(key)
        if spec["type"] == "integer" and "minimum" in spec:
            low, high = spec["minimum"], spec["maximum"]
            message = f"{key} must be an integer from {low} to {high}"
            assert found == ("range", spec["default"], low, high) or message in code, (module, key, found)
        if "default" in spec and found is not None:
            assert spec["default"] == found[1], (module, key, spec["default"], found[1])
        if "default" not in spec:
            assert spec.get("default_text"), (module, key, "a setting without a literal default explains it")


def test_h6_wp1_f_every_bundled_module_is_checked() -> None:
    assert len(BUNDLED) == 13  # H6 WP7 adds breaker
    assert sum(len(_declared(m)) for m in BUNDLED) >= 30  # the settings counted in the H6 inventory


# --- seeing the settings in effect ----------------------------------------------------------------------


def _setting(key: str, **kw: Any) -> Setting:
    return Setting(
        key=key, type=kw.pop("type", "integer"), meaning=kw.pop("meaning", f"Meaning of {key}."), **kw
    )


def test_h6_wp1_g_settings_in_effect_name_value_default_and_source() -> None:
    declared = {
        "days": _setting("days", default=90, has_default=True, minimum=7, maximum=3650),
        "cache": _setting("cache", type="string", default_text="Hermes's models.dev cache"),
        "env": _setting("env", type="string", default="TOKEN", has_default=True, sensitive=True),
    }
    rows, undeclared = settings_in_effect(declared, {"days": 30, "env": "MY_TOKEN", "stray": 1})
    by_key = {r["key"]: r for r in rows}
    assert by_key["days"] == {
        "key": "days", "type": "integer", "value": 30, "default": 90, "source": "config.toml",
        "meaning": "Meaning of days.", "range": "7 to 3650", "minimum": 7, "maximum": 3650,
        "sensitive": False,  # H6 WP10a: a form needs the bounds and whether to offer a field
    }  # fmt: skip
    assert by_key["cache"]["value"] == "Hermes's models.dev cache"
    assert by_key["cache"]["source"] == "default"
    assert by_key["env"]["value"] == "set" and by_key["env"]["default"] == "set by default"  # never the value
    assert "MY_TOKEN" not in json.dumps(rows)
    assert undeclared == ["stray"]
    # an empty default (offload's n8n_webhook) is "not set", and so is an empty configured value
    hook = {"hook": _setting("hook", type="string", default="", has_default=True, sensitive=True)}
    assert settings_in_effect(hook, {})[0][0]["value"] == "not set"
    assert settings_in_effect(hook, {"hook": ""})[0][0]["value"] == "not set"
    shown = settings_in_effect(hook, {"hook": "http://127.0.0.1:5678/webhook/abc"})[0][0]
    assert shown["value"] == "set" and "webhook/abc" not in json.dumps(shown)
    pick = {"mode": _setting("mode", type="string", default="a", has_default=True, choices=("a", "b"))}
    assert settings_in_effect(pick, {})[0][0]["choices"] == ["a", "b"]
    floor = {"n": _setting("n", default=5, has_default=True, minimum=1)}
    assert settings_in_effect(floor, {})[0][0]["range"] == "1 to any"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.toml").write_text("[modules.meter]\nretention_days = 30\n", encoding="utf-8")
    c = Core(data_dir=data, hosting=True)
    try:
        yield c
    finally:
        c.close()


@pytest.mark.bundled_modules
def test_h6_wp1_h_config_show_module_returns_the_module_settings(core: Core) -> None:
    result = core.run("config", "show", {"module": "meter"}, actor="t")
    assert result["module"] == "meter" and result["config_file"].endswith("config.toml")
    rows = {r["key"]: r for r in result["settings"]}
    assert rows["retention_days"]["value"] == 30 and rows["retention_days"]["source"] == "config.toml"
    assert rows["models_dev_cache"]["source"] == "default"
    assert result["undeclared"] == []
    plain = core.run("config", "show", {}, actor="t")  # without --module: the core settings, unchanged
    assert "data_dir" in plain and "settings" not in plain


def test_h6_wp1_i_config_show_for_an_unknown_module_is_refused(core: Core) -> None:
    with pytest.raises(SignalboxError, match="nope"):
        core.run("config", "show", {"module": "nope"}, actor="t")


@pytest.mark.bundled_modules
def test_h6_wp1_j_the_text_output_starts_with_a_summary(core: Core) -> None:
    result = core.run("config", "show", {"module": "meter"}, actor="t")
    text = render("config", "show", result, style=TEXT, prog="hermes-signalbox")
    first = text.splitlines()[0]
    assert first == "meter has 2 settings: 1 set in config.toml, 1 at its default."
    assert "retention_days" in text and "Default" in text and "Source" in text
    assert re.search(r"edit \[modules\.meter\] in .*config\.toml", text)
    none = render("config", "show", {**result, "settings": [], "undeclared": []}, style=TEXT)
    assert none.splitlines()[0] == "meter declares no settings."
    assert "To change a setting" not in none


def test_h6_wp1_k_values_of_every_type_and_undeclared_keys_read_plainly() -> None:
    rows = [
        {"key": "flag", "value": True, "default": False, "source": "config.toml", "meaning": "A flag."},
        {"key": "names", "value": ["a", "b"], "default": [], "source": "config.toml", "meaning": "Names.",
         "choices": ["a", "b", "c"]},
        {"key": "path", "value": None, "default": None, "source": "default", "meaning": "A path."},
        {"key": "role", "value": "", "default": "", "source": "default", "meaning": "A role."},
    ]  # fmt: skip
    result = {"module": "m", "config_file": "C:/data/config.toml", "settings": rows, "undeclared": ["stray"]}
    text = render("config", "show", result, style=TEXT, width=200)
    assert text.splitlines()[0] == "m has 4 settings: 2 set in config.toml, 2 at its default."
    for shown in ("true", "false", "a, b", "(empty list)", "(none)", "(empty)", "Names. (a, b, c)"):
        assert shown in text, shown
    assert "Not declared by m, so it refuses to start: stray. Remove them from [modules.m]." in text
    markdown = render("config", "show", result)
    assert markdown.startswith("**m has 4 settings:")
