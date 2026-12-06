"""H6 WP10a (ADR-0019): the module screen's change form, tested by running the real
``dashboard/dist/index.js`` under Node (``tests/fixtures/dashboard_harness.js``). The screen data comes
from the package's builder (``hermes_signalbox.hermes.dashboard.module_screen``), so data and view are
tested together.

What a person sees and what each click sends: edits only collect pending changes; Check sends each to
``change check``; Apply (or Apply anyway, with a reason) sends ``change apply`` for exactly those checks; a
critical finding leaves no Apply; each applied change has an Undo; Finish and review shows the recap.
"""

from __future__ import annotations

import json
from typing import Any

from sy_dashboard import BASE, loaded, render
from sy_dashboard import by_marker as _by
from sy_dashboard import find_all as _all
from sy_dashboard import markers as _markers
from sy_dashboard import text_of as _text

from hermes_signalbox.hermes import dashboard

SHOW = {
    "id": "knob",
    "version": "0.1.0",
    "status": "active",
    "mode": "manual",
    "error": None,
    "requested": ["fs.read", "schedule"],
    "granted": ["fs.read"],
    "missing_grants": [],
    "source": {"kind": "bundled"},
    "contributes": {"panels": []},
    "host_pid": 4242,
    "effects": {},
}
SETTINGS = {
    "module": "knob",
    "config_file": "C:/data/config.toml",
    "undeclared": [],
    "settings": [
        {
            "key": "level",
            "type": "integer",
            "value": 3,
            "default": 3,
            "source": "default",
            "meaning": "How much.",
            "range": "1 to 10",
            "minimum": 1,
            "maximum": 10,
            "sensitive": False,
        },
        {
            "key": "colour",
            "type": "string",
            "value": "red",
            "default": "red",
            "source": "default",
            "meaning": "Which colour.",
            "choices": ["red", "green"],
            "sensitive": False,
        },
        {
            "key": "loud",
            "type": "boolean",
            "value": True,
            "default": False,
            "source": "config.toml",
            "meaning": "Whether it is loud.",
            "sensitive": False,
        },
        {
            "key": "webhook",
            "type": "string",
            "value": "set",
            "default": "not set",
            "source": "config.toml",
            "meaning": "A webhook address.",
            "sensitive": True,
        },
    ],
}
ACTIONS = {
    "module": "knob",
    "declared": True,
    "actions": [
        {
            "name": "rename",
            "meaning": "Give the knob a label.",
            "changes_state": True,
            "model": False,
            "args": [{"name": "label", "type": "string", "meaning": "The label.", "required": True}],
            "command": "module action knob --action rename --arg label=LABEL",
        },
    ],
}
SCREEN = dashboard.module_screen(
    "knob", show=SHOW, settings=SETTINGS, actions=ACTIONS, health={"ok": True, "detail": ""}, panels={}
)
SET_LEVEL = {
    "op": "config set",
    "args": {"module": "knob", "key": "level", "value": "7"},
    "label": "Set level from 3 to 7",
}
GRANT = {
    "op": "module grant",
    "args": {"id": "knob", "capability": "schedule"},
    "label": "Grant Schedule jobs (schedule)",
}
NOTE = {"severity": "info", "code": "restarts", "message": "knob restarts to use the new value.", "fix": ""}
HIGH = {
    "severity": "high",
    "code": "needed_by",
    "message": "user needs knob running.",
    "fix": "Stop user first.",
}
CRIT = {"severity": "critical", "code": "sensitive", "message": "Set it by hand.", "fix": ""}


def _check(check_id: str, finding: dict[str, str], nxt: str) -> dict[str, Any]:
    return {
        "check_id": check_id,
        "summary": "A change.",
        "findings": [finding],
        "highest": finding["severity"],
        "next": nxt,
        "can_undo": True,
    }


def screen(
    edits: Any = None,
    checked: Any = None,
    reason: str = "",
    applied: Any = None,
    recap: Any = None,
    guided: bool = False,
    drafts: Any = None,
    **scenario: Any,
) -> dict[str, Any]:
    # ModuleScreen's hooks, in order: the load, Start/Stop confirmation, its outcome, action results, the last
    # copied command, the Results period; then (WP10a) pending edits, the checks, the reason, the applied
    # changes, the recap, guided mode and the action form drafts
    state = [
        loaded(SCREEN),
        None,
        None,
        {},
        "",
        None,
        edits or {},
        checked,
        reason,
        applied,
        recap,
        guided,
        drafts or {},
    ]
    return render(view="ModuleScreen", props={"id": "knob"}, state=state, **scenario)


