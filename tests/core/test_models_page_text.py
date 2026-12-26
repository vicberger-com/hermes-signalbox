"""Task 7: the Models area page in ``dashboard/dist/index.js``.

Static checks read the marked section of the file (``// --- models area ---`` to
``// --- end models area ---``): no command text in anything the page can show, the five tab labels, the
``#models`` address, and the four change sets written in the JS as JSON literals (``/* case: <name> */``)
against ``models_changes``. Where Node is available the same file is also run
(``tests/fixtures/dashboard_harness.js``): the JS change functions must build those lists, the rendered area
must show names as text and carry a word on every light, and each control must send the right change set.
"""

from __future__ import annotations

import ast
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sy_dashboard import BASE, INDEX, loaded, render
from sy_dashboard import by_marker as _by
from sy_dashboard import find_all as _all
from sy_dashboard import text_of as _text

from hermes_signalbox.hermes import models_changes
from hermes_signalbox.hermes.models_view import models_area, models_history

START, END = "// --- models area ---", "// --- end models area ---"
TABS = ("Models", "Subagents", "When to switch", "History", "Settings")
DEEP = "Hermes decides when to hand research off; Signalbox will decide from a later release."
SETTINGS = "Instances and projects arrive in the next release."
QWEN = "openrouter/qwen/qwen3-coder:free"

# The inputs of tests/core/test_models_changes.py, for each case: (Python function, its arguments, the JS
# function's name, the same arguments as JSON).
CASES: dict[str, tuple[Any, tuple[Any, ...], str, list[Any]]] = {
    "add_subagent": (
        models_changes.add_subagent, ("coding", "Writes code", QWEN, set()),
        "addSubagent", ["coding", "Writes code", QWEN, []],
    ),
    "change_subagent_model": (
        models_changes.change_subagent_model, ("coding", "a/old", "b/new"),
        "changeSubagentModel", ["coding", "a/old", "b/new"],
    ),
    "make_primary": (models_changes.make_primary, (QWEN,), "makePrimary", [QWEN]),
    "set_spending": (models_changes.set_spending, (500, "free", False), "setSpending", [500, "free", False]),
    "replace_and_remove": (
        models_changes.replace_and_remove,
        ("a/old", ["primary", "subagent:coding"], {"primary": "b/n", "subagent:coding": "c/n"}),
        "replaceAndRemove",
        ["a/old", ["primary", "subagent:coding"], {"primary": "b/n", "subagent:coding": "c/n"}],
    ),
}  # fmt: skip


def _source() -> str:
    return INDEX.read_text("utf-8")


def _section() -> str:
    js = _source()
    assert js.count(START) == 1 and js.count(END) == 1, "the models area markers must appear once each"
    start, end = js.index(START), js.index(END)
    assert start < end
    return js[start + len(START) : end]


def _cases(section: str) -> dict[str, tuple[Any, tuple[int, int]]]:
    """Each ``/* case: <name> */`` tag with the JSON value that follows it and the span both take up."""
    found: dict[str, tuple[Any, tuple[int, int]]] = {}
    decoder = json.JSONDecoder()
    for tag in re.finditer(r"/\* case: ([a-z_]+) \*/\s*", section):
        value, end = decoder.raw_decode(section, tag.end())
        assert tag.group(1) not in found, tag.group(1)
        found[tag.group(1)] = (value, (tag.start(), end))
    return found


def _literals(code: str) -> list[str]:
    """The double-quoted string literals of ``code``, decoded, skipping comments. The page is written in ES5
    with double quotes only (checked below), and its regular expressions hold no quote and no ``//``."""
    out: list[str] = []
    i, n = 0, len(code)
    while i < n:
        two = code[i : i + 2]
        if two == "//":
            i = code.find("\n", i)
            i = n if i < 0 else i
        elif two == "/*":
            i = code.index("*/", i + 2) + 2
        elif code[i] == '"':
            j = i + 1
            while code[j] != '"':
                j += 2 if code[j] == "\\" else 1
            out.append(json.loads(code[i : j + 1]))
            i = j + 1
        else:
            assert code[i] not in "'`", (
                f"only double-quoted strings in the models area: {code[i - 40 : i + 40]!r}"
            )
            i += 1
    return out


def _visible(section: str) -> str:
    """Every string the page could show, joined. Two kinds of literal are payload, never shown, and are left
    out: the ``/* case */`` JSON (the reference change lists, compared below) and lines ending in
    ``// payload``, which hold only the names the change path takes (ops, action names and the paid-models
    capability id). Those lines are checked to build no element, so tagging cannot hide visible text."""
    cut = section
    for _, (_, (a, b)) in sorted(_cases(section).items(), key=lambda kv: -kv[1][1][0]):
        cut = cut[:a] + cut[b:]
    kept = []
    for line in cut.splitlines():
        if line.rstrip().endswith("// payload"):
            assert not re.search(r"\bh\(", line), f"a payload line builds an element: {line.strip()}"
            continue
        kept.append(line)
    return "\n".join(_literals("\n".join(kept)))


