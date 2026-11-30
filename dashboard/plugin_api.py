"""Signalbox dashboard backend, mounted by Hermes at ``/api/plugins/signalbox/`` (behind dashboard auth).

A thin proxy to Signalbox's loopback control API (``[api] enabled = true``): a fixed list of operations,
validated path parameters, bounded responses. It reads no secrets and holds no state. Grants, installs and
config changes are deliberately not offered here (CLI only).

Writes (activate/deactivate, start mode, inbox ack) are reached only through Hermes's dashboard auth: in
loopback mode every ``/api/`` request needs the ``X-Hermes-Session-Token`` header, which another site's page
cannot send; behind the OAuth gate the session cookies are ``SameSite=Lax`` and Hermes refuses a cookie
write the browser marks as another page's (``Sec-Fetch-Site``). H1 C-18 traced this in Hermes v0.23.3.
``_own_page_only`` repeats the ``Sec-Fetch-Site`` check here, so it holds in either mode and if Hermes's
gate changes.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

router = APIRouter()
_ID = re.compile(r"[a-z][a-z0-9_]{1,31}\Z")
_PANEL = re.compile(r"[a-z][a-z0-9_.-]{0,63}\Z")
_ACTION = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")  # as the core checks action names (context._ACTION_NAME)
_ITEM = re.compile(r"[0-9a-f]{16}\Z")
_PERIOD = re.compile(r"(24h|7d|30d)\Z")  # H6 WP5: the module screen's Results periods
_KINDS = ("health", "usage", "security", "changes")
_MODES = ("auto", "manual", "disabled")
_MAX_BODY = 64 * 1024  # the page sends {"mode": "..."}


def _data_dir() -> Path:
    """The data directory the agent plugin uses, resolved as its core resolves it, creating nothing
    (H4 R1-F10; ``hermes_signalbox.hermes.dashboard``)."""
    from hermes_signalbox.hermes.dashboard import data_dir

    return data_dir()


def _call(noun: str, verb: str, params: dict[str, Any]) -> Any:
    from hermes_signalbox.api import ApiClient, ApiOutcomeUnknown, ApiUnavailable
    from hermes_signalbox.errors import SignalboxError

    try:
        return ApiClient.from_data_dir(_data_dir()).request(noun, verb, params)
    except ApiUnavailable as exc:
        raise HTTPException(status_code=503, detail="Signalbox API is off: set [api] enabled = true") from exc
    except ApiOutcomeUnknown as exc:
        # #242 A-6: sent, no answer: it may have been applied. Not a refusal, so not a 4xx; the page says so.
        raise HTTPException(status_code=504, detail=f"Outcome unknown: {str(exc)[:280]}") from exc
    except SignalboxError as exc:
        raise HTTPException(status_code=400, detail=str(exc)[:300]) from exc


def _read(noun: str, verb: str, params: dict[str, Any]) -> Any:
    """A read for a screen: an error is returned (as the exception) for the screen to show, not raised."""
    from hermes_signalbox.errors import SignalboxError

    try:
        return _call(noun, verb, params)
    except HTTPException as exc:
        return SignalboxError(str(getattr(exc, "detail", exc)))


def _own_page_only(request: Request) -> None:
    """Refuse a write the browser says another page sent (H1 C-18). Requests without Fetch Metadata (older
    browsers, the CLI, tests) pass: the header can only narrow what Hermes's auth already allowed."""
    values = request.headers.getlist("sec-fetch-site")  # every value, as Hermes's own gate does (1.1 S3-3)
    if any(v.strip().lower() in ("cross-site", "same-site") for v in values):
        raise HTTPException(status_code=403, detail="Signalbox writes must come from the dashboard page")


_WRITE = [Depends(_own_page_only)]


def _check(pattern: re.Pattern[str], value: str) -> str:
    if not pattern.match(value):
        raise HTTPException(status_code=400, detail="invalid name")
    return value


@router.get("/modules")
async def modules() -> Any:
    from hermes_signalbox.hermes.dashboard import module_rows

    # H4 R1-F11: the Health column, from each running module's own check. H5 WP3 (#206, #210): plus each
    # module's description, source, links and last known update state. No call here contacts the network.
    # #242 A-7: the check is a probe, so a check that raises is reported and never stops the module.
    return module_rows(
        _call("module", "list", {}),
        lambda mid: _call("module", "show", {"id": mid}),
        lambda mid: _call("module", "health", {"id": mid, "probe": True}),
    )


@router.get("/core")
async def core_screen() -> Any:
    """H6 WP3: the core screen, the control plane's own five sections (ADR-0016). Reads only."""
    from hermes_signalbox.hermes.dashboard import REPORT_KINDS, core_screen

    config = _call("config", "show", {})  # API off: 503 with the reason, not an empty screen
    return core_screen(
        config=config,
        modules=_read("module", "list", {}),
        verify=_read("audit", "verify", {}),
        host=_read("host", "profile", {}),
        tail=_read("audit", "tail", {"n": 20}),
        reports={kind: _read("report", "show", {"kind": kind}) for kind in REPORT_KINDS},
    )


