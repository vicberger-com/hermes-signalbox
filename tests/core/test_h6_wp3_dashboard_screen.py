"""H6 WP3 part 2 (V-1, V-2, V-6, V-10; #242 A-6): the dashboard's module screen, core screen, deep link, and
Start/Stop confirmation, tested by running the real ``dashboard/dist/index.js`` under Node
(``tests/fixtures/dashboard_harness.js``). The screen data comes from the package's own builders
(``hermes_signalbox.hermes.dashboard``), so data and view are tested together.
"""

from __future__ import annotations

from typing import Any

from sy_dashboard import BASE, INDEX, loaded, render
from sy_dashboard import by_marker as _by
from sy_dashboard import find_all as _all
from sy_dashboard import markers as _markers
from sy_dashboard import text_of as _text

from hermes_signalbox import labels
from hermes_signalbox.errors import SignalboxError
from hermes_signalbox.hermes import dashboard

HOSTILE = "<img src=x onerror=alert(1)>\x1b[2J**bold**"
SHOW = {
    "id": "router",
    "version": "0.4.0",
    "status": "active",
    "mode": "auto",
    "error": None,
    "requested": ["hermes.hooks"],
    "granted": ["hermes.hooks"],
    "missing_grants": [],
    "source": {"kind": "bundled"},
    "contributes": {"panels": ["router.status"]},
    "host_pid": 4242,
    "effects": {"start": "Each request gets a model.", "stop": "Requests go out unrouted."},
}
SETTINGS = {
    "module": "router",
    "config_file": "C:/data/config.toml",
    "undeclared": [],
    "settings": [
        {
            "key": "max_attempts",
            "type": "integer",
            "value": 5,
            "default": 3,
            "source": "config.toml",
            "meaning": "Tries per turn.",
            "range": "1 to 10",
        },
        {
            "key": "token",
            "type": "string",
            "value": "set",
            "default": "not set",
            "source": "config.toml",
            "meaning": "A webhook token.",
            "sensitive": True,
        },
    ],
}
ACTIONS = {
    "module": "router",
    "declared": True,
    "actions": [
        {
            "name": "status",
            "meaning": "Pins and budget.",
            "changes_state": False,
            "model": True,
            "args": [],
            "command": "module action router --action status",
        },
        {
            "name": "pin",
            "meaning": "Always use one model.",
            "changes_state": True,
            "model": False,
            "args": [{"name": "consumer", "type": "string", "meaning": "Who.", "required": True}],
            "command": "module action router --action pin --arg consumer=CONSUMER",
        },
    ],
}
PANELS = {
    "router.status": {"consumer": "main", "hard_stop": False, "recent": [{"at": 1764522300, "chosen": ""}]}
}


def _screen(**over: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "show": SHOW,
        "settings": SETTINGS,
        "actions": ACTIONS,
        "health": {"ok": True, "detail": ""},
        "panels": PANELS,
    }
    args.update(over)
    return dashboard.module_screen("router", **args)


def _core() -> dict[str, Any]:
    return dashboard.core_screen(
        config={
            "data_dir": "C:/data",
            "data_dir_source": "default",
            "config_file": "C:/data/config.toml",
            "api": {"enabled": True},
            "log": {"level": "INFO"},
            "host": {"profile": "auto"},
            "hosting": {"pid": 4242},
            "tools": {"git": "git"},
        },
        modules=[{"id": "router", "status": "active"}],
        verify={"ok": True, "records": 9},
        host={"profile_name": "workstation", "cpu_count": 8, "ram_bytes": 2**34},
        tail=[
            {
                "seq": 1,
                "ts": "2026-11-30T17:05:00+00:00",
                "actor": "dashboard",
                "action": "module.activated",
                "module": "router",
                "detail": {},
            }
        ],
        reports={
            "health": {"summary": {"headline": "1 of 1 modules running"}},
            "usage": SignalboxError("off"),
        },
    )


def _module_screen(data: Any, more: list[Any] | None = None, **scenario: Any) -> dict[str, Any]:
    # ModuleScreen's hooks, in order: the screen load, pending confirmation, Start/Stop outcome, action
    # results, the last copied command
    state = [loaded(data), *(more or [])]
    return render(view="ModuleScreen", props={"id": "router"}, state=state, **scenario)


# --- the module screen -------------------------------------------------------------------------------------