def _assert_plain(text: str) -> None:
    # As Task 5's no-command test: action names as whole words (a plain "pin" would hit "spinning"),
    # everything else as a case-sensitive substring ("Signalbox isn't reachable" is required wording).
    for word in ("pin", "budget", "rule_add"):
        assert not re.search(rf"\b{word}\b", text, re.IGNORECASE), word
    for part in ("hermes ", "signalbox ", "/signalbox", "--", "llm.paid", "llm.free", "[api]"):
        assert part not in text, part


# --- static: the marked section ------------------------------------------------------------


def test_the_marked_section_exists_and_holds_the_components() -> None:
    section = _section()
    for name in (
        "ModelsArea",
        "StatusStrip",
        "ModelsTab",
        "SubagentsTab",
        "RulesTab",
        "HistoryTab",
        "SettingsTab",
    ):
        assert re.search(rf"function {name}\(", section), name


def test_no_command_text_in_anything_the_area_can_show() -> None:
    text = _visible(_section())
    assert "Make primary" in text  # the scan sees the page's own words
    _assert_plain(text)


def test_the_scan_catches_command_text() -> None:
    with pytest.raises(AssertionError):
        _assert_plain(_visible('h("p", null, "Run hermes signalbox to fix it")'))
    with pytest.raises(AssertionError):
        _assert_plain(_visible('h("p", null, "Set a daily budget")'))
    assert _visible('var X = "llm.paid"; // payload') == ""


def test_the_five_tabs_and_the_fixed_sentences() -> None:
    texts = set(_literals(_section()))
    for label in TABS:
        assert label in texts, label
    assert DEEP in texts and SETTINGS in texts
    assert "The list holds 20 models; remove one first." in texts


def test_from_address_maps_models() -> None:
    body = re.search(r"function fromAddress\(\) \{(.*?)\n  \}", _source(), re.DOTALL)
    assert body, "fromAddress not found"
    assert re.search(r'hash === "#models"\) return \{ view: "models"', body.group(1))
    assert '["models", "Models", ModelsArea]' in _source()


@pytest.mark.parametrize("name", list(CASES))
def test_the_js_change_lists_equal_models_changes(name: str) -> None:
    found = _cases(_section())
    assert set(found) == set(CASES)
    fn, args, _, _ = CASES[name]
    assert found[name][0] == fn(*args)


# --- run under Node ------------------------------------------------------------


def test_the_js_change_functions_build_the_same_lists() -> None:
    calls = [[js, list(args)] for _, (_, _, js, args) in CASES.items()]
    calls.append(["addSubagent", ["coding", "Writes code", QWEN, ["role-coding"]]])
    calls.append(["setSpending", [500, "ask", True]])
    calls.append(["addSubagent", ["Coding", "x", QWEN, []]])
    calls.append(["replaceAndRemove", ["a/old", ["subagent:coding"], {}]])
    calls.append(["changeSubagentModel", ["coding", "a/old", "a/old"]])
    out = render(view="Modules", state=[], calls=calls)["results"]
    for (name, (fn, args, _, _)), got in zip(CASES.items(), out, strict=False):
        assert got == {"value": fn(*args)}, name
    assert out[5] == {"value": models_changes.add_subagent("coding", "Writes code", QWEN, {"role-coding"})}
    assert out[6] == {"value": models_changes.set_spending(500, "ask", True)}
    assert out[7] == {"error": "A subagent name uses lower-case letters, digits, - and _."}
    assert out[8] == {"error": "Choose a replacement for the Coding subagent."}
    assert out[9] == {"error": "Choose a different model."}


def test_w15_a_quota_of_one_reads_in_the_singular() -> None:
    calls = [["quotaText", [1, "requests", "day"]], ["quotaText", [5, "requests", "month"]],
             ["quotaText", [1, "tokens", "day"]], ["quotaText", [2.5, "cost_usd", "day"]]]  # fmt: skip
    out = render(view="Modules", state=[], calls=calls)["results"]
    assert [r["value"] for r in out] == [
        "1 request a day",
        "5 requests a month",
        "1 token a day",
        "$2.50 a day",
    ]


NOW = datetime(2026, 12, 7, 11, 30, tzinfo=UTC)
HOSTILE = "<img src=x onerror=alert(1)> hermes x"
FLASH, FREE, SONNET = "google/gemini-2.5-flash", "google/gemma:free", "anthropic/claude-sonnet-4-5"


