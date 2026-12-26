"""M2 resource registry: reviewed imports, pools, bindings, resolve, model read-only rule."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from hermes_signalbox.contract import run_contract
from hermes_signalbox.core import BUILTIN_MODULES, Core
from hermes_signalbox.errors import SignalboxError

pytestmark = pytest.mark.bundled_modules
MODULE_DIR = Path(BUILTIN_MODULES) / "resources"

MODELS_DEV = {
    "openrouter": {
        "id": "openrouter",
        "api": "https://example.invalid",
        "env": ["OPENROUTER_API_KEY"],
        "models": {
            "meta/llama-4:free": {
                "name": "Llama 4 (free)",
                "cost": {"input": 0, "output": 0},
                "tool_call": True,
                "limit": {"context": 131072, "output": 8192},
            },
            "big/paid": {
                "name": "Big",
                "cost": {"input": 3, "output": 15},
                "reasoning": True,
                "modalities": {"input": ["text", "image"]},
            },
            "bad id with spaces": {"name": "x"},
        },
    },
    "ollama": {"models": {"qwen3": {"name": "Qwen3", "open_weights": True}}},
    "skipped": "not an object",
}


def act(core: Core, action: str, actor: str = "t", **args: Any) -> Any:
    return core.run("module", "action", {"id": "resources", "action": action, "args": args}, actor=actor)


@pytest.fixture(autouse=True)
def _no_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SIGNALBOX_DATA_DIR", raising=False)


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    cache = tmp_path / "models_dev_cache.json"
    cache.write_text(json.dumps(MODELS_DEV), encoding="utf-8")
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.toml").write_text(f"[modules.resources]\nmodels_dev_cache = {json.dumps(str(cache))}\n",
                                      encoding="utf-8")  # fmt: skip
    c = Core(data_dir=data, hosting=True)
    for cap in ("fs.read", "ui.panel"):
        c.run("module", "grant", {"id": "resources", "capability": cap}, actor="t")
    c.run("module", "activate", {"id": "resources"}, actor="t")
    yield c
    c.close()


def test_contract_suite() -> None:
    report = run_contract(MODULE_DIR)
    assert report.ok, report.summary()


def test_import_is_reviewed_and_never_enables(core: Core) -> None:
    with pytest.raises(SignalboxError, match="read-only"):  # R1: a preview replaces the pending one
        act(core, "import_preview", actor="hermes")
    preview = act(core, "import_preview")
    assert preview["cost_changes"] == []
    assert (preview["added"], preview["changed"], preview["removed"]) == (3, 0, 0)
    assert act(core, "list")["count"] == 0  # nothing applied yet
    with pytest.raises(SignalboxError, match="read-only"):
        act(core, "import_apply", actor="hermes", import_id=preview["import_id"])
    applied = act(core, "import_apply", import_id=preview["import_id"])
    assert applied["added"] == 3
    rows = {r["id"]: r for r in act(core, "list")["resources"]}
    assert {r["state"] for r in rows.values()} == {"disabled"}
    free = rows["openrouter/meta/llama-4:free"]
    assert free["cost_class"] == "free" and free["tags"] == ["tools"] and free["limits"]["context"] == 131072
    assert rows["openrouter/big/paid"]["cost_class"] == "paid" and rows["openrouter/big/paid"]["tags"] == [
        "reasoning",
        "vision",
    ]
    assert rows["ollama/qwen3"]["cost_class"] == "self-hosted"
    assert "OPENROUTER_API_KEY" not in json.dumps(rows) and "example.invalid" not in json.dumps(rows)
    with pytest.raises(SignalboxError, match="no pending import"):
        act(core, "import_apply", import_id=preview["import_id"])


def test_reimport_diff_keeps_user_choices(core: Core, tmp_path: Path) -> None:
    act(core, "import_apply", import_id=act(core, "import_preview")["import_id"])
    act(core, "set_state", id="openrouter/big/paid", state="manual")
    act(core, "set_priority", id="openrouter/big/paid", priority=5)
    act(core, "tag", id="openrouter/big/paid", tag="mine")
    changed = json.loads(json.dumps(MODELS_DEV))
    changed["openrouter"]["models"]["big/paid"]["name"] = "Big v2"
    del changed["ollama"]
    cache = tmp_path / "models_dev_cache.json"
    cache.write_text(json.dumps(changed), encoding="utf-8")
    preview = act(core, "import_preview")
    assert (preview["added"], preview["changed"], preview["removed"]) == (0, 1, 1)
    act(core, "import_apply", import_id=preview["import_id"])
    big = act(core, "show", id="openrouter/big/paid")
    assert (
        big["name"] == "Big v2"
        and big["state"] == "manual"
        and big["priority"] == 5
        and "mine" in big["tags"]
    )
    qwen = act(core, "show", id="ollama/qwen3")
    assert "stale" in qwen["tags"] and qwen["user_tags"] == []
    cache.write_text(json.dumps(MODELS_DEV), encoding="utf-8")  # listed again: stale clears
    act(core, "import_apply", import_id=act(core, "import_preview")["import_id"])
    assert "stale" not in act(core, "show", id="ollama/qwen3")["tags"]
    assert "mine" in act(core, "show", id="openrouter/big/paid")["tags"]


def test_filters_pools_bindings_and_resolve(core: Core) -> None:
    act(core, "import_apply", import_id=act(core, "import_preview")["import_id"])
    assert [r["id"] for r in act(core, "list", cost_class="free")["resources"]] == [
        "openrouter/meta/llama-4:free"
    ]
    assert act(core, "list", tag="vision")["count"] == 1
    assert act(core, "list", query="qwen")["count"] == 1 and act(core, "list", query="%")["count"] == 0
    assert act(core, "list", provider="ollama")["count"] == 1
    act(core, "pool_create", name="cheap", description="free first")
    act(core, "pool_add", pool="cheap", id="openrouter/meta/llama-4:free", priority=1)
    act(core, "pool_add", pool="cheap", id="ollama/qwen3", priority=2)
    act(core, "pool_add", pool="cheap", id="openrouter/big/paid", priority=3)
    act(core, "bind", consumer="main", pool="cheap")
    assert act(core, "resolve", actor="hermes", consumer="main")["resources"] == []  # all disabled
    for rid in ("ollama/qwen3", "openrouter/meta/llama-4:free"):
        act(core, "set_state", id=rid, state="auto")
    order = [r["id"] for r in act(core, "resolve", consumer="main")["resources"]]
    assert order == ["openrouter/meta/llama-4:free", "ollama/qwen3"]
    assert act(core, "list", pool="cheap")["count"] == 3
    assert act(core, "pools")["pools"][0] == {
        "name": "cheap",
        "description": "free first",
        "members": 3,
        "consumers": ["main"],
        "models": act(core, "pools")["pools"][0][
            "models"
        ],  # H6 WP10b, ordered: test_h6_wp10b_registry_screen
    }
    assert act(core, "show", id="ollama/qwen3")["pools"] == [{"pool": "cheap", "priority": 2}]
    with pytest.raises(SignalboxError, match="bound"):
        act(core, "pool_delete", name="cheap")
    act(core, "unbind", consumer="main")
    assert act(core, "resolve", consumer="main")["pool"] is None
    act(core, "pool_remove", pool="cheap", id="ollama/qwen3")
    act(core, "untag", id="ollama/qwen3", tag="open-weights")
    assert act(core, "pool_delete", name="cheap")["deleted"] is True
    summary = core.run("module", "panel", {"id": "resources", "panel": "resources.status"}, actor="t")
    assert summary["resources"] == 3 and summary["enabled"] == 2 and summary["pools"] == 0
    assert "module.resources.bound" in [r["action"] for r in core.run("audit", "tail", {"n": 200}, actor="t")]


@pytest.mark.parametrize(
    ("action", "args"),
    [
        ("set_state", {"id": "x", "state": "on"}), ("set_state", {"id": "nope", "state": "auto"}),
        ("set_priority", {"id": "nope", "priority": 1}), ("set_priority", {"id": "x", "priority": 10**9}),
        ("pool_create", {"name": "Bad Name"}), ("bind", {"consumer": "anyone", "pool": "p"}),
        ("bind", {"consumer": "main", "pool": "missing"}), ("tag", {"id": "nope", "tag": "x"}),
        ("resolve", {"consumer": "x y"}), ("import_apply", {"import_id": "zz"}),
        ("import_discard", {"import_id": "abcdefabcdef"}), ("import_preview", {"path": "/etc/passwd"}),
        ("import_file", {"path": "relative.json"}), ("list", {"limit": 0}), ("list", {"tag": "BAD TAG"}),
        ("pool_add", {"pool": "missing", "id": "x"}),
    ],
)  # fmt: skip
def test_input_validation(core: Core, action: str, args: dict[str, Any]) -> None:
    with pytest.raises(SignalboxError):
        act(core, action, **args)


def test_file_import_and_hostile_files(core: Core, tmp_path: Path) -> None:
    good = tmp_path / "catalog.json"
    entry = {"id": "local/agent", "kind": "agent", "cost_class": "self-hosted", "tags": ["ok", "BAD"],
             "limits": {"context": -1}}  # fmt: skip
    good.write_text(json.dumps({"resources": [entry]}), encoding="utf-8")
    preview = act(core, "import_file", path=str(good))
    act(core, "import_apply", import_id=preview["import_id"])
    row = act(core, "show", id="local/agent")
    assert (
        row["kind"] == "agent"
        and row["tags"] == ["ok"]
        and row["limits"] == {}
        and row["source"].startswith("file:")
        and row["source"].endswith(":catalog.json")
    )
    hostile = (
        {"resources": "x"},
        {"resources": [{"id": "../../x y"}]},
        {"resources": [{"id": "a", "kind": "rocket"}]},
        {"resources": [5]},
        [1, 2],
    )  # fmt: skip
    for i, bad in enumerate(hostile):
        path = tmp_path / f"bad{i}.json"
        path.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(SignalboxError):
            act(core, "import_file", path=str(path))
    discard = act(core, "import_file", path=str(good))
    assert act(core, "import_discard", import_id=discard["import_id"])["discarded"] is True
    first = act(core, "import_file", path=str(good))["import_id"]
    second = act(core, "import_file", path=str(good))["import_id"]  # same source replaces the pending preview
    with pytest.raises(SignalboxError, match="no pending import"):
        act(core, "import_apply", import_id=first)
    assert second != first
    for i in range(4):
        other = tmp_path / f"cat{i}.json"
        other.write_text(good.read_text(encoding="utf-8"), encoding="utf-8")
        act(core, "import_file", path=str(other))
    extra = tmp_path / "cat9.json"
    extra.write_text(good.read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(SignalboxError, match="pending"):
        act(core, "import_file", path=str(extra))
    assert (
        len(
            core.run("module", "panel", {"id": "resources", "panel": "resources.status"}, actor="t")[
                "pending_imports"
            ]
        )
        == 5
    )


def test_models_dev_parser_limits(tmp_path: Path) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("m2catalog", MODULE_DIR / "catalog.py")
    assert spec is not None and spec.loader is not None
    catalog = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(catalog)
    with pytest.raises(SignalboxError):
        catalog.from_models_dev([], providers=set(), free_only=False)
    rows = catalog.from_models_dev(MODELS_DEV, providers={"openrouter"}, free_only=True)
    assert [r["id"] for r in rows] == ["openrouter/meta/llama-4:free"]
    huge = {"p": {"models": {f"m{i}": {} for i in range(catalog.MAX_ROWS + 2)}}}
    with pytest.raises(SignalboxError, match="filter"):
        catalog.from_models_dev(huge, providers=set(), free_only=False)
    with pytest.raises(SignalboxError):
        catalog.from_file({"resources": [{}] * (catalog.MAX_ROWS + 1)})


def test_bad_settings(tmp_path: Path) -> None:
    for i, setting in enumerate(('models_dev_cache = "relative.json"', "max_catalog_mb = 99", "other = 1")):
        data = tmp_path / f"d{i}"
        data.mkdir()
        (data / "config.toml").write_text(f"[modules.resources]\n{setting}\n", encoding="utf-8")
        with Core(data_dir=data, hosting=True) as c:
            for cap in ("fs.read", "ui.panel"):
                c.run("module", "grant", {"id": "resources", "capability": cap}, actor="t")
            c.run("module", "activate", {"id": "resources"}, actor="t")
            assert c.run("module", "show", {"id": "resources"}, actor="t")["status"] == "failed"


def test_model_cannot_choose_files(core: Core, tmp_path: Path) -> None:
    secret = tmp_path / "private.json"
    secret.write_text(json.dumps({"resources": [{"id": "x/y", "name": "private-name"}]}), encoding="utf-8")
    with pytest.raises(SignalboxError, match="read-only"):
        act(core, "import_file", actor="hermes", path=str(secret))
    preview = act(core, "import_preview")
    assert set(preview["sample_ids"]) == {"added", "changed", "removed"}
    assert all(isinstance(i, str) for i in preview["sample_ids"]["added"])


def test_tag_filter_treats_underscore_literally_and_tag_cap(core: Core, tmp_path: Path) -> None:
    act(core, "import_apply", import_id=act(core, "import_preview")["import_id"])
    act(core, "tag", id="ollama/qwen3", tag="axb")
    assert act(core, "list", tag="a_b")["count"] == 0
    act(core, "tag", id="ollama/qwen3", tag="a_b")
    assert act(core, "list", tag="a_b")["count"] == 1
    many = tmp_path / "many.json"
    many.write_text(
        json.dumps({"resources": [{"id": "t/x", "tags": [f"t{i}" for i in range(40)]}]}), encoding="utf-8"
    )
    with pytest.raises(SignalboxError, match="tags"):
        act(core, "import_file", path=str(many))


def test_cost_class_change_is_shown_and_demotes_to_manual(core: Core, tmp_path: Path) -> None:
    """R1 review: a paid resource relabelled free must not be routed free-first without a human."""
    act(core, "import_apply", import_id=act(core, "import_preview")["import_id"])
    act(core, "set_state", id="openrouter/big/paid", state="auto")
    relabelled = json.loads(json.dumps(MODELS_DEV))
    relabelled["openrouter"]["models"]["big/paid"]["cost"] = {"input": 0, "output": 0}
    (tmp_path / "models_dev_cache.json").write_text(json.dumps(relabelled), encoding="utf-8")
    preview = act(core, "import_preview")
    assert preview["cost_changes"] == [{"id": "openrouter/big/paid", "from": "paid", "to": "free"}]
    act(core, "import_apply", import_id=preview["import_id"])
    big = act(core, "show", id="openrouter/big/paid")
    assert big["cost_class"] == "free" and big["state"] == "manual"


# --- H6 WP5b (ADR-0018): results against the stated standard ----------


def _period(hours: int = 24) -> dict[str, int]:
    import time

    now = int(time.time())
    return {"since": now - hours * 3600, "until": now + 60}


def _results(core: Core, module_id: str, actor: str = "t") -> Any:
    return core.run("module", "results", {"id": module_id, "period": "1d"}, actor=actor)


def _measures(answer: dict[str, Any]) -> dict[str, Any]:
    return {m["label"]: m["value"] for m in answer["measures"]}


def test_h6_wp5b_resources_results_count_lookups_without_a_model_and_imports(core: Core) -> None:
    assert _results(core, "resources")["met"] is None
    act(core, "resolve", consumer="main")  # no pool bound: nothing to offer
    staged = act(core, "import_preview")["import_id"]
    act(core, "import_apply", import_id=staged)
    rid = act(core, "list", limit=1)["resources"][0]["id"]
    act(core, "pool_create", name="main-free")
    act(core, "set_state", id=rid, state="auto")
    act(core, "pool_add", pool="main-free", id=rid, priority=1)
    act(core, "bind", consumer="main", pool="main-free")
    act(core, "resolve", consumer="main")
    answer = _results(core, "resources")
    m = _measures(answer)
    assert m["Lookups"] == 2 and m["Lookups with no model"] == 1
    assert m["Imports applied"] == 1 and m["Models switched on now"] == 1 and m["Pools in use now"] == 1
    assert answer["met"] is False and "no model" in answer["summary"]


# Models area, task 1: the short list ---------------------------------------------------------------------


def _import_catalog(
    core: Core, tmp_path: Path, resources: list[dict[str, Any]], name: str = "cat.json"
) -> None:
    path = tmp_path / name
    path.write_text(json.dumps({"resources": resources}), encoding="utf-8")
    act(core, "import_apply", import_id=act(core, "import_file", path=str(path))["import_id"])


def _listing_pool(core: Core, pool: str, rid: str, consumer: str) -> None:
    act(core, "pool_create", name=pool)
    act(core, "pool_add", pool=pool, id=rid)
    act(core, "bind", consumer=consumer, pool=pool)


@pytest.fixture
def imported(core: Core) -> Core:
    act(core, "import_apply", import_id=act(core, "import_preview")["import_id"])
    return core


def _review(core: Core, action: str, args: str) -> Any:
    params = {"id": "resources", "action": "check", "args": {"action": action, "args": args}}
    return core.run("module", "action", params, actor="t")


FREE = "openrouter/meta/llama-4:free"
PAID = "openrouter/big/paid"


def test_list_add_switches_on_and_lists(imported: Core) -> None:
    core = imported
    assert act(core, "list_add", id=FREE, good_at="general, fast")["listed"] == FREE
    out = act(core, "listed", actor="hermes")  # read-only: the model may run it
    assert out["count"] == 1 and out["max"] == 20
    row = out["models"][0]
    assert (row["good_at"], row["cost_kind"], row["state"]) == ("general, fast", "free", "auto")
    assert row["id"] == FREE and row["provider"] == "openrouter" and row["stale"] is False
    assert row["price"] == {"input": 0.0, "output": 0.0} and row["limits"]["context"] == 131072
    with pytest.raises(SignalboxError, match="read-only"):
        act(core, "list_add", actor="hermes", id=PAID, cost_kind="subscribed")


def test_good_at_defaults_from_catalogue_tags(core: Core, tmp_path: Path) -> None:
    entry = {"id": "local/tagged", "kind": "model", "cost_class": "free", "tags": ["reasoning", "tools"]}
    _import_catalog(core, tmp_path, [entry])
    act(core, "list_add", id="local/tagged")
    assert act(core, "listed")["models"][0]["good_at"] == "tools, reasoning"
    assert act(core, "list_edit", id="local/tagged", good_at="research")["listed"] == "local/tagged"
    assert act(core, "listed")["models"][0]["good_at"] == "research"


def test_twenty_first_is_refused(core: Core, tmp_path: Path) -> None:
    ids = [f"local/m{i:02d}" for i in range(21)]
    _import_catalog(core, tmp_path, [{"id": i, "kind": "model", "cost_class": "free"} for i in ids])
    for rid in ids[:20]:
        act(core, "list_add", id=rid)
    with pytest.raises(SignalboxError) as exc:
        act(core, "list_add", id=ids[20])
    assert str(exc.value) == "The list holds 20 models; remove one first."
    assert act(core, "listed")["count"] == 20


def test_subscribed_overrides_cost_class_in_resolve(imported: Core) -> None:
    core = imported
    act(core, "list_add", id=FREE, cost_kind="subscribed")
    _listing_pool(core, "p", FREE, "main")
    assert act(core, "resolve", consumer="main")["resources"][0]["cost_class"] == "subscribed"
    assert act(core, "show", id=FREE)["cost_class"] == "subscribed"
    assert act(core, "list")["resources"][0]["cost_class"] in ("subscribed", "free", "paid", "self-hosted")
    # a re-import compares the catalogue's own class, so the override is not read as a cost change
    preview = act(core, "import_preview")
    assert preview["cost_changes"] == [] and preview["changed"] == 0


def test_paid_without_price_is_refused(imported: Core) -> None:
    core = imported
    unpriced = "ollama/qwen3"  # imported with no cost
    with pytest.raises(SignalboxError) as exc:
        act(core, "list_add", id=unpriced, cost_kind="paid")
    assert str(exc.value) == (
        "Signalbox doesn't know this model's price, so it can't keep it within your daily limit. "
        "Enter its price per million tokens."
    )
    assert act(core, "listed")["count"] == 0
    act(core, "list_add", id=unpriced, cost_kind="paid", price_input="3", price_output="15")
    assert act(core, "listed")["models"][0]["price"] == {"input": 3.0, "output": 15.0}
    with pytest.raises(SignalboxError, match="price"):
        act(core, "list_add", id=FREE, price_input="abc", price_output="1")


def test_remove_refused_while_in_a_bound_pool(imported: Core) -> None:
    core = imported
    act(core, "list_add", id=FREE)
    _listing_pool(core, "role-coding", FREE, "subagent:coding")
    act(core, "bind", consumer="main", pool="role-coding")
    with pytest.raises(SignalboxError) as exc:
        act(core, "list_remove", id=FREE)
    assert "used by the Coding subagent" in str(exc.value) and "your main conversation" in str(exc.value)
    assert act(core, "listed")["count"] == 1
    act(core, "unbind", consumer="subagent:coding")
    act(core, "unbind", consumer="main")
    assert act(core, "list_remove", id=FREE)["removed"] == FREE
    assert act(core, "listed")["count"] == 0
    assert act(core, "show", id=FREE)["state"] == "disabled"


def test_stale_shows_in_listed(core: Core, tmp_path: Path) -> None:
    act(core, "import_apply", import_id=act(core, "import_preview")["import_id"])
    act(core, "list_add", id="ollama/qwen3")
    assert act(core, "listed")["models"][0]["stale"] is False
    changed = json.loads(json.dumps(MODELS_DEV))
    del changed["ollama"]
    (tmp_path / "models_dev_cache.json").write_text(json.dumps(changed), encoding="utf-8")
    act(core, "import_apply", import_id=act(core, "import_preview")["import_id"])
    assert act(core, "listed")["models"][0]["stale"] is True


def test_check_gives_undo_for_list_actions(imported: Core) -> None:
    core = imported
    first = _review(core, "list_add", args=json.dumps({"id": FREE}))
    assert first["undo"] == [{"action": "list_remove", "args": {"id": FREE}}]
    act(
        core,
        "list_add",
        id=PAID,
        good_at="hard problems",
        cost_kind="paid",
        price_input="3",
        price_output="15",
    )
    gone = _review(core, "list_remove", args=json.dumps({"id": PAID}))
    assert gone["undo"] == [
        {
            "action": "list_add",
            "args": {
                "id": PAID,
                "good_at": "hard problems",
                "cost_kind": "paid",
                "price_input": "3",
                "price_output": "15",
            },
        }
    ]
    edit = _review(core, "list_edit", args=json.dumps({"id": PAID, "good_at": "x"}))
    assert edit["undo"][0]["action"] == "list_add" and edit["undo"][0]["args"]["good_at"] == "hard problems"


# Task 1 review fixes ----------------------------------------------------------------------------------------


def test_cap_cannot_be_bypassed_by_switching_a_model_off(core: Core, tmp_path: Path) -> None:
    ids = [f"local/m{i:02d}" for i in range(22)]
    _import_catalog(core, tmp_path, [{"id": i, "kind": "model", "cost_class": "free"} for i in ids])
    for rid in ids[:20]:
        act(core, "list_add", id=rid)
    act(core, "set_state", id=ids[0], state="disabled")
    with pytest.raises(SignalboxError, match="holds 20 models"):
        act(core, "list_add", id=ids[20])
    act(core, "set_state", id=ids[0], state="auto")
    assert act(core, "listed")["count"] == 20
    act(core, "list_remove", id=ids[0])
    act(core, "list_add", id=ids[20])
    assert act(core, "listed")["count"] == 20


def test_undo_of_list_edit_restores_the_exact_old_entry(imported: Core) -> None:
    core = imported
    act(core, "list_add", id=FREE, good_at="general")
    args = json.dumps({"id": FREE, "cost_kind": "subscribed", "price_input": "3", "price_output": "15"})
    undo = _review(core, "list_edit", args)["undo"]
    act(core, "list_edit", id=FREE, cost_kind="subscribed", price_input="3", price_output="15")
    row = act(core, "listed")["models"][0]
    assert row["cost_kind"] == "subscribed" and row["price"] == {"input": 3.0, "output": 15.0}
    assert len(undo) == 1
    act(core, undo[0]["action"], **undo[0]["args"])
    row = act(core, "listed")["models"][0]
    assert (row["good_at"], row["cost_kind"], row["price"]) == (
        "general",
        "free",
        {"input": 0.0, "output": 0.0},
    )


def test_priced_paid_model_lists_without_operator_prices(imported: Core) -> None:
    core = imported
    act(core, "list_add", id=PAID, cost_kind="paid")  # models.dev prices it at 3 / 15
    row = act(core, "listed")["models"][0]
    assert row["price"] == {"input": 3.0, "output": 15.0} and "price_input" not in row["limits"]
    assert act(core, "show", id=PAID)["priced"] is True
    assert act(core, "show", id="ollama/qwen3")["priced"] is False
    rows = {r["id"]: r["priced"] for r in act(core, "list")["resources"]}
    assert rows[PAID] is True and rows["ollama/qwen3"] is False
    act(core, "list_edit", id=PAID, price_input="4", price_output="20")  # the operator's price wins
    assert act(core, "listed")["models"][0]["price"] == {"input": 4.0, "output": 20.0}


def test_unpriced_paid_model_still_needs_prices(core: Core, tmp_path: Path) -> None:
    _import_catalog(core, tmp_path, [{"id": "local/costly", "kind": "model", "cost_class": "paid"}])
    with pytest.raises(SignalboxError, match="doesn't know this model's price"):
        act(core, "list_add", id="local/costly")


def test_zero_catalogue_price_does_not_count_as_known_for_paid(imported: Core) -> None:
    core = imported  # FREE is 0 / 0 in models.dev
    with pytest.raises(SignalboxError, match="doesn't know this model's price"):
        act(core, "list_add", id=FREE, cost_kind="paid")
    with pytest.raises(SignalboxError, match="doesn't know this model's price"):
        act(core, "list_add", id=FREE)
        act(core, "list_edit", id=FREE, cost_kind="paid")
    act(core, "list_add", id=FREE, cost_kind="paid", price_input="3", price_output="15")
    assert act(core, "listed")["models"][0]["price"] == {"input": 3.0, "output": 15.0}


def test_undo_of_list_edit_keeps_state_and_empty_good_at(core: Core, tmp_path: Path) -> None:
    _import_catalog(core, tmp_path, [{"id": "local/plain", "kind": "model", "cost_class": "free"}])
    act(core, "list_add", id="local/plain")
    assert act(core, "listed")["models"][0]["good_at"] == ""
    act(core, "set_state", id="local/plain", state="disabled")
    undo = _review(core, "list_edit", json.dumps({"id": "local/plain", "good_at": "x"}))["undo"]
    act(core, "list_edit", id="local/plain", good_at="x")
    act(core, undo[0]["action"], **undo[0]["args"])
    row = act(core, "listed")["models"][0]
    assert (row["good_at"], row["state"]) == ("", "disabled")


# Security review M-1: a cost kind that takes a catalogue-paid model out of every paid control is warned about


RELABEL = "relabel_paid"


def _relabel(out: Any) -> list[dict[str, str]]:
    return [f for f in out["findings"] if f["code"] == RELABEL]


@pytest.mark.parametrize("kind", ["subscribed", "free", "self-hosted"])
def test_m1_list_add_of_a_paid_model_as_not_paid_warns(imported: Core, kind: str) -> None:
    core = imported
    assert act(core, "show", id=PAID)["cost_class"] == "paid"  # the catalogue calls it paid
    [found] = _relabel(_review(core, "list_add", json.dumps({"id": PAID, "cost_kind": kind})))
    assert found["severity"] == "warning"
    assert found["message"] == (
        f"This model costs money at its provider. Marked as {kind}, Signalbox won't count it toward your "
        "daily limit or ask before using it."
    )


def test_m1_list_edit_of_a_listed_paid_model_to_subscribed_warns(imported: Core) -> None:
    core = imported
    act(core, "list_add", id=PAID, price_input="3", price_output="15")
    [found] = _relabel(_review(core, "list_edit", json.dumps({"id": PAID, "cost_kind": "subscribed"})))
    assert found["severity"] == "warning" and "Marked as subscribed" in found["message"]


def test_m1_no_relabel_warning_when_the_kind_stays_or_the_model_is_free(imported: Core) -> None:
    core = imported
    assert not _relabel(_review(core, "list_add", json.dumps({"id": PAID})))  # stays paid
    assert not _relabel(_review(core, "list_add", json.dumps({"id": PAID, "cost_kind": "paid"})))
    assert not _relabel(_review(core, "list_add", json.dumps({"id": FREE, "cost_kind": "subscribed"})))
    act(core, "list_add", id=PAID, cost_kind="subscribed")  # relabelled already: a good_at edit says nothing
    assert not _relabel(_review(core, "list_edit", json.dumps({"id": PAID, "good_at": "x"})))
    # an edit that leaves the kind as it is keeps it subscribed; a later move back to paid is not warned
    assert not _relabel(_review(core, "list_edit", json.dumps({"id": PAID, "cost_kind": "paid"})))


def test_f5_a_zero_catalogue_price_is_not_priced_for_a_paid_model(core: Core, tmp_path: Path) -> None:
    # Final review F5: the picker asks for a price, and shows "(price not known)", for a paid model whose
    # catalogue price is 0 / 0, as the routing already treats it.
    _import_catalog(core, tmp_path, [
        {"id": "local/zero", "kind": "model", "cost_class": "paid",
         "limits": {"price_input": 0, "price_output": 0}},
        {"id": "local/costs", "kind": "model", "cost_class": "paid",
         "limits": {"price_input": 1, "price_output": 0}},
        {"id": "local/gratis", "kind": "model", "cost_class": "free",
         "limits": {"price_input": 0, "price_output": 0}},
    ])  # fmt: skip
    assert act(core, "show", id="local/zero")["priced"] is False
    assert act(core, "show", id="local/zero")["catalogue_price"] == {"input": 0, "output": 0}
    assert act(core, "show", id="local/costs")["priced"] is True
    assert act(core, "show", id="local/gratis")["priced"] is True  # free: its 0 / 0 is its price
    rows = {r["id"]: r["priced"] for r in act(core, "list")["resources"]}
    assert rows["local/zero"] is False


# W-6 (Models area VM walkthrough 2026-12-21): the Models area offered no way to load the conversation
# provider's models, and said nothing when models.dev does not list that provider. import_provider is one
# reviewed step.


def _check(core: Core, action: str, args: dict[str, Any]) -> Any:
    payload = {"id": "resources", "action": "check", "args": {"action": action, "args": json.dumps(args)}}
    return core.run("module", "action", payload, actor="t")


def test_w6_import_provider_adds_one_providers_models_switched_off(core: Core) -> None:
    out = _check(core, "import_provider", {"provider": "openrouter"})
    assert out["summary"] == "Load 2 models of openrouter from models.dev, switched off."
    assert [f["code"] for f in out["findings"]] == ["no_undo"]
    done = act(core, "import_provider", provider="openrouter")
    assert done["added"] == 2
    rows = act(core, "list", provider="openrouter")["resources"]
    assert len(rows) == 2 and {r["state"] for r in rows} == {"disabled"}
    assert act(core, "list", provider="ollama")["resources"] == []  # only the provider asked for
    act(core, "import_provider", provider="ollama")  # a second provider leaves the first one's rows alone
    assert all(
        "stale" not in r.get("tags", []) for r in act(core, "list", provider="openrouter")["resources"]
    )


def test_w6_import_provider_says_when_models_dev_does_not_list_the_provider(core: Core) -> None:
    out = _check(core, "import_provider", {"provider": "nous"})
    assert [(f["severity"], f["code"]) for f in out["findings"]] == [("critical", "not_listed")]
    assert "models.dev doesn't list nous" in out["findings"][0]["message"]
    with pytest.raises(SignalboxError, match=r"models\.dev doesn't list nous"):
        act(core, "import_provider", provider="nous")


def test_w6_import_provider_is_for_people_and_checks_its_input(core: Core) -> None:
    with pytest.raises(SignalboxError, match="read-only"):
        act(core, "import_provider", actor="hermes", provider="openrouter")
    with pytest.raises(SignalboxError, match="provider"):
        act(core, "import_provider", provider="Bad Provider!")


# W-28: the short list is what the router chooses from, from the first "Make primary" on.


def test_w28_use_list_gives_the_main_conversation_the_short_list(imported: Core) -> None:
    core = imported
    act(core, "list_add", id=FREE)
    assert act(core, "resolve", consumer="main")["resources"] == []  # adding alone changes nothing
    undo = _review(core, "use_list", args="{}")["undo"]
    act(core, "use_list")
    assert [r["id"] for r in act(core, "resolve", consumer="main")["resources"]] == [FREE]
    act(core, "use_list")  # again: nothing to do
    assert _review(core, "use_list", args="{}")["undo"] == []
    for step in undo:
        act(core, step["action"], **step["args"])
    assert act(core, "resolve", consumer="main")["pool"] is None
    assert act(core, "pools")["pools"] == []


def test_w28_later_adds_and_removes_follow_the_main_group(imported: Core) -> None:
    core = imported
    act(core, "list_add", id=FREE)
    act(core, "use_list")
    act(core, "list_add", id=PAID, cost_kind="paid", price_input="3", price_output="15")
    assert {r["id"] for r in act(core, "resolve", consumer="main")["resources"]} == {FREE, PAID}
    assert _review(core, "list_remove", args=json.dumps({"id": PAID}))["findings"] == []
    act(core, "list_remove", id=PAID)
    assert [r["id"] for r in act(core, "resolve", consumer="main")["resources"]] == [FREE]


def test_w28_use_list_keeps_a_group_the_main_conversation_already_has(imported: Core) -> None:
    core = imported
    act(core, "list_add", id=FREE)
    act(core, "pool_create", name="mine")
    act(core, "bind", consumer="main", pool="mine")
    assert _review(core, "use_list", args="{}")["undo"] == [
        {"action": "pool_remove", "args": {"pool": "mine", "id": FREE}}
    ]
    act(core, "use_list")
    assert act(core, "resolve", consumer="main")["pool"] == "mine"


def test_w28_use_list_needs_a_list(imported: Core) -> None:
    with pytest.raises(SignalboxError, match="list"):
        act(imported, "use_list")
