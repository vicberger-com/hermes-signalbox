# Models Area (plan 1 of 2: one provider) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for
> tracking.

**Goal:** A GUI-only Models area in the Signalbox dashboard tab: status strip, Models, Subagents, When to switch
and History tabs, working within the provider the main conversation uses.

**Architecture:** Small backend additions in three bundled modules (resources: the short list; router: primary,
keep/back, dollar limit, switch history, rule switches; meter: nothing new, read only). A pure view-model module
`hermes_signalbox/hermes/models_view.py` composes everything the area shows, so the wording rules are
unit-tested without FastAPI. Three read routes in `dashboard/plugin_api.py`; every write goes through the
existing change path (`/change/check` then `/change/apply`, ops `module action` and `module grant`). The front
end is hand-written JS in `dashboard/dist/index.js`, following the existing ModuleScreen patterns.

**Tech Stack:** Python 3.11, SQLite through `ModuleState`, pytest, ruff, mypy, bandit; Hermes plugin SDK in
plain JS (no build step).

**Spec:** `docs/superpowers/specs/2026-12-07-models-area-design.md` (approved by the operator 2026-12-07).

**Out of this plan (plan 2, after its ADR):** writing Hermes's own model, provider and profile settings
(supersedes ADR-0005's allow-list), a primary on another provider, persona subagents on other providers, the
Instances list and Projects (spec 7.6; section 8 "Writing Hermes's settings"). Plan 1 leaves room: the
Settings tab exists with the one sentence "Instances and projects arrive in the next release." and nothing
else.

## Global Constraints

- **No command line anywhere in the area** (spec section 2): no `hermes `, `signalbox `, `/signalbox`,
  `--`, action names (`pin`, `rule_add`, `budget`, ...) or capability ids (`llm.paid`, ...) in any text the
  area shows, errors and empty states included. Task 5 and Task 7 pin this with tests.
- The short list holds **at most 20** models; the 21st is refused with exactly:
  `The list holds 20 models; remove one first.`
- Cost kinds shown: `free`, `subscribed`, `paid`, `self-hosted`. `subscribed` ranks with free and self-hosted
  (no per-use cost) and is gated by `llm.free`; it never counts toward the dollar limit.
- Dollar limit stored as whole **cents per day** (`0` = no paid use through the limit), UTC day, all paid
  spend (main and subagents). After the limit: `free` (stay on free models) or `ask` (block new main turns).
- A subscription answering HTTP 429 is set aside for `subscription_wait_seconds` (default `3600`, range 60 to
  86400) with the reason `limit reached`, instead of `cooldown_seconds`.
- Lights: `green` working; `amber` slow, near quota (≥ 80 %) or no longer offered by its provider; `red`
  failing or set aside (with time to retry); `grey` off. Each light also carries its word.
- Every change the area makes goes through the change path and is undoable where the change path allows.
- Process (AGENTS.md): prework Q&A first, tests before implementation, PRs with green CI, a fresh security
  review before merge, docs updated with the release.

## Review Focus

1. **Adding a paid model with no known price.** Expected: the picker asks for its price per million tokens
   (input and output); without one it cannot be added as paid. Pinned in Task 1.
2. **The limit is reached while requests are running.** Expected: they finish; today's spend shows the real
   total above the limit; no new paid request starts. Pinned in Task 2.
3. **Signalbox API off, or the router, meter or workers stopped.** Expected: each tab says in words what is
   missing, never an error code or a command. Pinned in Tasks 5 and 6.
4. **Removing the primary or a subagent's model.** Expected: refused with one sentence naming each use; the
   page offers a replacement for each use in the same set of pending changes. Pinned in Tasks 1 and 4.
5. **History older than the router's 1000 kept decisions.** Expected: switches are kept in their own table
   (5000 rows), so 30 days of History still shows them. Pinned in Task 3.

---

### Task 0: Prework Q&A and branch

**Files:**
- Create: `docs/qa/25-models-area-prework.md` (from `docs/qa/TEMPLATE-module-prework.md`)

- [ ] **Step 1:** Branch `feat/models-area` from `origin/main` with the design commits from
  `docs/models-area-design` on it.
- [ ] **Step 2:** Fill the template: link the spec and this plan; answer each question from the spec; record
  the decisions it fixed (layout B, `subscribed` as a cost kind, dollar limit in cents, the switch history
  table, rule switches) and cite the router, resources, meter and workers READMEs. Research step per
  AGENTS.md: re-read Hermes's `llm_request` middleware and `api_request_error` kwargs in the installed Hermes
  for changes since v0.23.2; record the version checked.
- [ ] **Step 3:** Commit `docs(models): prework Q&A for the Models area`.

### Task 1: Resources — the short list

**Files:**
- Modify: `src/hermes_signalbox/modules/resources/resources_module.py` (activate: new table and actions;
  `resolve`, `list`, `show` return the effective cost class; `check` covers the new actions)
- Modify: `src/hermes_signalbox/modules/resources/module.toml` (actions; `version = "0.4.0"`)
- Modify: `src/hermes_signalbox/modules/resources/README.md`
- Test: `tests/modules/test_resources.py`

**Interfaces:**
- Produces (module actions, called as `core.run("module", "action", {"id": "resources", ...})`):
  - `listed() -> {"models": [{"id", "provider", "name", "good_at", "cost_kind", "state", "stale": bool,
    "price": {"input": float, "output": float} | None, "limits": dict}], "count": int, "max": 20}`;
    read-only, the model may run it.
  - `list_add(id: str, good_at: str = "", cost_kind: str = "", price_input: str = "", price_output: str = "")
    -> {"listed": id}`; sets the resource's state to `auto`. Empty `cost_kind` means the catalogue's class.
    Prices are USD per million tokens as decimal strings.
  - `list_edit(id, good_at, cost_kind, price_input, price_output) -> {"listed": id}` (empty = unchanged).
  - `list_remove(id: str) -> {"removed": id}`; sets the state to `disabled`.
  - `resolve`, `list`, `show` rows carry `cost_class` = the listing's `cost_kind` when set, else the
    catalogue class.
- New table `listing(id TEXT PK, good_at TEXT, cost_kind TEXT, price_input TEXT, price_output TEXT,
  listed_at TEXT)` (a new table, because `create_table` cannot add columns to an existing one).

- [ ] **Step 1: Write the failing tests** in `tests/modules/test_resources.py`, using the file's `core`
  fixture and `act` helper (import the catalogue first with the file's existing import steps):

```python
def test_list_add_switches_on_and_lists(core):
    act(core, "list_add", id="openrouter/meta/llama-4:free", good_at="general, fast")
    out = act(core, "listed")
    assert out["count"] == 1 and out["max"] == 20
    row = out["models"][0]
    assert (row["good_at"], row["cost_kind"], row["state"]) == ("general, fast", "free", "auto")

def test_good_at_defaults_from_catalogue_tags(core):
    # list_add with good_at="" on a model tagged tools and reasoning: listed() good_at == "tools, reasoning";
    # a later list_edit(good_at="research") wins

def test_twenty_first_is_refused(core):
    # 21 synthetic models through import_file; after 20 list_add calls the 21st raises SignalboxError
    # with str(exc) == "The list holds 20 models; remove one first."

def test_subscribed_overrides_cost_class_in_resolve(core):
    # list_add(..., cost_kind="subscribed"); pool "p" with it, bind main to "p";
    # resolve(consumer="main")["resources"][0]["cost_class"] == "subscribed"

def test_paid_without_price_is_refused(core):
    # an imported model with no cost: list_add(id, cost_kind="paid") raises with
    # "Signalbox doesn't know this model's price, so it can't keep it within your daily limit. "
    # "Enter its price per million tokens."; with price_input="3", price_output="15" it succeeds and
    # listed() shows price == {"input": 3.0, "output": 15.0}

def test_remove_refused_while_in_a_bound_pool(core):
    # model in pool "role-coding" bound to "subagent:coding": list_remove raises; the text contains
    # "used by the Coding subagent"

def test_stale_shows_in_listed(core):
    # a listed model absent from a later applied import: listed()["models"][0]["stale"] is True

def test_check_gives_undo_for_list_actions(core):
    # check("list_add", ...)["undo"] == [{"action": "list_remove", "args": {"id": ...}}];
    # check("list_remove", ...) undo re-adds it with the old good_at, cost_kind and prices
```

- [ ] **Step 2:** Run `python -m pytest tests/modules/test_resources.py -q`. Expected: the new tests FAIL
  (unknown action).
- [ ] **Step 3:** Implement the table and the four actions; register them in `activate` (`listed` in
  `read_only`); add `[actions.*]` manifest entries with plain `meaning` text, `changes_state`, and
  `model = false` for the three writes. In refusals, `subagent:<role>` reads `the <Role> subagent` (first
  letter capitalised) and `main` reads `your main conversation`.
- [ ] **Step 4:** Run `python -m pytest tests/modules/test_resources.py -q`. Expected: PASS, including the
  file's existing `run_contract` test, which validates the manifest.
- [ ] **Step 5:** Commit `feat(resources): short list with good-at, subscribed and operator prices`.

### Task 2: Router — dollar limit, subscription wait, rule switches

**Files:**
- Modify: `src/hermes_signalbox/modules/router/router_module.py`
- Modify: `src/hermes_signalbox/modules/router/engine.py` (`_COST_RANK["subscribed"] = 0`)
- Modify: `src/hermes_signalbox/modules/router/module.toml` (setting `subscription_wait_seconds`; actions)
- Test: `tests/modules/test_router.py`

**Interfaces:**
- Consumes: Task 1 `listed()` (operator prices for unpriced rows); meter `usage(day, provider)` (read the
  row shape in `meter_module._usage_row`).
- Produces:
  - `spend_limit(cents_per_day: int, after: str) -> {"cents_per_day": int, "after": "free" | "ask"}`;
    `0 <= cents_per_day <= 10_000_000`.
  - `spend() -> {"cents_today": int, "cents_per_day": int, "after": str, "reached": bool, "unpriced": int}`,
    read-only.
  - `rules_set(quota: bool, failure: bool) -> {"quota": bool, "failure": bool}`: the rule 1 and rule 3
    switches (both default true). `quota` off: a quota cool-down does not apply to the pinned primary.
    `failure` off: errors count as attempts but cool nothing down.
  - `_paid_ok(consumer, tier)`: when `cents_per_day > 0`, paid is allowed iff `llm.paid` is granted and
    `cents_today < cents_per_day` (and the old request budget only when it is above 0); the tier rule is not
    required. When `cents_per_day == 0`, the old behaviour is unchanged.
  - The turn gate is registered always; it blocks only when `hard_stop` is true (old behaviour) or when
    `after == "ask"` and the limit is reached, with the message `Today's paid limit is reached. Raise it in
    Signalbox to continue on paid models.`

- [ ] **Step 1: Write the failing tests** with the file's `core`, `Clock`, `rt`, `res`, `route` and `fail`
  helpers. Seed meter usage the way `tests/modules/test_meter.py` does (through its response hook).

```python
def test_dollar_limit_allows_paid_until_reached(core):
    # grant llm.paid; spend_limit(500, "free"); usage $4.99 today on openrouter/paid/big:
    # a T5 request routes to the paid model; after usage reaches $5.01 it routes free;
    # spend()["reached"] is True and spend()["cents_today"] == 501

def test_limit_counts_subagents_and_operator_prices(core):
    # usage includes a subagent's paid row and an unpriced row for a listed model priced 3/15 per million:
    # cents_today includes both

def test_after_ask_blocks_new_main_turns(core):
    # spend_limit(100, "ask"), limit reached: the gate returns the exact message above

def test_subscription_429_waits_configured_seconds(core):
    # a subscribed listed model fails with 429: cool-down until == now + 3600, reason "limit reached";
    # with [modules.router] subscription_wait_seconds = 600, until == now + 600

def test_quota_rule_off_keeps_the_primary(core):
    # rules_set(quota=False, failure=True): meter.exhausted for the pinned primary does not move routing

def test_failure_rule_off_does_not_cool(core):
    # rules_set(quota=True, failure=False): a 429 leaves no cool-down row

def test_check_spend_limit_warns_and_undoes(core):
    # check("spend_limit", '{"cents_per_day": 500, "after": "free"}') has a "warning" finding with message
    # "Paid models may now be used, up to $5.00 a day. They cost money."; its undo restores the old values
```

- [ ] **Step 2:** Run `python -m pytest tests/modules/test_router.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement. Cache today's cents for 30 s, as the meter caches its quotas; compute from meter
  usage rows whose resource resolves to `paid`, adding tokens × the listing price for rows the meter marks
  unpriced. Keep the existing lock around choice and charge.
- [ ] **Step 4:** Run `python -m pytest tests/modules/test_router.py tests/modules/test_meter.py -q`.
  Expected: PASS, every existing router test included.
- [ ] **Step 5:** Commit `feat(router): daily dollar limit, subscription wait and rule switches`.

### Task 3: Router — primary, keep, back, strip and switch history

**Files:**
- Modify: `src/hermes_signalbox/modules/router/router_module.py`, `module.toml`, `README.md`
- Test: `tests/modules/test_router.py`

**Interfaces:**
- Produces:
  - `primary_set(id: str) -> {"primary": id}`: stores kv `primary`, pins `main` to it, clears kv `kept`.
  - `keep(id: str) -> {"kept": id}`: pins `main` to `id`, kv `kept` = id.
  - `back() -> {"primary": id}`: pins `main` to the primary, clears the primary's cool-down and `kept`.
  - `strip() -> {"primary": str, "current": str, "code": str, "since": str, "until": str}`, read-only.
    `code` is one of `in_use`, `quota`, `limit_reached`, `failing`, `paid_not_allowed`, `kept`,
    `no_primary`. Sentences are Task 5's job, not this one's.
  - Table `switches(id TEXT PK, at TEXT, consumer TEXT, from_id TEXT, to_id TEXT, code TEXT,
    cost_class TEXT)`: a row written in `_record` when a consumer's chosen model differs from its previous
    choice; the newest 5000 kept.
  - `history(since: int, until: int) -> {"switches": [{"at", "consumer", "from", "to", "code"}],
    "from": str}`, read-only.

- [ ] **Step 1: Write the failing tests:**

```python
def test_primary_in_use(core):
    # primary_set("openrouter/free/long:free"); route once;
    # strip()["current"] == that id and strip()["code"] == "in_use"

def test_quota_moves_off_primary_and_strip_says_why(core):
    # meter.exhausted for the primary's scope: the next route chooses another model;
    # strip()["code"] == "quota" and strip()["until"] is the end of the quota period

def test_keep_and_back(core):
    # after a quota switch: keep(current) -> strip()["code"] == "kept";
    # back() -> the next route is on the primary and its cool-down row is gone

def test_switch_rows_survive_decision_pruning(core):
    # 1200 routed requests alternating between two models: history(...) still lists every switch;
    # the decisions table holds at most KEEP_DECISIONS + PRUNE_SLACK rows

def test_check_primary_set_undo(core):
    # check("primary_set", ...) undo restores the old primary, or clears it when there was none
```

- [ ] **Step 2:** Run `python -m pytest tests/modules/test_router.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement. `strip` reads the newest `main` decision and the primary's cool-down row.
- [ ] **Step 4:** Run `python -m pytest tests/modules/test_router.py -q`. Expected: PASS.
- [ ] **Step 5:** Commit `feat(router): primary, keep and back, with a kept switch history`.

### Task 4: Changes the page sends, as ordered sets

**Files:**
- Create: `src/hermes_signalbox/hermes/models_changes.py`
- Test: `tests/core/test_models_changes.py`

**Interfaces:**
- Produces pure functions. Each returns the ordered list of change-path requests the page sends, each
  `{"op": "module action", "args": {"id": <module>, "action": <name>, "args": {...}}}` or
  `{"op": "module grant", "args": {"id": "router", "capability": "llm.paid"}}`:
  - `add_subagent(name: str, purpose: str, model_id: str, existing_pools: set[str]) -> list[dict]`:
    resources `pool_create(name="role-<name>")` (skipped when present), `pool_add`,
    `bind(consumer="subagent:<name>", pool="role-<name>")`, then workers
    `role_set(name, description=purpose, tier="T5", max_minutes=60)`.
  - `change_subagent_model(name: str, old_id: str, new_id: str) -> list[dict]`.
  - `set_spending(cents_per_day: int, after: str, paid_granted: bool) -> list[dict]`: the grant first when
    `cents_per_day > 0` and not yet granted, then `spend_limit`.
  - `replace_and_remove(model_id: str, uses: list[str], replacements: dict[str, str]) -> list[dict]`: for
    each use (`primary` or `subagent:<name>`) its change (`primary_set`, or `change_subagent_model`), then
    `list_remove`.

- [ ] **Step 1: Write the failing tests** asserting the exact lists for: a new subagent `coding` on
  `openrouter/qwen/qwen3-coder:free` with no existing pool; changing its model; `set_spending(500, "free",
  False)` (grant, then limit); `replace_and_remove` of the primary with a replacement (`primary_set`, then
  `list_remove`); and `replace_and_remove` with a use missing from `replacements` raising `ValueError`.
- [ ] **Step 2:** Run `python -m pytest tests/core/test_models_changes.py -q`. Expected: FAIL (no module).
- [ ] **Step 3:** Implement. Role names follow workers' `_NAME` pattern `[a-z][a-z0-9_-]{0,31}`; others raise
  `ValueError("A subagent name uses lower-case letters, digits, - and _.")`.
- [ ] **Step 4:** Run the test file. Expected: PASS.
- [ ] **Step 5:** Commit `feat(dashboard): subagent and spending changes as ordered sets`.

### Task 5: The Models view-model

**Files:**
- Create: `src/hermes_signalbox/hermes/models_view.py` (kept apart from `dashboard.py`, already 938 lines)
- Test: `tests/core/test_models_view.py`

**Interfaces:**
- Consumes: Task 1 `listed()`, Task 2 `spend()`, Task 3 `strip()` and `history()`, meter `quotas()`, workers
  `roles()` and `ledger(state="running")`, resources `pools()`, change-path `list`. Any input may be a
  `SignalboxError` instance (a failed read, as `plugin_api._read` returns it).
- Produces:
  - `models_area(*, listed, strip, spend, quotas, roles, running, pools, now: datetime) -> dict` with keys
    `strip`, `models`, `subagents`, `rules`, `notes`.
  - `models_history(*, history, changes, period: str, now: datetime) -> dict` with key `rows`.
  - Model row fields: `id`, `name`, `primary: bool`, `good_at`, `provider`, `cost`, `light`, `light_word`,
    `today`, `uses: list[str]`. Rules: four entries keyed `quota`, `deep_work`, `failure`, `spending`, each
    with `on`, `parts`, `last_acted`, `blocked_by` (a sentence, or empty).
- Deferred to plan 2 (final review F4): History rows carry no cost; spec section 7.5's "its cost where the meter priced it" lands in plan 2.

- [ ] **Step 1: Write the failing tests**, one per behaviour:

```python
def test_strip_sentences():
    # code in_use -> "your primary · in use"
    # code quota  -> "Gemini 2.5 Flash quota used up, on DeepSeek V3 (free) until 17:00" (local time)
    # code failing -> "Gemini 2.5 Flash failing, on DeepSeek V3 for 1 min"
    # code limit_reached (subscription) -> "Claude subscription limit reached, on <model> for now"
    # a running research child -> a second line "Research subagent working on Claude Sonnet 4.5 · 4 min",
    # with no actions on that line

def test_lights():
    # green; amber at 80 % of quota; amber when stale ("no longer offered by openrouter");
    # red when cooling, word "retry in 4 min"; grey when off

def test_rules_blocked_by_in_words():
    # no quota on the primary -> quota rule blocked_by == "Your primary has no quota set, so this rule can't act."
    # meter stopped -> spending rule blocked_by == "The meter is stopped, so today's spend is unknown."

def test_spending_rule_starts_from_what_is_in_effect():
    # spec 9 "Existing installs": no llm.paid grant, or no rule, or a request budget of 0, and no dollar
    # limit -> spending rule on == False with $0; paid possible through the old controls and no dollar limit
    # -> on == True, amount empty, blocked_by == "Enter a daily amount to apply this rule."; an old request
    # budget above 0 together with a dollar limit -> the rule's help says "A limit on paid requests set
    # earlier also still applies."

def test_api_off_shows_words():
    # every input a SignalboxError("Signalbox API is off: set [api] enabled = true"):
    # notes == ["Signalbox isn't reachable right now, so this page can't show your models."]

def test_no_command_text_anywhere():
    # json.dumps of models_area and models_history, from a rich fixture and from all-error inputs, contains
    # none of: "hermes ", "signalbox ", "/signalbox", "--", "llm.paid", "llm.free", "rule_add", "pin",
    # "budget", "[api]"

def test_history_rows():
    # switches plus change records: newest first, each with when, "from → to", the why sentence, how long
    # it lasted, and the undo id when the change record has one
```

- [ ] **Step 2:** Run `python -m pytest tests/core/test_models_view.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement. All sentences live in one table of templates at the top of the file, so the
  wording is reviewable in one place. Error inputs never pass their own text through.
- [ ] **Step 4:** Run the test file. Expected: PASS.
- [ ] **Step 5:** Commit `feat(dashboard): Models area view-model with plain-language rules`.

### Task 6: Dashboard routes

**Files:**
- Modify: `dashboard/plugin_api.py`
- Test: `tests/integration/test_dashboard_api.py`

**Interfaces:**
- Consumes: Task 5 functions.
- Produces: `GET /models` → `models_area(...)`; `GET /models/history?period=24h|7d|30d` →
  `models_history(...)`; `GET /models/catalog?query=<text>&offset=<n>` → resources `list` limited to the
  router's providers, 50 rows, each with `id`, `name`, `provider`, `cost_class`, `context`, `priced: bool`.
  No new write route: writes use `/change/check` and `/change/apply` (ops `module action` and
  `module grant`, already in `_PAGE_CHANGES`).

- [ ] **Step 1: Write the failing tests:** each route answers 200 with the view's keys; a `query` longer
  than 80 characters or with characters outside `[A-Za-z0-9 ._:/@+-]` answers 400; a `period` outside the
  three answers 400; with the API off, `/models` still answers 200 with Task 5's note (not 503).
- [ ] **Step 2:** Run `python -m pytest tests/integration/test_dashboard_api.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement with `_read` for every input, so a failed read becomes a note.
- [ ] **Step 4:** Run the test file. Expected: PASS.
- [ ] **Step 5:** Commit `feat(dashboard): Models area routes`.

### Task 7: The Models area page

**Files:**
- Modify: `dashboard/dist/index.js`, `dashboard/dist/style.css`, `dashboard/manifest.json` (`version`)
- Test: `tests/core/test_models_page_text.py`

**Interfaces:**
- Consumes: Task 6 routes; Task 4 change sets (written again in JS as the same ordered lists; the Python
  module is the reference).
- Produces: address `#models` (first area; the module list stays where it is), components `ModelsArea`,
  `StatusStrip`, `ModelsTab`, `SubagentsTab`, `RulesTab`, `HistoryTab`, `SettingsTab`, all between the markers
  `// --- models area ---` and `// --- end models area ---`.

- [ ] **Step 1: Write the failing test** `test_models_page_text.py`: the marked section of `index.js` exists;
  it contains none of the strings in Task 5's no-command test; each of the five tab labels (`Models`,
  `Subagents`, `When to switch`, `History`, `Settings`) appears; `fromAddress` maps `#models`; the JS change
  lists for Task 4's four cases (written as JSON literals in the JS, tagged `/* case: <name> */`) equal
  what `models_changes` returns.
- [ ] **Step 2:** Run `python -m pytest tests/core/test_models_page_text.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement with the existing helpers (`api`, `useLoad`, `Confirm`, the pending-change list,
  `runChecks`, `applyChecks`, `undoChange`).
  - Strip: Back now and Keep on the main line only, never on the subagent line.
  - Models tab: the table as in spec 7.2; Make primary per row; Add a model over `/models/catalog`, asking
    for prices when `priced` is false and the kind is paid; a row menu (good-at, cost kind, a quota for a
    subscribed model through meter `quota_add`, Remove with a replacement for each use).
  - Subagents tab: rows, Change, Add a subagent.
  - When to switch: four sentences with switches and clickable values; under rule 2, "Hermes decides when to
    hand research off; Signalbox will decide from a later release."; Add a rule offers only these four.
  - History: 24 hours, 7 days, 30 days; Undo where the change record has one.
  - Settings: the one sentence from "Out of this plan".
  - Lights carry their word; every control works by keyboard.
- [ ] **Step 4:** Run the test; then in the signalbox-test VM (restore `clean-hermes`, install the branch's
  commit with `--ref <full SHA>`, enable the API, grant the modules) go through: make a primary; add a model;
  add a 21st (refused); set $1 a day with "stay on free"; force a free fallback with a meter quota of 1
  request on the primary; Keep; Back now; add a Coding subagent; check History shows each. Record what was
  seen in `docs/qa/25-models-area-prework.md` under "Acceptance".
- [ ] **Step 5:** Commit `feat(dashboard): the Models area`.

### Task 8: Docs, review and release notes

**Files:**
- Modify: `docs/USER-GUIDE.md` (a new section "The Models area", in GUI words, no commands), the router and
  resources READMEs (new actions, settings, tables, log events), `docs/MODULES.md` and `CHANGELOG.md`
- Create: `docs/qa/26-models-area-security-review.md`

- [ ] **Step 1:** Update the docs. The command-line reference keeps every new action with its arguments.
- [ ] **Step 2:** Run the fresh security review AGENTS.md requires (a new subagent given the diff and the
  threat table), covering: paid gating with the dollar limit, the always-registered gate, the grant bundled
  with the limit, the new routes' input checks, and model names shown on the page (text injection). Record
  findings and dispositions.
- [ ] **Step 3:** Run `python -m pytest -q`, `ruff check .`, `ruff format --check .`, `mypy`, and
  `bandit -r src dashboard -q`. Expected: all clean.
- [ ] **Step 4:** Commit `docs(models): user guide, references and security review`; open the PR.
