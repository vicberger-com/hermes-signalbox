"""The dashboard backend (``dashboard/plugin_api.py``) under real FastAPI (H1 D-22, C-18 #116 #117).

Runs in the ``hermes-integration`` CI job, whose environment is Hermes's own (FastAPI, Starlette and httpx
come from Hermes's lock); skipped where FastAPI is not installed.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from typing import Any

import pytest

if os.environ.get("SIGNALBOX_REQUIRE_HERMES") == "1":  # the CI job that installs Hermes: never skip there
    import fastapi
    from fastapi.testclient import TestClient
else:
    fastapi = pytest.importorskip("fastapi", reason="FastAPI is not installed")
    pytest.importorskip("httpx", reason="httpx is not installed")
    from fastapi.testclient import TestClient

PLUGIN_API = Path(__file__).resolve().parents[2] / "dashboard" / "plugin_api.py"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("signalbox_dashboard_api_under_test", PLUGIN_API)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("SIGNALBOX_DATA_DIR", str(tmp_path / "data"))  # no daemon there: the API is "off"
    app = fastapi.FastAPI()
    app.include_router(_load().router, prefix="/api/plugins/signalbox")
    return TestClient(app)


def test_d22_a_read_route_reports_the_api_off_as_503(client: TestClient) -> None:
    r = client.get("/api/plugins/signalbox/modules")
    assert r.status_code == 503 and "enabled = true" in r.json()["detail"]


@pytest.mark.parametrize("path", ["/core", "/screen/router", "/modules/router/actions/status"])
def test_h6_wp3_the_screen_routes_exist_and_report_the_api_off_as_503(client: TestClient, path: str) -> None:
    """Real FastAPI: each new route is reached (not shadowed by another) and says why it has no data."""
    r = client.get("/api/plugins/signalbox" + path)
    assert r.status_code == 503 and "enabled = true" in r.json()["detail"], path


@pytest.mark.parametrize("path", ["/screen/Bad-Name", "/modules/router/actions/Bad%20Name", "/screen/a"])
def test_h6_wp3_screen_route_names_are_validated_before_any_call(client: TestClient, path: str) -> None:
    assert client.get("/api/plugins/signalbox" + path).status_code == 400


@pytest.mark.parametrize(
    "path",
    ["/modules/Bad-Name", "/panel/router/..%2Fx", "/modules/a"],
)
def test_d22_path_parameters_are_validated(client: TestClient, path: str) -> None:
    assert client.get("/api/plugins/signalbox" + path).status_code in (400, 404)


def test_d22_only_activate_and_deactivate_are_lifecycle_verbs(client: TestClient) -> None:
    assert client.post("/api/plugins/signalbox/modules/router/remove").status_code == 404
    assert client.get("/api/plugins/signalbox/report/secrets").status_code == 404
    assert client.get("/api/plugins/signalbox/inbox?state=bogus").status_code == 400
    assert client.post("/api/plugins/signalbox/inbox/not-hex/ack").status_code == 400


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
@pytest.mark.parametrize(
    "path", ["/modules/router/deactivate", "/inbox/0123456789abcdef/ack", "/inbox/ack_all"]
)
def test_c18_a_write_another_page_sent_is_refused(client: TestClient, site: str, path: str) -> None:
    r = client.post("/api/plugins/signalbox" + path, headers={"Sec-Fetch-Site": site})
    assert r.status_code == 403


@pytest.mark.parametrize("headers", [{"Sec-Fetch-Site": "same-origin"}, {"Sec-Fetch-Site": "none"}, {}])
def test_c18_the_dashboards_own_writes_still_reach_signalbox(
    client: TestClient, headers: dict[str, str]
) -> None:
    # Past the page check the request reaches the (absent) daemon: 503, not 403.
    r = client.post("/api/plugins/signalbox/modules/router/deactivate", headers=headers)
    assert r.status_code == 503


def test_s3_3_every_sec_fetch_site_value_is_checked(client: TestClient) -> None:
    # Two values, one of them cross-site: Hermes's own gate checks all of them, so does the plugin.
    r = client.post(
        "/api/plugins/signalbox/modules/router/deactivate",
        headers=[("Sec-Fetch-Site", "none"), ("Sec-Fetch-Site", "cross-site")],
    )
    assert r.status_code == 403


def test_h5_wp3_mode_route_with_the_real_fastapi(client: TestClient) -> None:
    """The mode route is matched before the generic lifecycle route, validates its body, is refused for
    another page, and serves the static labels with the API off."""
    base = "/api/plugins/signalbox"
    assert client.post(base + "/modules/router/mode", json={"mode": "always"}).status_code == 400
    assert client.post(base + "/modules/router/mode", content=b"not json").status_code == 400
    assert client.post(base + "/modules/Bad..Id/mode", json={"mode": "auto"}).status_code in (400, 404)
    crossed = client.post(
        base + "/modules/router/mode", json={"mode": "auto"}, headers={"Sec-Fetch-Site": "cross-site"}
    )
    assert crossed.status_code == 403
    assert client.post(base + "/modules/router/mode", json={"mode": "auto"}).status_code == 503  # API off
    labels = client.get(base + "/labels")
    assert labels.status_code == 200 and "hermes.hooks" in labels.json()["capabilities"]


# --- the Models area routes (Task 6) ---------------------------------------------------------------
_BASE = "/api/plugins/signalbox/models"


class _FakeCore:
    """Stands in for the control API: records each call and answers from ``replies`` (else a failure)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.replies: dict[tuple[str, str], Any] = {}
        self.providers: list[str] = ["openrouter"]
        self.rows: dict[str, list[dict[str, Any]]] = {}
        self.module: Any = None  # the loaded plugin module, to swap ``_call`` again

    def __call__(self, noun: str, verb: str, params: dict[str, Any]) -> Any:
        self.calls.append((noun, verb, params))
        if (noun, verb) == ("module", "action"):
            action = (params["id"], params["action"])
            if action == ("router", "status"):
                return {"providers": self.providers, "consumer": "main"}
            if action == ("resources", "list"):
                args = params["args"]
                rows = self.rows.get(args.get("provider", ""), [])
                query = args.get("query", "").lower()
                rows = [r for r in rows if query in r["id"].lower() or query in r["name"].lower()]
                page = rows[args.get("offset", 0) : args.get("offset", 0) + args["limit"]]
                return {"resources": page, "count": len(page), "offset": args.get("offset", 0)}
            quiet: dict[tuple[str, str], Any] = {
                ("resources", "listed"): {"models": [], "count": 0, "max": 20},
                ("router", "strip"): {"primary": "", "current": "", "code": "", "since": "", "until": ""},
                ("router", "spend"): {"cents_today": 0, "cents_per_day": 0, "after": "free",
                                      "reached": False, "unpriced": 0},
                ("meter", "quotas"): {"quotas": []},
                ("workers", "roles"): {"roles": []},
                ("workers", "ledger"): {"runs": []},
                ("resources", "pools"): {"pools": []},
                ("router", "history"): {"switches": [], "from": ""},
            }  # fmt: skip
            return self.replies.get(action, quiet[action])
        if (noun, verb) == ("module", "show"):
            return self.replies.get(("show", params["id"]), {"granted": []})
        if (noun, verb) == ("change", "list"):
            return {"changes": []}
        raise AssertionError(f"unexpected call {noun} {verb}")