def _area(**over: Any) -> dict[str, Any]:
    def model(rid: str, name: str, provider: str, kind: str, **more: Any) -> dict[str, Any]:
        return {"id": rid, "provider": provider, "name": name, "good_at": "general", "cost_kind": kind,
                "state": "auto", "stale": False, "price": None, "limits": {}, **more}  # fmt: skip

    listed = {"models": [model(FLASH, HOSTILE, "google", "free"), model(FREE, "Gemma", "google", "free"),
                         model(SONNET, "Claude Sonnet 4.5", "anthropic", "subscribed", state="disabled")],
              "count": 3, "max": 20}  # fmt: skip
    args: dict[str, Any] = {
        "listed": listed,
        "strip": {"primary": FLASH, "current": FREE, "code": "quota", "since": "",
                  "until": "2026-12-07T13:00:00Z"},
        "spend": {"cents_today": 120, "cents_per_day": 500, "after": "free", "reached": False, "unpriced": 0},
        "quotas": {"quotas": [{"scope": FLASH, "percent": 100}]},
        "roles": {"roles": [{"name": "coding", "description": "Writes code"}]},
        "running": {"runs": [{"role": "coding", "target": FREE, "started_at": "2026-12-07T11:26:00Z"}]},
        "pools": {"pools": [{"name": "role-coding", "consumers": ["subagent:coding"],
                             "models": [{"id": FLASH}]}]},
        "now": NOW,
        "router": {"switches": {"quota": True, "failure": True}, "cooldown_seconds": 60, "rules": [],
                   "paid_requests_per_day": 0},
        "paid_granted": False,
    }  # fmt: skip
    args.update(over)
    return models_area(**args)


def _plain_rendered(tree: Any) -> None:
    text = _text(tree).replace(HOSTILE, "").replace("Claude Sonnet 4.5", "").replace("Gemma", "")
    _assert_plain(text)


def test_the_area_renders_the_strip_then_five_tabs_models_first() -> None:
    area = _area()
    out = render(view="ModelsArea", state=["models", loaded(area)])
    tree = out["tree"]
    tabs = _all(tree, lambda n: n["props"].get("role") == "tab")
    assert [_text(t) for t in tabs] == list(TABS)
    assert tabs[0]["props"]["aria-selected"] == "true"
    strip = _by(tree, "models-strip")
    assert "quota used up" in _text(strip)
    buttons = _all(strip, lambda n: n["type"] == "button")
    assert [_text(b) for b in buttons] == [
        "Back now",
        "Keep",
        "Seen",
    ]  # Seen: the change is marked until looked at
    assert _by(strip, "strip-new") and "sy-strip-new" in strip["props"]["className"]
    line = _by(tree, "strip-subagent-0")
    assert "Coding subagent working on" in _text(line) and not _all(line, lambda n: n["type"] == "button")
    _plain_rendered(tree)


def test_a_hostile_name_is_a_text_node_and_every_light_has_its_word() -> None:
    tree = render(view="ModelsArea", state=["models", loaded(_area())])["tree"]
    assert HOSTILE in _text(tree)
    assert not _all(tree, lambda n: n["type"] == "img" or "dangerouslySetInnerHTML" in n["props"])
    lights = _all(tree, lambda n: "sy-light" in str(n["props"].get("className", "")).split())
    assert lights and all(_text(x).strip() for x in lights)
    words = {_text(x).strip() for x in lights}
    assert {"working", "off", "switched"} <= words and any(w.startswith("retry in ") for w in words)


def test_make_primary_checks_the_change() -> None:
    out = render(view="ModelsArea", state=["models", loaded(_area())], clicks=[{"target": "primary-" + FREE}])
    [click] = out["clicks"]
    url, options = click["fetches"][0]
    assert url.endswith("/change/check")
    body = json.loads(options["body"])
    # W-28: the list is handed to the router first, then the primary is set; checks run in that order
    assert body == {"op": "module action", "args": {"id": "resources", "action": "use_list", "args": {}}}


def test_each_tab_renders_without_command_text() -> None:
    area = _area()
    hist = models_history(history={"switches": []}, changes={"changes": []}, period="24h", now=NOW)
    # ModelsArea's hooks: tab, the /models load, the change set, the strip state seen; then the tab's own
    for tab, extra in (
        ("subagents", []),
        ("rules", []),
        ("history", [None, "", "24h", loaded(hist)]),
        ("settings", []),
    ):
        tree = render(view="ModelsArea", state=[tab, loaded(area), *extra])["tree"]
        _plain_rendered(tree)
        if tab == "settings":
            assert SETTINGS in _text(tree)
        if tab == "rules":
            assert DEEP in _text(tree)
    off = render(view="ModelsArea", state=["models", loaded(models_area(
        listed=Exception(), strip=Exception(), spend=Exception(), quotas=Exception(), roles=Exception(),
        running=Exception(), pools=Exception(), now=NOW))])["tree"]  # fmt: skip
    assert "Signalbox isn't reachable right now" in _text(off)
    _plain_rendered(off)


def test_the_page_opens_the_models_area_from_its_address() -> None:
    out = render(view="Page", state=[], location={"hash": "#models"})
    assert out["address"] == {"view": "models", "module": None}