@router.get("/screen/{module_id}")
async def module_screen(module_id: str, period: str = "7d") -> Any:
    """H6 WP3: one module's screen, its five sections (ADR-0016). Reads only; the health check is a probe.
    H6 WP5: ``period`` (24h, 7d or 30d) is the span the Results section covers."""
    from hermes_signalbox.hermes.dashboard import module_screen

    target = _check(_ID, module_id)
    span = _check(_PERIOD, period)
    show = _call("module", "show", {"id": target})  # an unknown module is refused here, with the reason
    running = isinstance(show, dict) and show.get("status") == "active"
    declared = (show.get("contributes") or {}).get("panels") or [] if isinstance(show, dict) else []
    panels = {
        str(name): _read("module", "panel", {"id": target, "panel": str(name)})
        for name in declared
        if running and isinstance(name, str) and _PANEL.match(name)
    }
    return module_screen(
        target,
        show=show,
        settings=_read("config", "show", {"module": target}),
        actions=_read("module", "actions", {"id": target}),
        health=_read("module", "health", {"id": target, "probe": True}) if running else None,
        panels=panels,
        audit=_read("audit", "tail", {"module": target, "n": 20}),  # H6 WP4: the Log section
        log=_read("module", "log", {"id": target, "n": 20}),
        results=_read("module", "results", {"id": target, "period": span}),  # H6 WP5: the Results section
    )


@router.get("/screen/{module_id}/results")
async def module_results(module_id: str, period: str = "7d") -> Any:
    """H6 WP5: the module screen's Results section for another period (24h, 7d or 30d). Reads only."""
    from hermes_signalbox.hermes.dashboard import results_view

    target = _check(_ID, module_id)
    span = _check(_PERIOD, period)
    return results_view(target, _read("module", "results", {"id": target, "period": span}))


@router.get("/modules/{module_id}/actions/{action}")
async def module_read_action(module_id: str, action: str) -> Any:
    """H6 WP3: run one action that takes no values, from the module screen's Controls. The dashboard profile
    runs it as the model actor, so the core refuses every action not registered read-only."""
    from hermes_signalbox.hermes.dashboard import panel_view

    target = _check(_ID, module_id)
    result = _call("module", "action", {"id": target, "action": _check(_ACTION, action), "args": {}})
    return {"result": result, "view": panel_view(result, target)}


@router.get("/modules/{module_id}")
async def module_show(module_id: str) -> Any:
    return _call("module", "show", {"id": _check(_ID, module_id)})


@router.get("/panel/{module_id}/{panel}")
async def panel(module_id: str, panel: str) -> Any:
    return _call("module", "panel", {"id": _check(_ID, module_id), "panel": _check(_PANEL, panel)})


@router.get("/labels")
async def glossary() -> Any:
    """Plain-language labels for every capability, status, mode, severity, actor and audit action
    (H5 WP3, #208). Static: no call to the core."""
    from hermes_signalbox import labels

    return labels.glossary()


# Declared before the generic lifecycle route below, which would otherwise answer ".../mode".
@router.post("/modules/{module_id}/mode", dependencies=_WRITE)
async def module_mode(module_id: str, request: Request) -> Any:
    """Set a module's start mode (H5 WP3, #206); audited as ``module.mode_changed`` by the dashboard."""
    target = _check(_ID, module_id)
    # Independent review R-11: refuse by the headers, before reading a body of unknown size.
    kind, length = request.headers.get("content-type"), request.headers.get("content-length")
    if kind is not None and not str(kind).lower().startswith("application/json"):
        raise HTTPException(status_code=415, detail="expected application/json")
    if length is not None:
        if not str(length).isdigit():
            raise HTTPException(status_code=400, detail="bad Content-Length")
        if int(length) > _MAX_BODY:
            raise HTTPException(status_code=413, detail="request body too large")
    try:
        body = await request.json()
    except Exception as exc:  # not JSON: the page always sends {"mode": ...}
        raise HTTPException(status_code=400, detail="expected a JSON body with 'mode'") from exc
    mode = body.get("mode") if isinstance(body, dict) else None
    if mode not in _MODES:
        raise HTTPException(status_code=400, detail=f"mode must be one of: {', '.join(_MODES)}")
    return _call("module", "mode", {"id": target, "mode": mode})


@router.post("/modules/{module_id}/{verb}", dependencies=_WRITE)
async def module_lifecycle(module_id: str, verb: str) -> Any:
    if verb not in ("activate", "deactivate"):
        raise HTTPException(status_code=404, detail="unknown action")
    return _call("module", verb, {"id": _check(_ID, module_id)})


@router.get("/report/{kind}")
async def report(kind: str) -> Any:
    if kind not in _KINDS:
        raise HTTPException(status_code=404, detail="unknown report")
    from hermes_signalbox.hermes.dashboard import report_view

    # H5 WP4 (#207): the report as the core built it, plus what the page lays out (sentences, labels, groups)
    shown = _call("report", "show", {"kind": kind})
    return {**shown, "view": report_view(shown)} if isinstance(shown, dict) else shown


@router.get("/inbox")
async def inbox(state: str = "open") -> Any:
    if state not in ("open", "acked", "all"):
        raise HTTPException(status_code=400, detail="invalid state")
    from hermes_signalbox.hermes.dashboard import inbox_view

    # H5 WP4 (#208): the items as stored, plus groups with labelled severity and detail fields
    return inbox_view(
        _call("module", "action", {"id": "inbox", "action": "list", "args": {"state": state, "limit": 200}})
    )


@router.post("/inbox/{item}/ack", dependencies=_WRITE)
async def inbox_ack(item: str) -> Any:
    return _call("module", "action", {"id": "inbox", "action": "ack", "args": {"id": _check(_ITEM, item)}})


@router.post("/inbox/ack_all", dependencies=_WRITE)
async def inbox_ack_all() -> Any:
    return _call("module", "action", {"id": "inbox", "action": "ack_all", "args": {}})