@pytest.fixture
def models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, _FakeCore]:
    monkeypatch.setenv("SIGNALBOX_DATA_DIR", str(tmp_path / "data"))
    module = _load()
    fake = _FakeCore()
    fake.module = module
    monkeypatch.setattr(module, "_call", fake)
    app = fastapi.FastAPI()
    app.include_router(module.router, prefix="/api/plugins/signalbox")
    return TestClient(app), fake


def _res(n: int, provider: str = "openrouter", **more: Any) -> dict[str, Any]:
    row = {"id": f"{provider}/m{n:03d}", "name": f"Model {n}", "provider": provider, "cost_class": "free",
           "priced": False, "limits": {"context": 1000 + n}, "state": "auto", "tags": []}  # fmt: skip
    return {**row, **more}


def test_models_area_answers_200_with_the_views_keys_and_reads_every_input(
    models: tuple[TestClient, _FakeCore],
) -> None:
    client, fake = models
    fake.replies[("show", "router")] = {"granted": ["llm.paid", "llm.free"]}
    r = client.get(_BASE)
    assert r.status_code == 200
    assert set(r.json()) == {"strip", "models", "subagents", "pool_names", "rules", "notes"}
    actions = {(p["id"], p["action"]) for n, v, p in fake.calls if (n, v) == ("module", "action")}
    assert actions >= {
        ("resources", "listed"), ("router", "strip"), ("router", "spend"), ("meter", "quotas"),
        ("workers", "roles"), ("workers", "ledger"), ("resources", "pools"), ("router", "status"),
        ("router", "history"),
    }  # fmt: skip
    ledger = next(p for n, v, p in fake.calls if p.get("action") == "ledger")
    assert ledger["args"]["state"] == "running"
    hist = next(p for n, v, p in fake.calls if p.get("action") == "history")["args"]
    assert 86390 <= hist["until"] - hist["since"] <= 86410  # the last 24 hours, for "last acted"