# --- what the controls send ------------------------------------------------------------
# State order for the stand-in React: ModelsArea (tab, the /models load, the change set, the strip state
# seen), then the open tab's own hooks: ModelsTab (open menu, drafts, removal question, adding), QuotaForm in
# an open menu, AddModel (query, results, chosen row, form, error); RulesTab (editor, typed values, Add a rule
# menu, note, quota form); HistoryTab (period, the history load, undo question, message).


def _sent(click: dict[str, Any]) -> list[tuple[str, Any]]:
    return [
        (url.removeprefix("/api/plugins/signalbox"), json.loads(o["body"]) if o and o.get("body") else None)
        for url, o in click["fetches"]
    ]


def _act(module: str, action: str, **args: Any) -> dict[str, Any]:
    return {"op": "module action", "args": {"id": module, "action": action, "args": args}}


ROW = {"id": "x/y", "name": "Y", "provider": "x", "cost_class": "free", "priced": True, "context": 1000}


def test_adding_a_model_as_paid_asks_for_its_price_first() -> None:
    head = ["models", loaded(_area()), None, "", None, {}, None, True, "", None, ROW]
    asked = render(
        view="ModelsArea", state=[*head, {"cost_kind": "paid"}, ""], clicks=[{"target": "add-submit"}]
    )
    assert "doesn't know this model's price" in _text(_by(asked["tree"], "add-price-note"))
    [click] = asked["clicks"]
    assert click["fetches"] == [] and "Enter its price" in json.dumps(click["sets"])
    priced = {"cost_kind": "paid", "price_input": "1.5", "price_output": "2"}
    out = render(view="ModelsArea", state=[*head, priced, ""], clicks=[{"target": "add-submit"}])
    want = _act("resources", "list_add", id="x/y", cost_kind="paid", price_input="1.5", price_output="2")
    assert _sent(out["clicks"][0]) == [("/change/check", want)]
    free = render(view="ModelsArea", state=[*head, {}, ""], clicks=[{"target": "add-submit"}])
    assert _sent(free["clicks"][0]) == [("/change/check", _act("resources", "list_add", id="x/y"))]


def test_w6_an_empty_catalogue_names_the_provider_and_offers_to_load_it() -> None:
    def picker(found: dict[str, Any], **kw: Any) -> dict[str, Any]:
        state = ["models", loaded(_area()), None, "", None, {}, None, True, "", found, None, {}, ""]
        return render(view="ModelsArea", state=state, **kw)

    nothing = {"rows": [], "offset": 0, "more": False, "providers": ["nous"], "unloaded": ["nous"]}
    out = picker(nothing, clicks=[{"target": "catalog-load-nous"}])
    text = _text(out["tree"])
    assert "Signalbox has no models for nous yet." in text and "No models match." not in text
    assert "the provider your conversation uses (nous)" in text
    assert _sent(out["clicks"][0]) == [
        ("/change/check", _act("resources", "import_provider", provider="nous"))
    ]
    unseen = picker({"rows": [], "offset": 0, "more": False, "providers": [], "unloaded": []})
    assert "Send one chat message first" in _text(unseen["tree"])
    searched = picker({"rows": [], "offset": 0, "more": False, "providers": ["openrouter"], "unloaded": []})
    assert "No models match." in _text(searched["tree"])


def test_a_full_list_refuses_the_21st_in_its_words() -> None:
    area = _area()
    area["models"] = [dict(area["models"][1], id=f"g/m{i}", name=f"M{i}") for i in range(20)]
    tree = render(view="ModelsArea", state=["models", loaded(area), None, "", None, {}, None, True])["tree"]
    assert _text(_by(tree, "models-full")) == "The list holds 20 models; remove one first."
    assert _text(_by(tree, "models-count")) == "20 of 20"


def test_removing_a_model_in_use_replaces_each_use_in_the_same_set() -> None:
    state = ["models", loaded(_area()), None, "", FLASH]
    tree = render(view="ModelsArea", state=state)["tree"]
    assert _text(_by(tree, "uses-" + FLASH)).startswith(
        HOSTILE + " is your primary and the Coding subagent's model."
    )
    none = render(view="ModelsArea", state=[*state, {}], clicks=[{"target": "remove-" + FLASH}])["clicks"][0]
    assert none["fetches"] == [] and "Choose a replacement for your primary model." in json.dumps(
        none["sets"]
    )
    drafts = {FLASH: {"replace": {"primary": FREE, "subagent:coding": FREE}}}
    out = render(view="ModelsArea", state=[*state, drafts], clicks=[{"target": "remove-" + FLASH}])
    steps = models_changes.replace_and_remove(FLASH, ["primary", "subagent:coding"], drafts[FLASH]["replace"])
    assert _sent(out["clicks"][0]) == [("/change/check", s) for s in steps]


