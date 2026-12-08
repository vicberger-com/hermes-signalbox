"""Task 7: the Models area page in ``dashboard/dist/index.js``.

Static checks read the marked section of the file (``// --- models area ---`` to ``// --- end models area ---``):
no command text in anything the page can show, the five tab labels, the ``#models`` address, and the four
change sets written in the JS as JSON literals (``/* case: <name> */``) against ``models_changes``. Where Node
is available the same file is also run (``tests/fixtures/dashboard_harness.js``): the JS change functions must
build those lists, and the rendered area must show names as text and carry a word on every light.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

import pytest
from sy_dashboard import INDEX, loaded, render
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
    "set_spending": (models_changes.set_spending, (500, "free", False), "setSpending", [500, "free", False]),
    "replace_and_remove": (
        models_changes.replace_and_remove,
        ("a/old", ["primary", "subagent:coding"], {"primary": "b/n", "subagent:coding": "c/n"}),
        "replaceAndRemove", ["a/old", ["primary", "subagent:coding"], {"primary": "b/n", "subagent:coding": "c/n"}],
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
            assert code[i] not in "'`", f"only double-quoted strings in the models area: {code[i - 40 : i + 40]!r}"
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
            assert "h(" not in line, f"a payload line builds an element: {line.strip()}"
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


# --- static: the marked section ------------------------------------------------------------------------------


def test_the_marked_section_exists_and_holds_the_components() -> None:
    section = _section()
    for name in ("ModelsArea", "StatusStrip", "ModelsTab", "SubagentsTab", "RulesTab", "HistoryTab", "SettingsTab"):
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


# --- run under Node -------------------------------------------------------------------------------------------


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
    assert out[4] == {"value": models_changes.add_subagent("coding", "Writes code", QWEN, {"role-coding"})}
    assert out[5] == {"value": models_changes.set_spending(500, "ask", True)}
    assert out[6] == {"error": "A subagent name uses lower-case letters, digits, - and _."}
    assert out[7] == {"error": "Choose a replacement for the Coding subagent."}
    assert out[8] == {"error": "Choose a different model."}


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
        "strip": {"primary": FLASH, "current": FREE, "code": "quota", "since": "", "until": "2026-12-07T13:00:00Z"},
        "spend": {"cents_today": 120, "cents_per_day": 500, "after": "free", "reached": False, "unpriced": 0},
        "quotas": {"quotas": [{"scope": FLASH, "percent": 100}]},
        "roles": {"roles": [{"name": "coding", "description": "Writes code"}]},
        "running": {"runs": [{"role": "coding", "target": FREE, "started_at": "2026-12-07T11:26:00Z"}]},
        "pools": {"pools": [{"name": "role-coding", "consumers": ["subagent:coding"], "models": [{"id": FLASH}]}]},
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
    tabs = [n for n in _all(tree, lambda n: n["props"].get("role") == "tab")]
    assert [_text(t) for t in tabs] == list(TABS)
    assert tabs[0]["props"]["aria-selected"] == "true"
    strip = _by(tree, "models-strip")
    assert "quota used up" in _text(strip)
    assert [_text(b) for b in _all(strip, lambda n: n["type"] == "button" and "strip-" in str(n["props"].get("data-sy")))] == [
        "Back now", "Keep"]  # fmt: skip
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
    assert {"quota used up", "off"} <= words


def test_make_primary_checks_the_change() -> None:
    out = render(view="ModelsArea", state=["models", loaded(_area())], clicks=[{"target": "primary-" + FREE}])
    [click] = out["clicks"]
    url, options = click["fetches"][0]
    assert url.endswith("/change/check")
    body = json.loads(options["body"])
    assert body == {"op": "module action", "args": {"id": "router", "action": "primary_set", "args": {"id": FREE}}}


def test_each_tab_renders_without_command_text() -> None:
    area = _area()
    hist = models_history(history={"switches": []}, changes={"changes": []}, period="24h", now=NOW)
    for tab, extra in (("subagents", []), ("rules", []), ("history", [None, loaded(hist)]), ("settings", [])):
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
