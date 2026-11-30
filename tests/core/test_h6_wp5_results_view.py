"""H6 WP5 (V-9; ADR-0018): the module screen's Results section, run under Node with the shipped bundle: the
summary against the standard first, the standard, the period choice, the numbers and tables; choosing another
period fetches only the Results section again."""

from __future__ import annotations

from typing import Any

from sy_dashboard import BASE, loaded, render
from sy_dashboard import by_marker as _by
from sy_dashboard import markers as _markers
from sy_dashboard import text_of as _text

from hermes_signalbox.hermes import dashboard

UNTIL = 1_796_000_000
RESULTS = {
    "module": "router",
    "standard": "Every request Hermes sends is routed to a model from the registry; "
    "each one that is not says why.",
    "period": {"since": UNTIL - 7 * 86400, "until": UNTIL, "label": "last 7 days"},
    "available": True,
    "summary": "Routed 2 of 3 requests (67 %). 1 went out with the model Hermes chose.",
    "met": True,
    "measures": [{"label": "Requests seen", "value": 3}, {"label": "Routed", "value": 2}],
    "tables": [
        {"title": "Not routed, by reason", "columns": ["Reason", "Requests"], "rows": [["no candidate", 1]]},
        {"title": "Routed, by model", "columns": ["Model", "Requests"], "rows": []},
    ],
    "note": "Only the newest 1000 decisions are kept.",
}


def _screen(results: Any = RESULTS) -> dict[str, Any]:
    return dashboard.module_screen(
        "router", {"id": "router", "status": "active"}, {}, {}, {}, {}, results=results
    )


def _render(data: Any, picked: Any = None, **scenario: Any) -> dict[str, Any]:
    # ModuleScreen's hooks, in order: the screen load, pending confirmation, Start/Stop outcome, action
    # results, the last copied command, the Results section for a chosen period (H6 WP5)
    state = [loaded(data), None, None, {}, "", picked]
    return render(view="ModuleScreen", props={"id": "router"}, state=state, **scenario)


def test_h6_wp5_v_the_results_section_leads_with_the_summary_against_the_standard() -> None:
    tree = _render(_screen())["tree"]
    section = _by(tree, "section-results")
    assert _text(_by(section, "results-summary")) == (
        "Last 7 days: Routed 2 of 3 requests (67 %). 1 went out with the model Hermes chose. "
        "The standard is met."
    )
    assert _text(_by(section, "results-standard")) == "Standard: " + RESULTS["standard"]
    text = _text(section)
    assert "Requests seen" in text and "no candidate" in text
    assert "Routed, by model: none." in text
    assert _text(_by(section, "results-note")) == "Only the newest 1000 decisions are kept."
    assert "hermes signalbox module results router --period 7d" in text
    pressed = {m: _by(section, m)["props"]["aria-pressed"] for m in _markers(section, "results-period-")}
    assert pressed == {
        "results-period-24h": "false",
        "results-period-7d": "true",
        "results-period-30d": "false",
    }


def test_h6_wp5_v_choosing_a_period_fetches_only_the_results_again() -> None:
    reply = dashboard.results_view(
        "router", {**RESULTS, "period": {"since": UNTIL - 30 * 86400, "until": UNTIL}}
    )
    url = f"{BASE}/screen/router/results?period=30d"
    out = _render(_screen(), clicks=[{"target": "results-period-30d"}], replies={url: reply})
    [click] = out["clicks"]
    assert click["fetches"] == [[url, None]]
    assert click["sets"] == [[5, {"key": "30d", "loading": True}], [5, {"key": "30d", "section": reply}]]
    again = _render(_screen(), clicks=[{"target": "results-period-7d"}])
    assert again["clicks"][0]["fetches"] == []  # the period shown is not fetched again


def test_h6_wp5_v_the_chosen_period_is_shown_and_marked() -> None:
    reply = dashboard.results_view(
        "router",
        {
            **RESULTS,
            "summary": "Routed 40 of 50 requests (80 %).",
            "period": {"since": 0, "until": 86400, "label": "last 24 hours"},
        },
    )
    section = _by(_render(_screen(), {"key": "24h", "section": reply})["tree"], "section-results")
    assert _text(_by(section, "results-summary")).startswith("Last 24 hours: Routed 40 of 50")
    assert _by(section, "results-period-24h")["props"]["aria-pressed"] == "true"
    assert _by(section, "results-period-7d")["props"]["aria-pressed"] == "false"
    loading = _by(_render(_screen(), {"key": "30d", "loading": True})["tree"], "section-results")
    assert "Loading results" in _text(loading)
    failed = _by(_render(_screen(), {"key": "30d", "error": "Outcome unknown"})["tree"], "section-results")
    assert "Could not read the results: Outcome unknown" in _text(failed)


def test_h6_wp5_v_a_module_without_results_says_why_and_offers_no_period() -> None:
    off = {"module": "inbox", "standard": "", "period": RESULTS["period"], "available": False,
           "reason": "inbox does not report results yet."}  # fmt: skip
    section = _by(_render(_screen(off))["tree"], "section-results")
    assert _text(_by(section, "results-text")) == "inbox does not report results yet."
    assert _markers(section, "results-period-") == []
