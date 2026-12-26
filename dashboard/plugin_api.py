"""Signalbox dashboard backend, mounted by Hermes at ``/api/plugins/signalbox/`` (behind dashboard auth).

A thin proxy to Signalbox's loopback control API (``[api] enabled = true``): a fixed list of operations,
validated path parameters, bounded responses. It reads no secrets and holds no state. Installs and updates
are deliberately not offered here (CLI only). Grants, revokes, settings and module change actions are
offered only through the change path (H6 WP10a, ADR-0019): checked first, applied for that one check.

Writes (activate/deactivate, start mode, inbox ack) are reached only through Hermes's dashboard auth: in
loopback mode every ``/api/`` request needs the ``X-Hermes-Session-Token`` header, which another site's page
cannot send; behind the OAuth gate the session cookies are ``SameSite=Lax`` and Hermes refuses a cookie
write the browser marks as another page's (``Sec-Fetch-Site``). H1 C-18 traced this in Hermes v0.23.3.
``_own_page_only`` repeats the ``Sec-Fetch-Site`` check here, so it holds in either mode and if Hermes's
gate changes.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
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
_MODELS_QUERY = re.compile(r"[A-Za-z0-9 ._:/@+-]{0,80}")  # the catalogue search box; matched whole
_OFFSET = re.compile(r"[0-9]{1,6}")
_CATALOG_PAGE = 50  # rows per page of the catalogue
_CATALOG_MAX_OFFSET = 900  # one provider read is at most 1000 rows: offset + a page and a peek must fit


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
        registry=_registry(running, panels) if target == "resources" else None,
    )


def _registry(running: bool, panels: dict[str, Any]) -> Any:
    """H6 WP10b: the resources registry for the resources screen, from reads only: the module's read-only
    ``list`` and ``pools`` actions (served to the dashboard as the model actor), its status panel, and the
    router's ``status`` and ``module show`` for the paid-models card."""
    from hermes_signalbox.errors import SignalboxError
    from hermes_signalbox.hermes.dashboard import registry_view

    if not running:
        return registry_view(SignalboxError("The resources module is not running."), {}, {}, {}, {})
    act = "module", "action"

    def read(action: str, **args: Any) -> Any:
        return _read(*act, {"id": "resources", "action": action, "args": args})

    return registry_view(
        models=read("list", limit=1000),
        pools=read("pools"),
        status=panels.get("resources.status"),
        router=_read(*act, {"id": "router", "action": "status", "args": {}}),
        router_show=_read("module", "show", {"id": "router"}),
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


# --- H6 WP10a (ADR-0019): changes through the change path ---------------------------------------------------
# The page collects pending changes, sends each to ``change check`` and shows what the check found; Apply
# sends ``change apply`` with the check's id (and, for a high finding, "apply anyway" with the person's
# reason). The core binds the consent to that check and refuses it when the change or its state has moved.
# Only the changes this page offers are accepted here; removal, installs and updates stay at the terminal.
# the same list as hermes_signalbox.api.DASHBOARD_CHANGES, which the core enforces
_PAGE_CHANGES = frozenset({
    "config set", "module grant", "module revoke", "module mode", "module activate", "module deactivate",
    "module action",
})  # fmt: skip
_HEX16 = re.compile(r"[0-9a-f]{16}\Z")  # check and change ids (token_hex(8))
_HEX12 = re.compile(r"[0-9a-f]{12}\Z")  # configuration session ids (token_hex(6))
_MAX_REASON = 300


async def _json_body(request: Request, *, optional: bool = False) -> dict[str, Any]:
    """The request's JSON object, refused by its headers before a body of unknown size is read (R-11)."""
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
    except Exception as exc:
        if optional:
            return {}
        raise HTTPException(status_code=400, detail="expected a JSON object") from exc
    if body is None and optional:
        return {}
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="expected a JSON object")
    return body