@pytest.mark.parametrize(("granted", "known"), [(["llm.paid"], True), ([], True), (None, False)])
def test_models_area_passes_paid_granted_from_the_router_grants_never_a_guess(
    models: tuple[TestClient, _FakeCore], monkeypatch: pytest.MonkeyPatch, granted: Any, known: bool
) -> None:
    client, fake = models
    seen: dict[str, Any] = {}
    import hermes_signalbox.hermes.models_view as view

    real = view.models_area

    def spy(**kw: Any) -> Any:
        seen.update(kw)
        return real(**kw)

    monkeypatch.setattr(view, "models_area", spy)
    fake.replies[("show", "router")] = {"granted": granted} if granted is not None else {"status": "x"}
    assert client.get(_BASE).status_code == 200
    if known:
        assert seen["paid_granted"] is (granted == ["llm.paid"])
    else:
        assert seen["paid_granted"] is None
    assert isinstance(seen["router"], dict) and seen["history"] is not None


def test_models_area_with_the_api_off_is_200_with_the_note_not_503(client: TestClient) -> None:
    r = client.get(_BASE)
    assert r.status_code == 200
    assert r.json()["notes"] == ["Signalbox isn't reachable right now, so this page can't show your models."]
    assert "enabled = true" not in r.text


@pytest.mark.parametrize("period", ["24h", "7d", "30d"])
def test_models_history_answers_200_for_each_period(
    models: tuple[TestClient, _FakeCore], period: str
) -> None:
    client, fake = models
    r = client.get(_BASE + "/history", params={"period": period})
    assert r.status_code == 200 and set(r.json()) == {"rows", "notes"}
    hist = next(p for n, v, p in fake.calls if p.get("action") == "history")["args"]
    days = {"24h": 1, "7d": 7, "30d": 30}[period]
    assert abs((hist["until"] - hist["since"]) - days * 86400) <= 10
    assert ("change", "list") in {(n, v) for n, v, _ in fake.calls}


@pytest.mark.parametrize("period", ["today", "year", "", "24H", "7d%20", "1d"])
def test_models_history_refuses_any_other_period_with_400(
    models: tuple[TestClient, _FakeCore], period: str
) -> None:
    client, fake = models
    r = client.get(_BASE + "/history", params={"period": period})
    assert r.status_code == 400
    assert r.json()["detail"] == "Choose 24 hours, 7 days or 30 days."  # models_view.T["bad_period"]
    assert fake.calls == []


def test_models_history_with_the_api_off_is_200_with_the_note(client: TestClient) -> None:
    r = client.get(_BASE + "/history", params={"period": "7d"})
    assert r.status_code == 200 and r.json()["rows"] == [] and len(r.json()["notes"]) == 1


def test_models_catalog_rows_are_limited_to_the_routers_providers_and_50_with_the_fields(
    models: tuple[TestClient, _FakeCore],
) -> None:
    client, fake = models
    fake.providers = ["openrouter"]
    fake.rows = {
        "openrouter": [_res(i, priced=(i % 2 == 0), cost_class="paid" if i % 2 == 0 else "free")
                       for i in range(120)],
        "other": [_res(1, "other")],
    }  # fmt: skip
    r = client.get(_BASE + "/catalog")
    assert r.status_code == 200
    body = r.json()
    assert len(body["rows"]) == 50
    assert set(body["rows"][0]) == {"id", "name", "provider", "cost_class", "context", "priced"}
    assert {x["provider"] for x in body["rows"]} == {"openrouter"}
    first = body["rows"][0]
    assert first["context"] == 1000 and first["priced"] is True and first["cost_class"] == "paid"
    assert isinstance(body["rows"][1]["priced"], bool) and body["rows"][1]["priced"] is False
    second = client.get(_BASE + "/catalog", params={"offset": 50}).json()
    assert second["rows"][0]["id"] == "openrouter/m050" and len(second["rows"]) == 50
    last = client.get(_BASE + "/catalog", params={"offset": 100}).json()
    assert len(last["rows"]) == 20 and last["more"] is False and body["more"] is True