def sent(click: dict[str, Any]) -> list[tuple[str, str, Any]]:
    return [
        (url, (opts or {}).get("method", "GET"), json.loads((opts or {}).get("body") or "null"))
        for url, opts in click["fetches"]
    ]


def test_h6_wp10_v_a_settings_permissions_and_start_mode_are_a_form() -> None:
    tree = screen()["tree"]
    form = _by(tree, "change-form")
    assert _by(form, "set-level")["props"]["type"] == "number"
    assert _by(form, "set-level")["props"]["value"] == "3"
    assert [_text(o) for o in _all(_by(form, "set-colour"), lambda n: n["type"] == "option")] == [
        "red",
        "green",
    ]
    assert _by(form, "set-loud")["props"]["value"] == "true"
    assert "set-webhook" not in _markers(form, "set-")
    assert "by hand" in _text(_by(form, "set-reason-webhook"))
    assert _by(form, "perm-fs.read")["props"]["checked"] is True
    assert _by(form, "perm-schedule")["props"]["checked"] is False
    assert _by(form, "edit-mode")["props"]["value"] == "manual"
    assert "Nothing changes until" in _text(_by(tree, "pending"))


def test_h6_wp10_v_b_an_edit_is_only_a_pending_change_and_clears_an_old_check() -> None:
    out = screen(clicks=[{"target": "set-level", "event": "onChange", "arg": {"target": {"value": "7"}}}])
    [click] = out["clicks"]
    assert click["fetches"] == []
    edits = next(v for i, v in click["sets"] if i == 6)
    assert edits == {
        "config:level": {
            "op": "config set",
            "args": {"module": "knob", "key": "level", "value": "7"},
            "label": "Set level from 3 to 7",
        }
    }
    assert [6, edits] in click["sets"] and [7, None] in click["sets"]


def test_h6_wp10_v_c_a_permission_and_the_start_mode_become_pending_changes() -> None:
    out = screen(
        clicks=[
            {"target": "perm-schedule", "event": "onChange", "arg": {"target": {"checked": True}}},
            {"target": "edit-mode", "event": "onChange", "arg": {"target": {"value": "auto"}}},
        ]
    )
    grant = next(v for i, v in out["clicks"][0]["sets"] if i == 6)
    assert grant["grant:schedule"]["op"] == "module grant"
    assert grant["grant:schedule"]["args"] == {"id": "knob", "capability": "schedule"}
    mode = next(v for i, v in out["clicks"][1]["sets"] if i == 6)
    assert mode["mode"]["op"] == "module mode" and mode["mode"]["args"] == {"id": "knob", "mode": "auto"}


def test_h6_wp10_v_d_check_sends_each_pending_change_and_shows_what_it_found() -> None:
    edits = {"config:level": SET_LEVEL, "grant:schedule": GRANT}
    out = screen(
        edits, clicks=[{"target": "check"}], replies={f"{BASE}/change/check": _check("c1", NOTE, "apply")}
    )
    [click] = out["clicks"]
    assert sent(click) == [
        (f"{BASE}/change/check", "POST", {"op": "config set", "args": SET_LEVEL["args"]}),
        (f"{BASE}/change/check", "POST", {"op": "module grant", "args": GRANT["args"]}),
    ]
    checked = next(v for i, v in click["sets"] if i == 7)
    assert [x["key"] for x in checked["items"]] == ["config:level", "grant:schedule"]


def test_h6_wp10_v_e_apply_consents_to_the_checks_that_were_shown() -> None:
    checked = {
        "items": [{"key": "config:level", "label": SET_LEVEL["label"], "check": _check("c1", NOTE, "apply")}]
    }
    out = screen(
        {"config:level": SET_LEVEL},
        checked,
        clicks=[{"target": "apply"}],
        replies={
            f"{BASE}/change/apply": {
                "change": {"id": "a1", "summary": "Set level.", "can_undo": True, "findings": []}
            }
        },
    )
    tree = out["tree"]
    assert _text(_by(tree, "apply")) == "Apply"
    assert "knob restarts to use the new value." in _text(_by(tree, "checks"))
    [click] = out["clicks"]
    assert sent(click) == [(f"{BASE}/change/apply", "POST", {"check_id": "c1"})]
    applied = next(v for i, v in click["sets"] if i == 9)
    assert applied["changes"][0]["id"] == "a1"
    assert [6, {}] in click["sets"] and out["refreshed"] == 1