def _consent(body: dict[str, Any]) -> dict[str, Any]:
    """ "Apply anyway" and its reason, as the person gave them; nothing else is passed on."""
    out: dict[str, Any] = {}
    if body.get("apply_anyway") is not None:
        if not isinstance(body["apply_anyway"], bool):
            raise HTTPException(status_code=400, detail="apply_anyway must be true or false")
        out["apply_anyway"] = body["apply_anyway"]
    if body.get("reason") is not None:
        if not isinstance(body["reason"], str) or len(body["reason"]) > _MAX_REASON:
            raise HTTPException(
                status_code=400, detail=f"reason must be text of at most {_MAX_REASON} characters"
            )
        out["reason"] = body["reason"]
    return out


@router.post("/change/check", dependencies=_WRITE)
async def change_check(request: Request) -> Any:
    body = await _json_body(request)
    op, args = body.get("op"), body.get("args")
    if not isinstance(op, str) or op not in _PAGE_CHANGES:
        raise HTTPException(status_code=400, detail="this page does not offer that change")
    if not isinstance(args, dict):
        raise HTTPException(status_code=400, detail="args must be a JSON object")
    return _call("change", "check", {"op": op, "args": args})


@router.post("/change/apply", dependencies=_WRITE)
async def change_apply(request: Request) -> Any:
    body = await _json_body(request)
    check_id = body.get("check_id")
    if not isinstance(check_id, str):
        raise HTTPException(status_code=400, detail="check_id is required")
    return _call("change", "apply", {"check_id": _check(_HEX16, check_id), **_consent(body)})


@router.post("/change/undo/{change_id}", dependencies=_WRITE)
async def change_undo(change_id: str, request: Request) -> Any:
    target = _check(_HEX16, change_id)
    return _call("change", "undo", {"id": target, **_consent(await _json_body(request, optional=True))})


@router.get("/changes")
async def changes() -> Any:
    return _call("change", "list", {"n": 50})


def _with_view(recap: Any) -> Any:
    from hermes_signalbox.hermes.dashboard import recap_view

    return {**recap, "view": recap_view(recap)} if isinstance(recap, dict) else recap


@router.get("/change/recap")
async def change_recap(session: str) -> Any:
    """The recap of one configuration session (the page has its id from Finish and review or the list)."""
    return _with_view(_call("change", "recap", {"session": _check(_HEX12, session)}))


@router.post("/change/finish", dependencies=_WRITE)
async def change_finish() -> Any:
    return _with_view(_call("change", "finish", {}))


@router.post("/change/undo_session/{session_id}", dependencies=_WRITE)
async def change_undo_session(session_id: str, request: Request) -> Any:
    target = _check(_HEX12, session_id)
    return _call(
        "change", "undo_session", {"id": target, **_consent(await _json_body(request, optional=True))}
    )


# --- The Models area (Task 6) -----------------------------------------------------------------------
# Reads only. The page's writes go through /change/check and /change/apply (ops ``module action`` and
# ``module grant``). Every input comes through ``_read``, so a failed read becomes a sentence in the view.
def _act(module: str, action: str, **args: Any) -> Any:
    return _read("module", "action", {"id": module, "action": action, "args": args})


def _paid_granted(show: Any) -> bool | None:
    """Whether the router holds ``llm.paid`` (from ``module show``); None when unreadable, never a guess."""
    granted = show.get("granted") if isinstance(show, dict) else None
    return "llm.paid" in [str(c) for c in granted] if isinstance(granted, list) else None


@router.get("/models")
async def models_area_route() -> Any:
    """The Models area. Answers 200 even with the API off: the view says so in words."""
    from hermes_signalbox.hermes.models_view import models_area

    now = datetime.now(UTC)
    day_ago = int((now - timedelta(hours=24)).timestamp())
    return models_area(
        listed=_act("resources", "listed"),
        strip=_act("router", "strip"),
        spend=_act("router", "spend"),
        quotas=_act("meter", "quotas"),
        roles=_act("workers", "roles"),
        running=_act("workers", "ledger", state="running", limit=50),
        pools=_act("resources", "pools"),
        now=now,
        router=_act("router", "status"),
        paid_granted=_paid_granted(_read("module", "show", {"id": "router"})),
        history=_act("router", "history", since=day_ago, until=int(now.timestamp())),
    )