def test_models_catalog_with_several_providers_merges_them_and_never_leaves_the_list(
    models: tuple[TestClient, _FakeCore],
) -> None:
    client, fake = models
    fake.providers = ["openrouter", "google"]
    fake.rows = {"openrouter": [_res(1)], "google": [_res(2, "google")], "other": [_res(3, "other")]}
    rows = client.get(_BASE + "/catalog").json()["rows"]
    assert {r["provider"] for r in rows} == {"openrouter", "google"}


def test_models_catalog_passes_the_query_to_the_search_and_limits_the_rows(
    models: tuple[TestClient, _FakeCore],
) -> None:
    client, fake = models
    fake.rows = {"openrouter": [_res(1), _res(2, name="Qwen Coder")]}
    rows = client.get(_BASE + "/catalog", params={"query": "qwen"}).json()["rows"]
    assert [r["name"] for r in rows] == ["Qwen Coder"]
    listed = next(p for n, v, p in fake.calls if p.get("action") == "list")["args"]
    assert listed["query"] == "qwen" and listed["provider"] == "openrouter" and listed["limit"] <= 1000


@pytest.mark.parametrize(
    "query",
    ["x" * 81, "a;b", "a$b", "a|b", "a`b", "<b>", "a\\b", "a\nb", "ä", "a'b", 'a"b', "a%b", "a&b", "a?b"],
)
def test_models_catalog_refuses_a_bad_query_with_400_before_any_call(
    models: tuple[TestClient, _FakeCore], query: str
) -> None:
    client, fake = models
    assert client.get(_BASE + "/catalog", params={"query": query}).status_code == 400
    assert fake.calls == []


@pytest.mark.parametrize("query", ["", "x" * 80, "Az09 ._:/@+-", "qwen/qwen3-coder:free", "a+b@c"])
def test_models_catalog_accepts_the_allowed_queries(models: tuple[TestClient, _FakeCore], query: str) -> None:
    client, _ = models
    assert client.get(_BASE + "/catalog", params={"query": query}).status_code == 200


def test_w6_models_catalog_names_the_providers_and_those_with_nothing_loaded(
    models: tuple[TestClient, _FakeCore],
) -> None:
    client, fake = models
    fake.providers = ["nous"]
    fake.rows = {"openrouter": [_res(1)]}
    body = client.get(_BASE + "/catalog").json()
    assert body["rows"] == [] and body["providers"] == ["nous"] and body["unloaded"] == ["nous"]
    fake.providers = ["openrouter"]
    searched = client.get(_BASE + "/catalog", params={"query": "nothing-like-this"}).json()
    assert searched["rows"] == [] and searched["unloaded"] == []  # loaded, the search just matches nothing
    fake.providers = []
    assert client.get(_BASE + "/catalog").json() == {"rows": [], "offset": 0, "more": False, "providers": [],
                                                     "unloaded": []}  # fmt: skip


@pytest.mark.parametrize("offset", ["-1", "abc", "1.5", "", "950", "100001", "99999999999999999999"])
def test_models_catalog_refuses_a_bad_offset_with_400(
    models: tuple[TestClient, _FakeCore], offset: str
) -> None:
    client, fake = models
    assert client.get(_BASE + "/catalog", params={"offset": offset}).status_code == 400
    assert fake.calls == []


def test_models_catalog_errors_are_plain_words_without_the_cores_text(
    models: tuple[TestClient, _FakeCore], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, fake = models
    core_text = "sqlite3.OperationalError: no such table r_resources; run `signalbox x`"

    def failing(noun: str, verb: str, params: dict[str, Any]) -> Any:
        raise fastapi.HTTPException(status_code=400, detail=core_text)

    monkeypatch.setattr(fake.module, "_call", failing)
    r = client.get(_BASE + "/catalog")
    assert r.status_code >= 400
    text = r.text
    assert "sqlite" not in text and "signalbox x" not in text and "`" not in text
    assert "can't" in text or "isn't" in text


def test_models_catalog_with_the_api_off_answers_in_plain_words(client: TestClient) -> None:
    r = client.get(_BASE + "/catalog")
    assert r.status_code == 503
    assert "enabled = true" not in r.text and "[api]" not in r.text
    assert "isn't reachable" in r.json()["detail"]


def test_models_has_no_write_route(client: TestClient) -> None:
    for path in ("", "/history", "/catalog"):
        assert client.post(_BASE + path).status_code in (404, 405)