def test_h6_wp3_v_a_the_screen_shows_the_summary_first_then_the_five_sections_in_order() -> None:
    out = _module_screen(_screen())
    tree = out["tree"]
    assert _text(_by(tree, "screen-summary")) == _screen()["summary"]
    assert _markers(tree, "section-") == [
        "section-configuration",
        "section-controls",
        "section-status",
        "section-results",
        "section-log",
    ]
    headings = [_text(h) for h in _all(tree, lambda n: n["type"] == "h3")]
    assert headings == ["Configuration", "Controls", "Status", "Results", "Log and report"]
    assert _text(_by(tree, "back")) == "\u2190 All modules"


def test_h6_wp3_v_b_configuration_is_a_table_with_the_file_and_when_a_change_counts() -> None:
    section = _by(_module_screen(_screen())["tree"], "section-configuration")
    text = _text(section)
    assert "Settings come from the [modules.router] table in C:/data/config.toml." in text
    # H6 WP10a: a setting is changed on this page now, through the check, and a running module restarts
    assert "nothing changes until you apply what the check found" in text
    table = _all(section, lambda n: n["type"] == "table")[0]  # the settings; the change form (WP10a) follows
    assert [
        _text(c) for c in _all(table, lambda n: n["type"] == "th" and n["props"].get("scope") == "col")
    ] == [
        "Setting",
        "Value",
        "Default",
        "From",
        "What it means",
    ]
    assert "max_attempts53config.tomlTries per turn. Range: 1 to 10." in _text(table)
    assert "tokensetnot set" in _text(table)  # sensitive: never the value
    assert _text(_by(section, "cmd-config-0")) == "hermes signalbox config show --module router"


def test_h6_wp3_v_c_controls_run_only_the_allowed_action_and_show_every_command() -> None:
    out = _module_screen(
        _screen(),
        clicks=[{"target": "run-status"}],
        replies={
            f"{BASE}/modules/router/actions/status": {
                "view": {"summary": "router reports:", "fields": [], "tables": []}
            }
        },
    )
    section = _by(out["tree"], "section-controls")
    assert _markers(section, "run-") == ["run-status"]  # pin changes state: no button
    # H6 WP10a: a change action is a form whose values become a pending change (checked, then applied)
    assert _markers(section, "add-") == ["add-pin"]
    assert (
        _text(_by(section, "cmd-pin"))
        == "hermes signalbox module action router --action pin --arg consumer=CONSUMER"
    )
    assert (
        _text(_by(section, "chat-pin"))
        == "/signalbox module action router --action pin --arg consumer=CONSUMER"
    )
    [click] = out["clicks"]
    assert click["fetches"] == [[f"{BASE}/modules/router/actions/status", None]]
    assert click["sets"] == [
        [3, {"status": {"view": {"summary": "router reports:", "fields": [], "tables": []}}}]
    ]


def test_h6_wp3_v_d_an_action_result_reads_as_fields_and_a_refusal_as_an_alert() -> None:
    view = dashboard.panel_view({"paid_today": 2, "hard_stop": True}, "router")
    results = {"status": {"view": view}, "pin": {"error": "action 'pin' is not read-only"}}
    tree = _module_screen(_screen(), [None, None, results])["tree"]
    assert "Paid today2" in _text(_by(tree, "result-status")) and "Hard stopyes" in _text(
        _by(tree, "result-status")
    )
    alert = _by(tree, "result-pin")
    assert alert["props"]["role"] == "alert" and "not read-only" in _text(alert)


def test_h6_wp3_v_e_copy_puts_the_exact_command_on_the_clipboard_and_says_so() -> None:
    out = _module_screen(_screen(), clicks=[{"target": "copy-pin"}])
    [click] = out["clicks"]
    assert click["copied"] == ["hermes signalbox module action router --action pin --arg consumer=CONSUMER"]
    assert click["sets"] == [
        [4, "hermes signalbox module action router --action pin --arg consumer=CONSUMER"]
    ]
    copied = _module_screen(_screen(), [None, None, {}, "hermes signalbox module actions router"])["tree"]
    live = _by(copied, "copied")
    assert (
        live["props"]["aria-live"] == "polite"
        and _text(live) == "Copied: hermes signalbox module actions router"
    )


