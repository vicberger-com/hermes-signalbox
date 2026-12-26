"""The Models page's changes, as the ordered sets it sends to /change/check."""

import re

import pytest

from hermes_signalbox.hermes.models_changes import (
    add_subagent,
    change_subagent_model,
    replace_and_remove,
    set_spending,
    use_label,
)

QWEN = "openrouter/qwen/qwen3-coder:free"


def _act(module: str, action: str, **args: object) -> dict:
    return {"op": "module action", "args": {"id": module, "action": action, "args": args}}


def test_add_subagent_builds_the_pool_binding_and_role() -> None:
    assert add_subagent("coding", "Writes code", QWEN, set()) == [
        _act("resources", "pool_create", name="role-coding"),
        _act("resources", "pool_add", pool="role-coding", id=QWEN),
        _act("resources", "bind", consumer="subagent:coding", pool="role-coding"),
        _act("workers", "role_set", name="coding", description="Writes code", tier="T5", max_minutes=60),
    ]


def test_add_subagent_skips_an_existing_pool() -> None:
    steps = add_subagent("coding", "Writes code", QWEN, {"role-coding"})
    assert [s["args"]["action"] for s in steps] == ["pool_add", "bind", "role_set"]


@pytest.mark.parametrize("name", ["", "Coding", "1a", "a b", "a" * 33, "a.b"])
def test_add_subagent_refuses_a_bad_name(name: str) -> None:
    with pytest.raises(
        ValueError, match=re.escape("A subagent name uses lower-case letters, digits, - and _.")
    ):
        add_subagent(name, "x", QWEN, set())


def test_change_subagent_model_adds_before_it_removes() -> None:
    assert change_subagent_model("coding", "a/old", "b/new") == [
        _act("resources", "pool_add", pool="role-coding", id="b/new"),
        _act("resources", "pool_remove", pool="role-coding", id="a/old"),
    ]


def test_set_spending_sets_the_limit_before_the_grant() -> None:
    # Security review M-2: a set that stops between the steps leaves a limit without the grant (nothing paid),
    # never the grant without a limit.
    assert set_spending(500, "free", False) == [
        _act("router", "spend_limit", cents_per_day=500, after="free"),
        {"op": "module grant", "args": {"id": "router", "capability": "llm.paid"}},
    ]


def test_set_spending_without_grant_needed() -> None:
    assert set_spending(500, "ask", True) == [_act("router", "spend_limit", cents_per_day=500, after="ask")]
    assert set_spending(0, "free", False) == [_act("router", "spend_limit", cents_per_day=0, after="free")]


def test_replace_and_remove_primary() -> None:
    assert replace_and_remove("a/old", ["primary"], {"primary": "b/new"}) == [
        _act("router", "primary_set", id="b/new"),
        _act("resources", "list_remove", id="a/old"),
    ]


def test_replace_and_remove_primary_and_subagent() -> None:
    assert replace_and_remove(
        "a/old", ["primary", "subagent:coding"], {"primary": "b/n", "subagent:coding": "c/n"}
    ) == [
        _act("router", "primary_set", id="b/n"),
        _act("resources", "pool_add", pool="role-coding", id="c/n"),
        _act("resources", "pool_remove", pool="role-coding", id="a/old"),
        _act("resources", "list_remove", id="a/old"),
    ]


def test_replace_and_remove_needs_every_replacement() -> None:
    with pytest.raises(ValueError, match=re.escape("Choose a replacement for your primary model.")):
        replace_and_remove("a/old", ["primary"], {})
    with pytest.raises(ValueError, match=re.escape("Choose a replacement for the Coding subagent.")):
        replace_and_remove("a/old", ["subagent:coding"], {})


def test_use_label_is_plain_words() -> None:
    assert use_label("primary") == "your primary model"
    assert use_label("subagent:coding") == "the Coding subagent"


def test_the_same_model_is_not_a_change() -> None:
    with pytest.raises(ValueError, match=re.escape("Choose a different model.")):
        change_subagent_model("coding", "a/old", "a/old")
    with pytest.raises(ValueError, match=re.escape("Choose a different model.")):
        replace_and_remove("a/old", ["subagent:coding"], {"subagent:coding": "a/old"})
    with pytest.raises(ValueError, match=re.escape("Choose a different model.")):
        replace_and_remove("a/old", ["primary"], {"primary": "a/old"})