def test_back_now_and_keep_act_on_the_main_line() -> None:
    out = render(view="ModelsArea", state=["models", loaded(_area())],
                 clicks=[{"target": "strip-back_now"}, {"target": "strip-keep"}])  # fmt: skip
    back, keep = out["clicks"]
    assert _sent(back) == [("/change/check", _act("router", "back"))]
    assert _sent(keep) == [("/change/check", _act("router", "keep", id=FREE))]


def test_a_set_is_applied_in_order_and_later_steps_are_checked_again() -> None:
    built = models_changes.add_subagent("coding", "Writes code", FREE, set())
    steps = [{"key": str(i), "op": s["op"], "args": s["args"], "label": "x"} for i, s in enumerate(built)]
    items = [
        dict(s, check={"check_id": f"{i:016x}", "next": "apply", "findings": []}) for i, s in enumerate(steps)
    ]
    flow = {
        "title": "Add",
        "steps": steps,
        "items": items,
        "error": "",
        "done": None,
        "why": "",
        "busy": False,
    }
    out = render(
        view="ModelsArea", state=["models", loaded(_area()), flow], clicks=[{"target": "models-apply"}]
    )
    sent = _sent(out["clicks"][0])
    assert sent[0] == ("/change/apply", {"check_id": "0" * 16})
    assert [u for u, _ in sent] == ["/change/apply"] + ["/change/check", "/change/apply"] * 3
    assert [b for u, b in sent if u == "/change/check"] == [
        {"op": s["op"], "args": s["args"]} for s in steps[1:]
    ]


def test_the_spending_rule_grants_paid_use_inside_the_same_change() -> None:
    state = ["rules", loaded(_area()), None, "", "amount", {"amount": "1", "after": "free"}]
    out = render(view="ModelsArea", state=state, clicks=[{"target": "edit-amount-save"}])
    assert _sent(out["clicks"][0]) == [
        ("/change/check", s) for s in models_changes.set_spending(100, "free", False)
    ]
    granted = _area(paid_granted=True)
    state = ["rules", loaded(granted), None, "", "amount", {"amount": "2.50", "after": "ask"}]
    out = render(view="ModelsArea", state=state, clicks=[{"target": "edit-amount-save"}])
    assert _sent(out["clicks"][0]) == [
        ("/change/check", s) for s in models_changes.set_spending(250, "ask", True)
    ]


def test_history_undo_asks_then_undoes() -> None:
    hist = models_history(history={"switches": []}, changes={"changes": [{
        "id": "c" * 16, "at": NOW.timestamp() - 60, "op": "module action", "module": "router",
        "summary": f"Make {FLASH} the primary model.", "can_undo": True, "undone": False}]},
        period="24h", now=NOW, listed=None)  # fmt: skip
    state = ["history", loaded(_area()), None, "", "24h", loaded(hist)]
    tree = render(view="ModelsArea", state=state)["tree"]
    assert _text(_by(tree, "history-undo-0")) == "Undo"
    ask = {"id": "c" * 16, "title": "Undo", "label": "Undo", "text": "x"}
    out = render(view="ModelsArea", state=[*state, ask], clicks=[{"target": "confirm-yes"}])
    assert _sent(out["clicks"][0]) == [("/change/undo/" + "c" * 16, {})]


def test_the_models_tab_of_the_page_writes_its_address() -> None:
    out = render(
        view="Page", state=["modules", 0, {"loading": False, "at": None}], clicks=[{"target": "tab-models"}]
    )
    assert out["clicks"][0]["addresses"][-1][1] == "/signalbox?profile=default#models"


# --- fix round 1: consent on re-check, plain check messages, apply guards ---------------------------------

CHECK, APPLY = f"{BASE}/change/check", f"{BASE}/change/apply"


def _check(cid: str, nxt: str = "apply", *found: tuple[str, str, str]) -> dict[str, Any]:
    return {
        "check_id": cid * 16,
        "next": nxt,
        "findings": [{"severity": s, "code": c, "message": m, "fix": ""} for s, c, m in found],
    }


def _flow(*checks: dict[str, Any], **more: Any) -> dict[str, Any]:
    built = models_changes.add_subagent("coding", "Writes code", FREE, set())
    steps = [
        {"key": str(i), "op": s["op"], "args": s["args"], "label": f"step {i}"} for i, s in enumerate(built)
    ]
    steps = steps[: len(checks)]
    items = [dict(s, check=c) for s, c in zip(steps, checks, strict=True)]
    flow = {
        "title": "Add",
        "steps": steps,
        "items": items,
        "error": "",
        "done": None,
        "why": "",
        "busy": False,
    }
    flow.update(more)
    return flow


def _flows(click: dict[str, Any]) -> list[Any]:
    """Every value the change set (ModelsArea's third state) was set to."""
    return [v for i, v in click["sets"] if i == 2]


HIGH = ("high", "check_failed", "x")