def test_h6_wp3_v_f_stop_asks_first_with_the_stated_effect_and_only_then_acts() -> None:
    out = _module_screen(_screen(), clicks=[{"target": "life-stop"}])
    [click] = out["clicks"]
    assert click["fetches"] == []  # nothing is sent before the operator confirms
    assert click["sets"] == [
        [
            1,
            {
                "path": "/deactivate",
                "title": "Stop router",
                "label": "Stop",
                "text": "Stopping router: Requests go out unrouted.",
            },
        ]
    ]
    pending = {
        "path": "/deactivate",
        "title": "Stop router",
        "label": "Stop",
        "text": "Stopping router: Requests go out unrouted.",
    }
    asked = _module_screen(_screen(), [pending], clicks=[{"target": "confirm-yes"}, {"target": "confirm-no"}])
    box = _by(asked["tree"], "confirm")
    assert "Stopping router: Requests go out unrouted." in _text(box)
    yes, no = asked["clicks"]
    assert yes["fetches"] == [[f"{BASE}/modules/router/deactivate", {"method": "POST"}]]
    assert [1, None] in yes["sets"] and asked["refreshed"] == 1
    assert no["fetches"] == [] and no["sets"] == [[1, None]]


def test_h6_wp3_v_g_the_host_dialog_is_used_when_the_host_has_one() -> None:
    pending = {
        "path": "/deactivate",
        "title": "Stop router",
        "label": "Stop",
        "text": "Stopping router: Requests go out unrouted.",
    }
    out = _module_screen(_screen(), [pending], hostConfirm=True, clicks=[{"target": "host-confirm-yes"}])
    dialog = _by(out["tree"], "host-confirm")
    assert dialog["props"]["data-title"] == "Stop router"
    assert dialog["props"]["data-description"] == "Stopping router: Requests go out unrouted."
    assert out["clicks"][0]["fetches"] == [[f"{BASE}/modules/router/deactivate", {"method": "POST"}]]


def test_h6_wp3_v_h_a6_an_unknown_outcome_is_not_shown_as_a_refusal() -> None:
    pending = {"path": "/deactivate", "title": "Stop router", "label": "Stop", "text": "x"}
    lost = "Outcome unknown: 'module deactivate' was sent ... it may have been applied: check before retrying"
    out = _module_screen(
        _screen(),
        [pending],
        clicks=[{"target": "confirm-yes"}],
        failures={f"{BASE}/modules/router/deactivate": {"message": lost, "status": 504}},
    )
    assert out["clicks"][0]["sets"][-1] == [2, {"unknown": True, "text": lost}]
    shown = _module_screen(_screen(), [None, {"unknown": True, "text": lost}])["tree"]
    alert = _by(shown, "life-unknown")
    assert _text(alert).startswith("Outcome unknown: 'module deactivate' was sent")
    assert "Refresh to see whether it was applied." in _text(alert) and "Refused" not in _text(shown)
    refused = _module_screen(_screen(), [None, {"unknown": False, "text": "not granted llm.paid"}])["tree"]
    assert _text(_by(refused, "life-error")) == "Refused: not granted llm.paid"


def test_h6_wp3_v_i_start_is_disabled_with_the_reason_while_it_cannot_work() -> None:
    needs = {**SHOW, "status": "verified", "missing_grants": ["llm.paid"]}
    tree = _module_screen(_screen(show=needs, health=None, panels={}))["tree"]
    start = _by(tree, "life-start")
    assert start["props"]["aria-disabled"] == "true"
    reason = _by(tree, "life-start-reason")
    assert start["props"]["aria-describedby"] == reason["props"]["id"]
    assert _text(reason) == "Needs permissions first; grant them from a terminal (commands below)."
    commands = _text(_by(tree, "section-controls"))
    assert "hermes signalbox module grant router --capability llm.paid" in commands


def test_h6_wp3_v_j_status_shows_fields_and_each_panel_as_fields_and_tables() -> None:
    section = _by(_module_screen(_screen())["tree"], "section-status")
    text = _text(section)
    assert "StateRunning" in text and "Healthok" in text and "Hosted by process4242" in text
    panel = _by(section, "panel-router.status")
    assert "Hard stopno" in _text(panel)
    [table] = _all(panel, lambda n: n["type"] == "table")
    assert _text(table).startswith("Recent (1)")


def test_h6_wp3_v_k_results_say_what_is_not_there_yet_and_log_has_its_commands() -> None:
    tree = _module_screen(_screen())["tree"]
    # H6 WP5: a screen built without reading results says so (the plugin always reads them)
    assert _text(_by(tree, "section-results")).endswith("No results were read.")
    assert "hermes signalbox module log router" in _text(_by(tree, "section-log"))  # H6 WP4