@router.get("/models/history")
async def models_history_route(period: str = "7d") -> Any:
    from hermes_signalbox.hermes.models_view import T, models_history, period_start

    if not _PERIOD.match(period):  # the page's own sentence, not the generic "invalid name"
        raise HTTPException(status_code=400, detail=T["bad_period"])
    span = period
    now = datetime.now(UTC)
    since = int(period_start(span, now))
    return models_history(
        history=_act("router", "history", since=since, until=int(now.timestamp())),
        changes=_read("change", "list", {"n": 50}),
        period=span,
        now=now,
        listed=_act("resources", "listed"),
    )


def _catalog_row(row: Any) -> dict[str, Any]:
    limits = row.get("limits") if isinstance(row.get("limits"), dict) else {}
    context = limits.get("context")
    return {
        "id": str(row.get("id", "")),
        "name": str(row.get("name") or row.get("id", "")),
        "provider": str(row.get("provider", "")),
        "cost_class": str(row.get("cost_class", "")),
        "context": context if isinstance(context, int) and not isinstance(context, bool) else None,
        "priced": bool(row.get("priced")),
    }


def _plain_read(noun: str, verb: str, params: dict[str, Any]) -> Any:
    """A read whose failure is answered in this route's own words: the core's text is never passed on."""
    try:
        return _call(noun, verb, params)
    except HTTPException as exc:
        if exc.status_code == 503:
            raise HTTPException(
                status_code=503,
                detail="Signalbox isn't reachable right now, so the catalogue can't be shown.",
            ) from exc
        if exc.status_code == 504:
            raise HTTPException(
                status_code=504, detail="Signalbox didn't answer in time, so the catalogue can't be shown."
            ) from exc
        raise HTTPException(status_code=502, detail="The catalogue can't be shown right now.") from exc


@router.get("/models/catalog")
async def models_catalog(query: str = "", offset: str = "0") -> Any:
    """The catalogue of models the router could use: the resources list, limited to the router's providers
    (W-6: by default the conversation's provider), with the providers that have nothing loaded named,
    ``_CATALOG_PAGE`` rows at a time. ``query`` is a name or id fragment (a short, plain character set)."""
    if not _MODELS_QUERY.fullmatch(query):
        raise HTTPException(
            status_code=400,
            detail="The search can use letters, numbers, spaces and . _ : / @ + - (80 at most).",
        )
    if not _OFFSET.fullmatch(offset) or int(offset) > _CATALOG_MAX_OFFSET:
        raise HTTPException(status_code=400, detail="That page of the catalogue isn't available.")
    start = int(offset)
    status = _plain_read("module", "action", {"id": "router", "action": "status", "args": {}})
    providers = status.get("providers") if isinstance(status, dict) else None
    if not isinstance(providers, list):
        raise HTTPException(status_code=502, detail="The catalogue can't be shown right now.")
    rows: list[dict[str, Any]] = []
    named = list(dict.fromkeys(str(p) for p in providers))
    unloaded: list[
        str
    ] = []  # W-6: providers with no models in the registry at all, so the page offers a load
    for provider in named:
        found = _catalog_list(provider, query, start + _CATALOG_PAGE + 1)
        rows += found
        if not found and (not query or not _catalog_list(provider, "", 1)):
            unloaded.append(provider)
    rows.sort(
        key=lambda r: (r.get("priority") if isinstance(r.get("priority"), int) else 0, str(r.get("id")))
    )
    page = rows[start : start + _CATALOG_PAGE]
    return {
        "rows": [_catalog_row(r) for r in page],
        "offset": start,
        "more": len(rows) > start + _CATALOG_PAGE,
        "providers": named,  # W-6: the providers the router acts on now (the conversation's, by default)
        "unloaded": unloaded,
    }


def _catalog_list(provider: str, query: str, limit: int) -> list[dict[str, Any]]:
    """One provider's registry rows matching ``query``, at most ``limit``."""
    got = _plain_read(
        "module",
        "action",
        {"id": "resources", "action": "list", "args": {"provider": provider, "query": query, "limit": limit}},
    )
    found = got.get("resources") if isinstance(got, dict) else None
    if not isinstance(found, list):
        raise HTTPException(status_code=502, detail="The catalogue can't be shown right now.")
    return [r for r in found if isinstance(r, dict)]