def test_a_recheck_that_finds_more_than_was_seen_stops_and_asks_again() -> None:
    # The reason was given for step 0's finding; step 1 was seen with nothing to note. Its fresh check now
    # needs a reason of its own, so it is not applied with the old one (ADR-0019: consent to what was seen).
    fresh = _check("2", "apply anyway", ("high", "needed_by", "Another part needs this running."))
    flow = _flow(_check("0", "apply anyway", HIGH), _check("1"), why="a good reason")
    out = render(
        view="ModelsArea",
        state=["models", loaded(_area()), flow],
        clicks=[{"target": "models-apply"}],
        replies={CHECK: fresh, APPLY: {"change": {"id": "a1", "can_undo": True}}},
    )
    click = out["clicks"][0]
    assert _sent(click) == [
        ("/change/apply", {"check_id": "0" * 16, "apply_anyway": True, "reason": "a good reason"}),
        ("/change/check", {"op": flow["steps"][1]["op"], "args": flow["steps"][1]["args"]}),
    ]
    after = _flows(click)[-1]
    assert after["from"] == 1 and after["items"][1]["check"] == fresh and after["why"] == ""
    assert after["applied"] == [{"id": "a1", "can_undo": True}] and after["done"] is None
    # the panel shows the fresh finding in its words, the applied step with Undo, and asks for a new reason
    tree = render(view="ModelsArea", state=["models", loaded(_area()), after])["tree"]
    panel = _by(tree, "models-change")
    text = _text(panel)
    assert "Needs your reason" in text and "step 1" in text
    assert _by(panel, "models-recheck-note") and _text(_by(panel, "models-undo-0")) == "Undo"
    assert _by(panel, "models-reason")["props"]["value"] == ""
    assert _text(_by(panel, "models-apply")) == "Apply anyway"
    assert _by(panel, "models-apply")["props"]["aria-disabled"] == "true"
    _plain_rendered(tree)


def test_a_recheck_that_turns_critical_leaves_no_apply() -> None:
    fresh = _check("2", "none", ("critical", "policy_denied", "no"))
    flow = _flow(_check("0"), _check("1", "apply", ("warning", "pool_empty", "Pool role-coding is empty")))
    out = render(
        view="ModelsArea",
        state=["models", loaded(_area()), flow],
        clicks=[{"target": "models-apply"}],
        replies={CHECK: fresh, APPLY: {"change": {"id": "a1"}}},
    )
    after = _flows(out["clicks"][0])[-1]
    assert [u for u, _ in _sent(out["clicks"][0])] == ["/change/apply", "/change/check"]
    tree = render(view="ModelsArea", state=["models", loaded(_area()), after])["tree"]
    assert not _all(tree, lambda n: n["props"].get("data-sy") == "models-apply")
    assert "Stops this change" in _text(_by(tree, "models-change"))


def test_a_recheck_at_or_below_what_was_seen_applies_within_the_consent() -> None:
    # bind's pool_empty warning goes away once pool_add has run: lower than seen, applied as before
    lower = render(
        view="ModelsArea",
        clicks=[{"target": "models-apply"}],
        state=[
            "models",
            loaded(_area()),
            _flow(_check("0"), _check("1", "apply", ("warning", "pool_empty", "e"))),
        ],
        replies={CHECK: _check("2"), APPLY: {"change": {"id": "a"}}},
    )
    assert _sent(lower["clicks"][0])[-1] == ("/change/apply", {"check_id": "2" * 16})
    assert _flows(lower["clicks"][0])[-1]["done"] == [{"id": "a"}, {"id": "a"}]
    # the same high finding the person saw and gave the reason for: applied with that reason
    same = render(
        view="ModelsArea",
        clicks=[{"target": "models-apply"}],
        state=[
            "models",
            loaded(_area()),
            _flow(_check("0"), _check("1", "apply anyway", HIGH), why="known risk"),
        ],
        replies={CHECK: _check("2", "apply anyway", HIGH), APPLY: {"change": {"id": "a"}}},
    )
    assert _sent(same["clicks"][0])[-1] == (
        "/change/apply",
        {"check_id": "2" * 16, "apply_anyway": True, "reason": "known risk"},
    )


def test_apply_after_a_stop_goes_on_from_the_step_that_stopped() -> None:
    flow = _flow(
        _check("0"),
        _check("2", "apply", ("warning", "pool_empty", "e")),
        **{"from": 1, "applied": [{"id": "a1", "can_undo": True}]},
    )
    out = render(
        view="ModelsArea",
        state=["models", loaded(_area()), flow],
        clicks=[{"target": "models-apply"}],
        replies={APPLY: {"change": {"id": "a2"}}},
    )
    assert _sent(out["clicks"][0]) == [("/change/apply", {"check_id": "2" * 16})]
    done = _flows(out["clicks"][0])[-1]["done"]
    assert [d["id"] for d in done] == ["a1", "a2"]