def test_h6_wp3_v_l_module_written_text_is_text() -> None:
    hostile = _screen(
        show={**SHOW, "effects": {"start": HOSTILE, "stop": HOSTILE}},
        panels={"router.status": {HOSTILE: HOSTILE}},
    )
    tree = _module_screen(hostile)["tree"]
    types = {n["type"] for n in _all(tree, lambda n: True)}
    assert "img" not in types and "script" not in types
    assert "<img src=x onerror=alert(1)>" in _text(tree)  # shown as the characters it is
    assert "\x1b" not in _text(tree)
    assert not _all(tree, lambda n: "dangerouslySetInnerHTML" in n["props"])


def test_h6_wp3_v_m_loading_and_errors_keep_the_way_back() -> None:
    loading = render(view="ModuleScreen", props={"id": "router"}, state=[{"loading": True, "data": None}])
    assert _by(loading["tree"], "back") and "Loading router" in _text(loading["tree"])
    failed = render(
        view="ModuleScreen",
        props={"id": "router"},
        state=[{"loading": False, "data": None, "error": "unknown module 'router'"}],
    )
    assert "Could not load router: unknown module 'router'" in _text(failed["tree"])
    back = render(
        view="ModuleScreen", props={"id": "router"}, state=[loaded(_screen())], clicks=[{"target": "back"}]
    )
    assert back["back"] == 1


# --- the core screen ---------------------------------------------------------------------------------------


def test_h6_wp3_v_n_the_core_screen() -> None:
    data = _core()
    tree = render(view="CoreScreen", state=[loaded(data)])["tree"]
    assert _text(_by(tree, "screen-summary")) == data["summary"]
    assert _markers(tree, "section-") == [
        "section-configuration",
        "section-controls",
        "section-status",
        "section-results",
        "section-log",
    ]
    assert "Data folderC:/data (default)" in _text(_by(tree, "section-configuration"))
    results = _by(tree, "section-results")
    assert "Health: 1 of 1 modules running" in _text(results) and "Usage: could not be read (off)" in _text(
        results
    )
    assert "Dashboard started router" in _text(_by(tree, "section-log"))
    assert _text(_by(tree, "cmd-controls-0")) == "hermes signalbox audit verify"


# --- the Modules list: Details, confirmation, A-6 -------------------------------------------------------

ROW = {
    "id": "router",
    "version": "0.4.0",
    "status": "active",
    "mode": "auto",
    "isolation": "in-process",
    "requested": [],
    "granted": [],
    "missing_grants": [],
    "health": "ok",
    "summary": "Routes.",
    "source": {"kind": "bundled"},
    "links": {},
    "based_on": [],
    "update": {"state": "bundled"},
    "effects": {"start": "Each request gets a model.", "stop": "Requests go out unrouted."},
}


def _modules(more: list[Any] | None = None, **scenario: Any) -> dict[str, Any]:
    # Modules' hooks: rows, labels, refusals by row, the pending confirmation
    state = [loaded([ROW]), loaded(labels.glossary()), *(more or [])]
    return render(view="Modules", state=state, **scenario)


def test_h6_wp3_v_o_each_row_opens_its_screen() -> None:
    out = _modules(clicks=[{"target": "open-router"}])
    button = _by(out["tree"], "open-router")
    assert button["props"]["aria-label"] == "Details for router" and _text(button) == "Details"
    assert out["opened"] == ["router"]


def test_h6_wp3_v_p_stop_in_the_list_asks_first_with_the_effect() -> None:
    out = _modules(clicks=[{"target": "action-router"}])
    [click] = out["clicks"]
    assert click["fetches"] == []
    assert click["sets"] == [
        [
            3,
            {
                "id": "router",
                "path": "/deactivate",
                "title": "Stop router",
                "label": "Stop",
                "text": "Stopping router: Requests go out unrouted.",
            },
        ]
    ]
    pending = click["sets"][0][1]
    asked = _modules([{}, pending], clicks=[{"target": "confirm-yes"}])
    assert "Stopping router: Requests go out unrouted." in _text(_by(asked["tree"], "confirm"))
    assert asked["clicks"][0]["fetches"] == [[f"{BASE}/modules/router/deactivate", {"method": "POST"}]]


