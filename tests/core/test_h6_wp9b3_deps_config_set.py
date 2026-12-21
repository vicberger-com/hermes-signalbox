"""H6 WP9b-3 (ADR-0019, Q-SY-H6-WP9b3-1 1a 2a): declared dependencies between modules, and ``config set``.

A module declares the modules it needs in ``[lifecycle] depends_on``. Stopping or removing a module a
running module needs is a high finding (ADR-0019's own example); starting a module whose dependency is not
running is a warning.

``config set`` changes one declared setting on the change path. Signalbox writes ``config.toml`` itself: only
the one key's line changes, the rest of the file stays byte for byte, a backup is kept and the file is
replaced in one step. A running module is restarted so that it uses the new value; when it refuses the value,
the old file is put back and the module runs as before. Undo puts the old value back and restarts it again.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sy_testing import write_module

from hermes_signalbox import configwrite
from hermes_signalbox.changes import ChangeNotApplied, ChangeRefused
from hermes_signalbox.core import BUILTIN_MODULES, Core
from hermes_signalbox.errors import CapabilityDenied, ConfigError, SignalboxError, UsageError
from hermes_signalbox.manifest import load_manifest, validate_document

KNOB = """
    class Mod:
        def __init__(self):
            self.ctx = None
            self.seen = None
        def activate(self, ctx):
            level = ctx.config.get("level", 3)
            if level == 7:
                raise ValueError("level 7 is not accepted")
            self.ctx = ctx
            self.seen = dict(ctx.config)
        def deactivate(self):
            self.ctx = None
        def health(self):
            return (self.ctx is not None, "ok")
"""

KNOB_SETTINGS = """
[settings.level]
type = "integer"
default = 3
minimum = 1
maximum = 10
meaning = "How much."

[settings.colour]
type = "string"
default = "red"
choices = ["red", "green"]
meaning = "Which colour."

[settings.tags]
type = "list"
default = []
meaning = "Tags."

[settings.loud]
type = "boolean"
default = false
meaning = "Whether it is loud."

[settings.webhook]
type = "string"
default = ""
sensitive = true
meaning = "A webhook address; shown only as set or not set."
"""

ORIGINAL = """# Signalbox configuration, kept by hand
[log]
level = "INFO"   # keep INFO

[modules.knob]
# how much knob
level = 4  # four is enough
colour = "green"