def test_a_double_click_on_apply_sends_one_request() -> None:
    out = render(
        view="ModelsArea",
        state=["models", loaded(_area()), _flow(_check("0"))],
        clicks=[{"target": "models-apply", "repeat": 2}],
        replies={APPLY: {"change": {"id": "a"}}},
    )
    assert _sent(out["clicks"][0]) == [("/change/apply", {"check_id": "0" * 16})]


def test_a_check_answered_after_cancel_is_dropped() -> None:
    out = render(
        view="ModelsArea",
        state=["models", loaded(_area()), _flow(_check("0"))],
        clicks=[{"target": "primary-" + FREE}, {"target": "models-cancel"}],
        delays={CHECK: 30},
        replies={CHECK: _check("9")},
        wait=80,
    )
    assert _flows(out["clicks"][1]) == [None]
    assert [v for i, v in out["later"]["sets"] if i == 2] == []


def test_only_the_newest_change_takes_its_check() -> None:
    out = render(
        view="ModelsArea",
        state=["models", loaded(_area())],
        clicks=[{"target": "strip-back_now"}, {"target": "strip-keep"}],
        delays={CHECK: 30},
        replies={CHECK: _check("9")},
        wait=80,
    )
    taken = [v for i, v in out["later"]["sets"] if i == 2]
    assert len(taken) == 1 and taken[0]["items"][0]["args"]["action"] == "keep"


FALLBACK = "The check noted something about this step."


def test_findings_are_shown_in_the_page_words_by_code() -> None:
    flow = _flow(
        _check(
            "0",
            "apply",
            ("warning", "paid", "Paid models may now be used, up to $5.00 a day. They cost money."),
        ),
        _check("1", "apply", ("warning", "pool_empty", "Pool role-coding has no model switched on, so ...")),
        _check("2", "apply", ("info", "zzz_new", "Plain words from a check.")),
        _check("3", "apply", ("info", "zzz_new", "Add x/y to pool role-coding.")),
    )
    tree = render(view="ModelsArea", state=["models", loaded(_area()), flow])["tree"]
    text = _text(_by(tree, "models-change"))
    assert "Paid models cost money" in text and "they are allowed." in text
    assert "role-coding" not in text and "pool" not in text.lower().replace("spool", "")
    assert "Plain words from a check." in text and FALLBACK in text
    _plain_rendered(tree)


@pytest.mark.parametrize(
    ("message", "want"),
    [
        ("Add x/y to pool role-coding.", "F"),
        ("pool 'role-coding' exists", "F"),
        ("The subagent:coding consumer is bound.", "F"),
        ("openrouter/qwen/qwen3-coder:free is switched off", "F"),
        (
            "Not applied: Make a the primary model. What it changes has changed since it was checked; "
            "check it again.",
            "Something changed since this was checked. Check it again.",
        ),
        (
            "no check '0123456789abcdef' is open (each check is used once, for 15 minutes); check the change "
            "again",
            "This check has run out. Check the change again.",
        ),
        ("It can't be used right now.", "It can't be used right now."),
    ],
)
def test_core_text_with_internal_names_falls_back(message: str, want: str) -> None:
    [got] = render(view="Modules", state=[], calls=[["plainText", [message, "F"]]])["results"]
    assert got == {"value": want}


def test_every_known_finding_code_has_page_words() -> None:
    codes = [
        "paid",
        "paid_inactive",
        "limit_removed",
        "cooldown_cleared",
        "pool_empty",
        "switched_off",
        "unbound",
        "in_use",
        "relabel_paid",
        "no_undo",
        "check_failed",
        "unchecked",
        "not_requested",
        "policy_denied",
        "allows",
        "any_program",
        "needed_by",
        "needs",
        "restarts",
        "next_start",
        "sensitive",
        "cannot_work",
        "stops",
        "start_effect",
        "stop_effect",
        "removed",
        "removed_kept",
    ]
    calls = [
        ["findingText", [{"code": c, "severity": "info", "message": "pool x", "fix": ""}]] for c in codes
    ]
    out = render(view="Modules", state=[], calls=calls)["results"]
    for code, got in zip(codes, out, strict=True):
        assert got["value"] and got["value"] != FALLBACK, code
        _assert_plain(got["value"])


def _emitted_finding_codes() -> set[str]:
    """Every code written as a literal in a ``_finding(severity, code, ...)`` call in the package."""
    codes = set()
    for path in (Path(__file__).parents[2] / "src" / "hermes_signalbox").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or len(node.args) < 2:
                continue
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            code = node.args[1]
            if name == "_finding" and isinstance(code, ast.Constant):
                codes.add(str(code.value))
    return codes


def test_w24_every_emitted_finding_code_has_page_words() -> None:
    codes = sorted(_emitted_finding_codes())
    assert "model_unpriced" in codes  # the scan sees the router's codes
    message = "Your conversation's model z-ai/glm-5.3 has no known price."  # a raw id: never shown
    calls = [["findingText", [{"code": c, "severity": "warning", "message": message}]] for c in codes]
    out = render(view="Modules", state=[], calls=calls)["results"]
    missing = [c for c, got in zip(codes, out, strict=True) if got["value"] == FALLBACK]
    assert missing == []
    for got in out:
        _assert_plain(got["value"])