def test_h6_wp10_v_f_a_high_finding_needs_a_reason_before_apply_anyway() -> None:
    checked = {"items": [{"key": "mode", "label": "Stop knob", "check": _check("c2", HIGH, "apply anyway")}]}
    short = screen({"mode": SET_LEVEL}, checked, reason="no", clicks=[{"target": "apply"}])
    assert _text(_by(short["tree"], "apply")) == "Apply anyway"
    assert _by(short["tree"], "apply")["props"]["aria-disabled"] == "true"
    assert short["clicks"][0]["fetches"] == []
    assert _by(short["tree"], "reason")["props"]["value"] == "no"
    ok = screen({"mode": SET_LEVEL}, checked, reason="testing the page", clicks=[{"target": "apply"}])
    assert sent(ok["clicks"][0]) == [
        (
            f"{BASE}/change/apply",
            "POST",
            {"check_id": "c2", "apply_anyway": True, "reason": "testing the page"},
        )
    ]


def test_h6_wp10_v_g_a_critical_finding_leaves_no_apply() -> None:
    checked = {"items": [{"key": "x", "label": "Set webhook", "check": _check("c3", CRIT, "none")}]}
    tree = screen({"x": SET_LEVEL}, checked)["tree"]
    assert "apply" not in _markers(tree, "apply")
    assert "cannot be applied" in _text(_by(tree, "checks"))


def test_h6_wp10_v_h_each_applied_change_has_an_undo() -> None:
    applied = {
        "changes": [{"id": "a1", "summary": "Set level from 3 to 7.", "can_undo": True, "findings": []}]
    }
    out = screen(
        applied=applied, clicks=[{"target": "undo-a1"}], replies={f"{BASE}/change/undo/a1": {"change": {}}}
    )
    assert "Set level from 3 to 7." in _text(_by(out["tree"], "applied"))
    assert sent(out["clicks"][0]) == [(f"{BASE}/change/undo/a1", "POST", {})]


def test_h6_wp10_v_i_finish_and_review_shows_the_recap_with_an_undo_for_the_session() -> None:
    recap = {
        "session": "abc123def456",
        "open": False,
        "ended_by": "finish",
        "changes": [
            {"id": "a1", "summary": "Set level from 3 to 7.", "actor": "dashboard", "at": 1_800_000_000}
        ],
        "security": {"widened": ["knob may now schedule jobs"], "narrowed": [], "running": [], "routing": []},
        "applied_anyway": [],
        "undo": {"session": "change undo_session abc123def456", "each": []},
        "view": {"title": "Configuration session abc123def456, ended (finish): 1 change"},
    }
    out = screen(clicks=[{"target": "finish"}], replies={f"{BASE}/change/finish": recap})
    assert sent(out["clicks"][0]) == [(f"{BASE}/change/finish", "POST", None)]
    shown = screen(recap=recap, clicks=[{"target": "undo-session"}])
    text = _text(_by(shown["tree"], "recap"))
    assert "Configuration session abc123def456" in text and "knob may now schedule jobs" in text
    assert sent(shown["clicks"][0]) == [(f"{BASE}/change/undo_session/abc123def456", "POST", {})]


def test_h6_wp10_v_j_guided_mode_adds_an_explanation_and_never_blocks() -> None:
    out = screen(clicks=[{"target": "mode-guided"}])
    assert [11, True] in out["clicks"][0]["sets"]
    assert not _markers(out["tree"], "guide-")
    guided = screen(guided=True)["tree"]
    assert _markers(guided, "guide-")
    assert _by(guided, "set-level")["props"].get("disabled") in (None, False)


def test_h6_wp10_v_k_a_change_action_is_a_form_that_adds_a_pending_change() -> None:
    out = screen(
        drafts={"rename": {"label": "big"}},
        clicks=[
            {"target": "arg-rename-label", "event": "onChange", "arg": {"target": {"value": "bigger"}}},
            {"target": "add-rename"},
        ],
    )
    assert [12, {"rename": {"label": "bigger"}}] in out["clicks"][0]["sets"]
    edits = next(v for i, v in out["clicks"][1]["sets"] if i == 6)
    assert edits["action:rename"]["op"] == "module action"
    assert edits["action:rename"]["args"] == {"id": "knob", "action": "rename", "args": {"label": "big"}}


def test_h6_wp10_v_l_a_refused_check_is_shown_as_a_refusal() -> None:
    out = screen(
        {"config:level": SET_LEVEL},
        clicks=[{"target": "check"}],
        failures={f"{BASE}/change/check": "level: must be from 1 to 10, got 70"},
    )
    checked = next(v for i, v in out["clicks"][0]["sets"] if i == 7)
    assert checked == {"error": "level: must be from 1 to 10, got 70"}