[modules.other]
x = 1
"""


@pytest.fixture(autouse=True)
def _no_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SIGNALBOX_DATA_DIR", raising=False)


def _modules(root: Path) -> None:
    d = write_module(root, "knob", KNOB, request=("fs.read",))
    (d / "module.toml").write_text(
        (d / "module.toml").read_text(encoding="utf-8") + KNOB_SETTINGS, encoding="utf-8"
    )
    u = write_module(root, "user")
    (u / "module.toml").write_text(
        (u / "module.toml").read_text(encoding="utf-8") + 'depends_on = ["knob"]\n', encoding="utf-8"
    )


def _core(tmp_path: Path, config: str | None = ORIGINAL) -> Core:
    root = tmp_path / "modules"
    if not root.exists():
        _modules(root)
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    if config is not None:
        (data / "config.toml").write_bytes(config.encode("utf-8"))
    roots = [Path(BUILTIN_MODULES), root]
    return Core(data_dir=data, trusted_roots=roots, module_roots=roots, hosting=True)


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    with _core(tmp_path) as c:
        c.run("module", "grant", {"id": "knob", "capability": "fs.read"}, actor="t")
        c.run("module", "activate", {"id": "knob"}, actor="t")
        yield c


def knob(core: Core) -> Any:
    return core.manager._entry("knob").instance


def config_file(core: Core) -> Path:
    return Path(core.config_file)


def setting(core: Core, key: str) -> dict[str, Any]:
    rows = core.run("config", "show", {"module": "knob"}, actor="cli")["settings"]
    return next(r for r in rows if r["key"] == key)


def config_set(core: Core, key: str, value: str = "", actor: str = "cli", **kw: Any) -> Any:
    return core.run("config", "set", {"module": "knob", "key": key, "value": value, **kw}, actor=actor)


def codes(result: Any) -> set[str]:
    return {f["code"] for f in result["change"]["findings"]}


# --- config set on the change path --------------------------------------------------------------------------


def test_h6_wp9b3_config_set_changes_the_setting_and_restarts_the_running_module(core: Core) -> None:
    assert knob(core).seen["level"] == 4
    before = knob(core)
    result = config_set(core, "level", "6")
    assert result["change"]["applied"] and result["change"]["can_undo"]
    assert "restarts" in codes(result)
    assert setting(core, "level")["value"] == 6
    assert setting(core, "level")["source"] == "config.toml"
    assert knob(core).seen["level"] == 6  # the module runs with the new value
    assert knob(core) is not before  # started again, so it read the setting again
    assert core.manager.info("knob").status.value == "active"


def test_h6_wp9b3_only_the_one_line_changes_and_its_comment_stays(core: Core) -> None:
    config_set(core, "level", "6")
    after = config_file(core).read_text(encoding="utf-8")
    assert after == ORIGINAL.replace("level = 4  # four is enough", "level = 6  # four is enough")


def test_h6_wp9b3_a_new_key_goes_into_the_module_table_and_the_rest_stays(core: Core) -> None:
    config_set(core, "tags", "a, b")
    after = config_file(core).read_text(encoding="utf-8")
    assert after == ORIGINAL.replace('colour = "green"\n', 'colour = "green"\ntags = ["a", "b"]\n')
    assert knob(core).seen["tags"] == ["a", "b"]


def test_h6_wp9b3_values_are_read_by_the_declared_type(core: Core) -> None:
    config_set(core, "loud", "yes")
    config_set(core, "tags", '["x", "y z"]')
    assert knob(core).seen["loud"] is True
    assert knob(core).seen["tags"] == ["x", "y z"]


@pytest.mark.parametrize(
    ("key", "value", "words"),
    [
        ("level", "eleven", "integer"),
        ("level", "11", "1 to 10"),
        ("colour", "blue", "red, green"),
        ("loud", "perhaps", "true or false"),
        ("nope", "1", "declares no setting"),
    ],
)
def test_h6_wp9b3_a_value_the_declaration_does_not_allow_is_refused_before_anything_changes(
    core: Core, key: str, value: str, words: str
) -> None:
    before = config_file(core).read_bytes()
    with pytest.raises(UsageError, match=words):
        config_set(core, key, value)
    assert config_file(core).read_bytes() == before


def test_h6_wp9b3_a_sensitive_setting_is_set_by_hand_only(core: Core) -> None:
    before = config_file(core).read_bytes()
    with pytest.raises(ChangeRefused) as caught:
        config_set(core, "webhook", "http://127.0.0.1:5678/secret-path")
    assert "secret-path" not in json.dumps(caught.value.check)
    assert config_file(core).read_bytes() == before


def test_h6_wp9b3_undo_puts_the_old_value_back_and_restarts_again(core: Core) -> None:
    original = config_file(core).read_bytes()
    result = config_set(core, "level", "6")
    config_set(core, "tags", "a")
    core.run("change", "undo", {"id": result["change"]["id"]}, actor="cli")
    assert knob(core).seen["level"] == 4
    later = core.run("change", "list", {}, actor="cli")["changes"][1]
    core.run("change", "undo", {"id": later["id"]}, actor="cli")
    assert config_file(core).read_bytes() == original  # a key that was not set is removed again
    assert "tags" not in knob(core).seen


def test_h6_wp9b3_reset_removes_the_key_so_the_default_applies(core: Core) -> None:
    result = config_set(core, "level", reset=True)
    assert setting(core, "level")["source"] == "default"
    assert knob(core).seen.get("level") is None
    assert "level = 4" not in config_file(core).read_text(encoding="utf-8")
    core.run("change", "undo", {"id": result["change"]["id"]}, actor="cli")
    import tomllib

    # the key comes back at the end of its table, so only the parsed file is the same as before
    assert tomllib.loads(config_file(core).read_text(encoding="utf-8")) == tomllib.loads(ORIGINAL)
    assert knob(core).seen["level"] == 4


def test_h6_wp9b3_a_value_the_module_refuses_leaves_the_old_file_and_the_module_running(core: Core) -> None:
    before = config_file(core).read_bytes()
    # the module's own text is not shown (module-supplied free text), only the kind of error
    with pytest.raises(SignalboxError, match=r"did not accept the new value.*ValueError"):
        config_set(core, "level", "7")
    assert config_file(core).read_bytes() == before
    assert core.manager.info("knob").status.value == "active"
    assert knob(core).seen["level"] == 4
    assert setting(core, "level")["value"] == 4


def test_h6_wp9b3_each_write_keeps_a_backup_of_the_file_it_replaced(core: Core) -> None:
    config_set(core, "level", "6")
    backups = sorted((core.data_dir / "config-backups").glob("config-*.toml"))
    assert [b.read_text(encoding="utf-8") for b in backups] == [ORIGINAL]


def test_h6_wp9b3_a_stopped_module_is_not_started_and_the_check_says_when_it_applies(core: Core) -> None:
    core.run("module", "deactivate", {"id": "knob"}, actor="t")
    result = config_set(core, "level", "5")
    assert "next_start" in codes(result)
    assert core.manager.info("knob").status.value != "active"
    core.run("module", "activate", {"id": "knob"}, actor="t")
    assert knob(core).seen["level"] == 5


def test_h6_wp9b3_a_hand_edit_after_the_check_makes_the_apply_ask_for_a_new_check(core: Core) -> None:
    check = core.run(
        "change",
        "check",
        {"op": "config set", "args": {"module": "knob", "key": "level", "value": "6"}},
        actor="cli",
    )
    path = config_file(core)
    path.write_text(
        path.read_text(encoding="utf-8").replace('colour = "green"', 'colour = "red"'), encoding="utf-8"
    )
    with pytest.raises(SignalboxError, match="check"):
        core.run("change", "apply", {"check_id": check["check_id"]}, actor="cli")
    assert "level = 4" in path.read_text(encoding="utf-8")


def test_h6_wp9b3_a_value_the_writer_cannot_place_is_left_for_a_hand_edit(tmp_path: Path) -> None:
    text = '[modules.knob]\ntags = [\n  "a",\n  "b",\n]\n'
    with _core(tmp_path, text) as c:
        with pytest.raises(SignalboxError, match="by hand"):
            config_set(c, "tags", "c")
        assert (tmp_path / "data" / "config.toml").read_text(encoding="utf-8") == text


def test_h6_wp9b3_a_missing_config_file_is_created(tmp_path: Path) -> None:
    with _core(tmp_path, None) as c:
        config_set(c, "level", "2")
        assert (tmp_path / "data" / "config.toml").read_text(
            encoding="utf-8"
        ) == "[modules.knob]\nlevel = 2\n"


def test_h6_wp9b3_the_model_cannot_set_a_setting(core: Core) -> None:
    with pytest.raises(CapabilityDenied):
        config_set(core, "level", "6", actor="hermes")


# --- the writer on its own ----------------------------------------------------------------------------------


def test_h6_wp9b3_writer_keeps_windows_line_endings() -> None:
    text = "[modules.knob]\r\nlevel = 4\r\n"
    assert configwrite.set_key(text, "knob", "level", 5) == "[modules.knob]\r\nlevel = 5\r\n"
    assert (
        configwrite.set_key(text, "knob", "colour", "red")
        == '[modules.knob]\r\nlevel = 4\r\ncolour = "red"\r\n'
    )


def test_h6_wp9b3_writer_adds_a_table_at_the_end_when_there_is_none() -> None:
    assert configwrite.set_key('[log]\nlevel = "INFO"', "knob", "level", 2) == (
        '[log]\nlevel = "INFO"\n\n[modules.knob]\nlevel = 2\n'
    )


def test_h6_wp9b3_writer_puts_a_new_key_before_the_blank_lines_that_end_the_table() -> None:
    text = "[modules.knob]\nlevel = 4\n\n\n[modules.other]\nx = 1\n"
    assert configwrite.set_key(text, "knob", "loud", True) == (
        "[modules.knob]\nlevel = 4\nloud = true\n\n\n[modules.other]\nx = 1\n"
    )


def test_h6_wp9b3_writer_escapes_strings_so_they_read_back_the_same() -> None:
    import tomllib

    tricky = 'quote " backslash \\ tab \t # not a comment'
    out = configwrite.set_key("", "knob", "colour", tricky)
    assert tomllib.loads(out)["modules"]["knob"]["colour"] == tricky


@pytest.mark.parametrize(
    "text",
    [
        "[modules]\nknob = { level = 4 }\n",  # an inline table
        "[modules]\nknob.level = 4\n",  # dotted keys
        '[modules.knob]\nlevel = """\n5\n"""\n',  # a value over several lines
    ],
)
def test_h6_wp9b3_writer_refuses_a_layout_it_cannot_change_safely(text: str) -> None:
    with pytest.raises(ConfigError, match="by hand"):
        configwrite.set_key(text, "knob", "level", 5)


def test_h6_wp9b3_writer_removes_only_the_key_on_reset() -> None:
    text = '[modules.knob]\nlevel = 4  # four\ncolour = "red"\n'
    assert configwrite.set_key(text, "knob", "level", None) == '[modules.knob]\ncolour = "red"\n'
    assert configwrite.set_key(text, "knob", "loud", None) == text  # nothing to remove


# --- declared dependencies ----------------------------------------------------------------------------------


@pytest.fixture
def both(core: Core) -> Core:
    core.run("module", "activate", {"id": "user"}, actor="t")
    return core


def test_h6_wp9b3_stopping_a_module_another_running_module_needs_is_high(both: Core) -> None:
    with pytest.raises(ChangeNotApplied) as caught:
        both.run("module", "deactivate", {"id": "knob"}, actor="cli")
    [found] = [f for f in caught.value.check["findings"] if f["code"] == "needed_by"]
    assert found["severity"] == "high" and "user" in found["message"]
    assert both.manager.info("knob").status.value == "active"
    result = both.run(
        "module", "deactivate", {"id": "knob", "apply_anyway": True, "reason": "testing"}, actor="cli"
    )
    assert result["change"]["consent"] == "apply anyway"


def test_h6_wp9b3_removing_a_module_another_running_module_needs_is_high(both: Core) -> None:
    with pytest.raises(ChangeNotApplied, match=r"apply anyway|apply-anyway"):
        both.run("module", "remove", {"id": "knob", "keep_data": True}, actor="cli")
    assert "knob" in both.manager.ids()


def test_h6_wp9b3_revoking_what_a_needed_module_cannot_run_without_is_high(both: Core) -> None:
    with pytest.raises(ChangeNotApplied):
        both.run("module", "revoke", {"id": "knob", "capability": "fs.read"}, actor="cli")


def test_h6_wp9b3_stopping_a_module_nothing_running_needs_has_no_such_finding(core: Core) -> None:
    result = core.run("module", "deactivate", {"id": "knob"}, actor="cli")
    assert "needed_by" not in codes(result)


def test_h6_wp9b3_starting_a_module_whose_dependency_is_not_running_is_a_warning(core: Core) -> None:
    core.run("module", "deactivate", {"id": "knob"}, actor="t")
    result = core.run("module", "activate", {"id": "user"}, actor="cli")
    [found] = [f for f in result["change"]["findings"] if f["code"] == "needs"]
    assert found["severity"] == "warning" and "knob" in found["message"]


def test_h6_wp9b3_restarting_for_a_setting_is_no_reason_to_warn_about_dependants(both: Core) -> None:
    result = config_set(both, "level", "6")
    assert "needed_by" not in codes(result)
    assert both.manager.info("user").status.value == "active"


def test_h6_wp9b3_the_router_declares_that_it_needs_the_resources_module() -> None:
    manifest = load_manifest(Path(BUILTIN_MODULES) / "router")
    assert manifest.depends_on == ("resources",)


@pytest.mark.parametrize(
    ("value", "words"),
    [
        (["knob", "knob"], "unique"),
        (["Bad-Id"], "does not match"),
        (["self"], "itself"),
        ("knob", "array|list"),
    ],
)
def test_h6_wp9b3_a_bad_dependency_declaration_refuses_the_manifest(value: Any, words: str) -> None:
    doc = {
        "schema": 1,
        "module": {
            "id": "self", "name": "s", "version": "0.1.0", "license": "Apache-2.0", "license_class": "open",
            "summary": "t", "requires_core": ">=1.0,<2", "isolation": "in-process", "entry": "mod:Mod",
        },
        "capabilities": {"request": []},
        "contributes": {},
        "lifecycle": {"activation": "manual", "depends_on": value},
    }  # fmt: skip
    errors = validate_document(doc)
    assert errors and any(__import__("re").search(words, e) for e in errors), errors