def _pooled(**pools: list[str]) -> dict[str, Any]:
    roles = {"roles": [{"name": "coding", "description": "Writes code"}]}
    listed = [
        {
            "name": f"role-{n}",
            "consumers": [f"subagent:{n}"] if n == "coding" else [],
            "models": [{"id": m} for m in ids],
        }
        for n, ids in pools.items()
    ]
    return _area(roles=roles, running={"runs": []}, pools={"pools": listed})


def test_add_a_subagent_uses_the_pools_that_exist() -> None:
    area = _pooled(coding=[], review=[])
    assert area["pool_names"] == ["role-coding", "role-review"]
    form = {"name": "review", "purpose": "Reviews code", "model": FREE}
    out = render(
        view="ModelsArea",
        state=["subagents", loaded(area), None, "", None, "", form, ""],
        clicks=[{"target": "subagent-submit"}],
    )
    want = models_changes.add_subagent("review", "Reviews code", FREE, {"role-coding", "role-review"})
    assert _sent(out["clicks"][0]) == [("/change/check", s) for s in want]
    # the Coding subagent has a pool but no model: Change gives it one without creating the pool again
    out = render(
        view="ModelsArea",
        state=["subagents", loaded(area), None, "", "coding", FREE],
        clicks=[{"target": "change-apply-coding"}],
    )
    want = models_changes.add_subagent("coding", "Writes code", FREE, {"role-coding"})[:-1]
    assert _sent(out["clicks"][0]) == [("/change/check", s) for s in want]


def test_subagents_cannot_be_changed_when_the_pools_are_not_known() -> None:
    area = _area(pools=Exception())
    tree = render(view="ModelsArea", state=["subagents", loaded(area)])["tree"]
    assert not _all(
        tree, lambda n: str(n["props"].get("data-sy", "")).startswith(("change-", "subagent-submit"))
    )
    assert _by(tree, "subagents-unknown")
    _plain_rendered(tree)


# --- security review M-2: the first limit is set with one Apply, the limit before the grant ----------------


def test_the_first_limit_applies_with_one_apply_and_no_grant_without_a_limit() -> None:
    # What the core and the router answer: the limit's check without the grant is info ("nothing is paid for
    # yet"); the grant's check is a warning before and after the limit is set. The re-check of the second step
    # is the grant's, so it is no more serious than what the person saw, and the set goes through at once.
    paid = ("warning", "paid", "Paid models cost money.")
    allows = ("info", "allows", "router will be able to use paid models.")
    first = {"module action": _check("0", "apply", ("info", "paid_inactive", "x")),
             "module grant": _check("1", "apply", allows, paid)}  # fmt: skip
    built = models_changes.set_spending(100, "free", False)
    steps = [{"key": str(i), "op": s["op"], "args": s["args"], "label": "x"} for i, s in enumerate(built)]
    items = [dict(s, check=first[s["op"]]) for s in steps]
    flow = {"title": "Set", "steps": steps, "items": items, "error": "", "done": None, "why": ""}
    flow["busy"] = False
    out = render(
        view="ModelsArea",
        state=["rules", loaded(_area()), flow],
        clicks=[{"target": "models-apply"}],
        replies={CHECK: _check("2", "apply", allows, paid), APPLY: {"change": {"id": "a", "can_undo": True}}},
    )
    click = out["clicks"][0]
    assert [u for u, _ in _sent(click)] == ["/change/apply", "/change/check", "/change/apply"]
    assert _sent(click)[0] == ("/change/apply", {"check_id": "0" * 16})  # the limit goes first
    assert _flows(click)[-1]["done"] == [{"id": "a", "can_undo": True}] * 2  # both applied, one Apply


def test_the_relabel_warning_has_page_words() -> None:
    # Security review M-1: the resources check's warning for a paid model marked as not paid, in plain words
    finding = {"code": "relabel_paid", "severity": "warning", "message": "openrouter/x/y pool", "fix": ""}
    [got] = render(view="Modules", state=[], calls=[["findingText", [finding]]])["results"]
    assert got["value"] == (
        "This model costs money at its provider. Marked this way, Signalbox won't count it toward your "
        "daily limit or ask before using it."
    )
    _assert_plain(got["value"])


def test_the_spending_rule_shows_a_missing_permission_and_the_pause() -> None:
    # Security review fix round: the page's default area has a $5 limit and no llm.paid grant
    tree = render(view="ModelsArea", state=["rules", loaded(_area())])["tree"]
    text = _text(tree)
    assert "Paid models are not allowed yet. Apply the change again to allow them within this limit." in text
    assert "Signalbox pauses your conversation instead of using a paid model." in text
    _plain_rendered(tree)