def test_h6_wp3_v_q_disabling_a_running_module_is_a_stop_and_asks_first() -> None:
    out = _modules(
        clicks=[{"target": "mode-router", "event": "onChange", "arg": {"target": {"value": "disabled"}}}]
    )
    [click] = out["clicks"]
    assert click["fetches"] == []
    assert click["sets"] == [
        [
            3,
            {
                "id": "router",
                "path": "/mode",
                "body": {"mode": "disabled"},
                "title": "Disable router",
                "label": "Disable and stop",
                "text": "Stopping router: Requests go out unrouted.",
            },
        ]
    ]
    manual = _modules(
        clicks=[{"target": "mode-router", "event": "onChange", "arg": {"target": {"value": "manual"}}}]
    )
    assert manual["clicks"][0]["fetches"] == [
        [
            f"{BASE}/modules/router/mode",
            {"method": "POST", "headers": {"Content-Type": "application/json"}, "body": '{"mode":"manual"}'},
        ]
    ]  # nothing stops: no question


def test_h6_wp3_v_r_a6_in_the_list_an_unknown_outcome_says_so() -> None:
    lost = "Outcome unknown: 'module deactivate' was sent ... it may have been applied: check before retrying"
    pending = {"id": "router", "path": "/deactivate", "title": "Stop router", "label": "Stop", "text": "x"}
    out = _modules(
        [{}, pending],
        clicks=[{"target": "confirm-yes"}],
        failures={f"{BASE}/modules/router/deactivate": {"message": lost, "status": 504}},
    )
    assert out["clicks"][0]["sets"][-1] == [2, {"router": {"unknown": lost}}]
    shown = _modules([{"router": {"unknown": lost}}])["tree"]
    assert _text(_by(shown, "unknown-router")).startswith("Outcome unknown: 'module deactivate' was sent")
    assert _text(_by(shown, "live")) == "1 action has an unknown outcome. See its row."
    assert not _markers(shown, "error-router")
    network = _modules(
        [{}, pending],
        clicks=[{"target": "confirm-yes"}],
        failures={f"{BASE}/modules/router/deactivate": {"message": "network failure", "status": 0}},
    )
    assert network["clicks"][0]["sets"][-1] == [2, {"router": {"unknown": "network failure"}}]


# --- the page: tabs, deep link ------------------------------------------------------------------------------


def test_h6_wp3_v_s_the_address_opens_a_module_screen_or_the_core_screen() -> None:
    assert render(view="Modules", state=[], location={"hash": "#module=router"})["address"] == {
        "view": "modules",
        "module": "router",
    }
    assert render(view="Modules", state=[], location={"hash": "#core"})["address"] == {
        "view": "core",
        "module": None,
    }
    for bad in ("#module=../x", "#module=Router", "#module=", "#module=router&x=1", "#other"):
        assert render(view="Modules", state=[], location={"hash": bad})["address"] == {
            "view": "modules",
            "module": None,
        }, bad


def test_h6_wp3_v_t_the_page_shows_the_module_screen_and_writes_the_address() -> None:
    # Page hooks: view, tick, sync, open inbox count, opened module; then the child's
    page = ["modules", 0, {"loading": False, "at": None}, loaded({"open": 0}), "router", loaded(_screen())]
    out = render(view="Page", state=page, clicks=[{"target": "back"}])
    assert _by(out["tree"], "screen-router")
    tabs = _markers(out["tree"], "tab-")
    assert tabs == ["tab-models", "tab-modules", "tab-inbox", "tab-reports", "tab-core"]  # Models first
    assert _text(_by(out["tree"], "tab-core")) == "Signalbox core"
    [back] = out["clicks"]
    assert back["sets"] == [[4, None]]
    assert back["addresses"] == [
        [{"key": "host"}, "/signalbox?profile=default"]
    ]  # the host's history state kept
    listing = [*page[:4], None, loaded([ROW]), loaded(labels.glossary())]
    opened = render(view="Page", state=listing, clicks=[{"target": "open-router"}, {"target": "tab-core"}])
    first, core = opened["clicks"]
    assert first["sets"] == [[4, "router"]]
    assert first["addresses"] == [[{"key": "host"}, "/signalbox?profile=default#module=router"]]
    assert [0, "core"] in core["sets"] and core["addresses"][-1][1] == "/signalbox?profile=default#core"


def test_h6_wp3_v_u_the_bundle_stays_local_and_accessible() -> None:
    js = INDEX.read_text("utf-8")
    assert "innerHTML" not in js and "eval(" not in js
    assert "pushState" not in js  # the address is replaced, never a new history entry the host must route
    assert 'role: "group"' in js and '"aria-describedby"' in js
