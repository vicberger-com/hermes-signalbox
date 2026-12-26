"""The changes the Models page sends, as ordered sets of change-path requests.

Pure: nothing here calls the core. Each function returns the requests for ``/change/check`` in the order they
must be applied. Task 7 mirrors these lists in the page's JavaScript, so keep the shapes and key order stable.
"""

import re
from typing import Any

_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}\Z")  # the workers module's role name


def _action(module: str, action: str, **args: Any) -> dict[str, Any]:
    return {"op": "module action", "args": {"id": module, "action": action, "args": args}}


def _pool(name: str) -> str:
    if not _NAME.match(name):
        raise ValueError("A subagent name uses lower-case letters, digits, - and _.")
    return f"role-{name}"


def use_label(use: str) -> str:
    """A use as words: ``primary`` is "your primary model", ``subagent:coding`` is "the Coding subagent"."""
    if use == "primary":
        return "your primary model"
    name = use.removeprefix("subagent:")
    return f"the {name[:1].upper()}{name[1:]} subagent"


def add_subagent(name: str, purpose: str, model_id: str, existing_pools: set[str]) -> list[dict[str, Any]]:
    pool = _pool(name)
    steps: list[dict[str, Any]] = []
    if pool not in existing_pools:
        steps.append(_action("resources", "pool_create", name=pool))
    steps.append(_action("resources", "pool_add", pool=pool, id=model_id))
    steps.append(_action("resources", "bind", consumer=f"subagent:{name}", pool=pool))
    steps.append(_action("workers", "role_set", name=name, description=purpose, tier="T5", max_minutes=60))
    return steps


def change_subagent_model(name: str, old_id: str, new_id: str) -> list[dict[str, Any]]:
    """Add the new model first, so the pool is never empty."""
    pool = _pool(name)
    if new_id == old_id:
        raise ValueError("Choose a different model.")
    return [
        _action("resources", "pool_add", pool=pool, id=new_id),
        _action("resources", "pool_remove", pool=pool, id=old_id),
    ]


def make_primary(model_id: str) -> list[dict[str, Any]]:
    """The router chooses only among the main conversation's models (W-28): hand it the short list, then set
    the primary. Adding a model alone changes nothing about routing."""
    return [_action("resources", "use_list"), _action("router", "primary_set", id=model_id)]


def set_spending(cents_per_day: int, after: str, paid_granted: bool) -> list[dict[str, Any]]:
    """The limit first, then the ``llm.paid`` grant (security review M-2): a set that stops in between
    leaves a limit without the grant, so nothing is paid, never paid use with no ceiling."""
    steps = [_action("router", "spend_limit", cents_per_day=cents_per_day, after=after)]
    if cents_per_day > 0 and not paid_granted:
        steps.append({"op": "module grant", "args": {"id": "router", "capability": "llm.paid"}})
    return steps


def replace_and_remove(model_id: str, uses: list[str], replacements: dict[str, str]) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for use in uses:
        if use not in replacements:
            raise ValueError(f"Choose a replacement for {use_label(use)}.")
        new = replacements[use]
        if new == model_id:
            raise ValueError("Choose a different model.")
        if use == "primary":
            steps.append(_action("router", "primary_set", id=new))
        else:
            steps.extend(change_subagent_model(use.removeprefix("subagent:"), model_id, new))
    steps.append(_action("resources", "list_remove", id=model_id))
    return steps
