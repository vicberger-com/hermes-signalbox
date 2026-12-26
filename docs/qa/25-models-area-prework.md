# Pre-work Q&A: Models area, plan 1 of 2 (one provider)

Date: 2026-12-07. Previous phase: H6 (operator validation surfaces, shipping as v1.2.0), last tag v1.1.0.
Branch `feat/models-area`.

Specification (authority): [2026-12-07-models-area-design.md](../superpowers/specs/2026-12-07-models-area-design.md),
approved by the operator on 2026-12-07. Plan: [2026-12-07-models-area.md](../superpowers/plans/2026-12-07-models-area.md).

This phase (plan 1) builds the Models area of the Signalbox dashboard tab: a status strip and the tabs Models,
Subagents, When to switch and History, working inside the one provider the main conversation uses.

**Plan 1 narrows the spec's piece 1 to one provider.** The spec (7.6, 8 "Writing Hermes's settings", 9) also
describes Instances and Projects (G9), writes of Hermes's own model, provider and profile settings, a primary on
another provider and persona subagents on other providers. The plan's "Out of this plan" paragraph defers all of
that to plan 2, behind a new ADR that supersedes ADR-0005's allow-list. The operator reviewed the plan with that
split and chose how to execute it on 2026-12-07. Until plan 2, "primary" is applied through the router's pin only,
within the main conversation's provider; Hermes's own model setting is not written. Plan 1 leaves a Settings tab
with one sentence: "Instances and projects arrive in the next release."

Answer every question. Take the recommended option, mark it **default accepted**, and continue. Only items that
match a stop condition in `AGENTS.md` go to `BLOCKERS.md`. No item here does.

## Decisions the spec fixed

These are the operator's decisions; this phase accepts them and does not reopen them.

| Decision | What was fixed | Where |
|---|---|---|
| Layout B | A status strip, then four tabs (Models, Subagents, When to switch, History), Settings last. The Models tab comes first because the page also carries other areas | spec 7, 8 |
| `subscribed` as a cost kind | New fourth kind next to `free`, `paid`, `self-hosted`. It ranks with free and self-hosted, is gated by `llm.free`, counts against its own quota and never against the dollar limit. Its allowance is not readable, so "runs out" means the provider answered HTTP 429 ("limit reached") | spec 6, 7.4 rule 1; plan Global Constraints |
| Dollar limit in cents | The spending limit is stored as whole cents per day (`0` = no paid use through the limit), UTC day, all paid spend of main and subagents together. After the limit: stay on free models, or stop and ask (blocks new main turns only). Requests already running finish and may overshoot; the rule shows the real spend. It replaces the paid request count, the per-size rule and the separate grant in the GUI; an old count set from the command line stays as an extra ceiling | spec 7.4 rule 4, 9; plan Global Constraints (cents, UTC day) |
| Switch history table | Every switch is kept in its own table (5 000 rows), because the router keeps only its last 1 000 decisions and History must cover 30 days. Each row carries a structured, plain-language reason, and what the operator changed in the area appears there too, with Undo where the change path allows | spec 7.5, 9; plan Review Focus 5 (5 000 rows) |
| Rule switches | Four rules (quota, deep work, failure, spending), each a sentence with an on/off switch and clickable values, each showing when it last acted. An off rule leaves the router's current behaviour for that case. Add a rule offers only these four | spec 7.4 |
| Short list | At most 20 models, refused with exactly "The list holds 20 models; remove one first." A paid model with no known price cannot be added as paid until a price per million tokens is entered | spec 7.2, 7.4; plan Global Constraints (the 20-model limit and its exact refusal text) |
| Primary and strip | Make primary applies at the next request through the router's pin (within the conversation's provider). Hand-offs to a subagent are shown on a second line, not switched. Back now and Keep act on the main line only. Removing or turning off a model in use is refused with one sentence naming each use and a picker for each replacement, in the same change | spec 7.1, 7.2; plan Review Focus 4 |
| No command line in the GUI | No command text, action names or capability ids anywhere in the area, errors and empty states included. Permissions are granted inside the change that needs them, described in words ("lets the router use paid models, up to $5 a day") | spec 2, 9 |
| Existing installs | Nothing is rewritten on upgrade. The Spending rule starts from what is in effect: off at $0 if paid use is impossible, otherwise on with an empty amount the operator must fill in before it applies | spec 9 |

## 1. Carried forward

| From | What changed or was learned | Effect on this phase |
|---|---|---|
| H6 / ADR-0016 (trust but validate) | Every function has five parts the operator can see: configuration in effect, controls, status, results, log | Each rule and each action in the area gets its row in question 13 |
| ADR-0019 (one change path, checked on apply) | Settings, grants and state-changing actions go through `/change/check`, then `/change/apply`, with undo. The dashboard backend proxies a fixed list of operations and refuses writes from other pages | Every write the area makes uses the existing path; no new write route outside it |
| ADR-0009 (dashboard) | Plain JS with no build step; routes under `/api/plugins/signalbox/`; Hermes's session token is the only login; Signalbox's `Sec-Fetch-Site` check and 64 KiB body limit are the only CSRF-style guards | New routes are read-only (three of them); new JS follows the ModuleScreen patterns |
| ADR-0005 (Hermes config writes) | The allow-list holds `skills.disabled` only | Plan 1 writes no Hermes setting. Anything needing one (primary on another provider, persona on another provider, projects) waits for plan 2 and its ADR |
| ADR-0013 (router fails closed on timeout) | The router's fallback is memory-only and bounded by a 2 s bridge deadline and a 1 s routing budget | The dollar limit and the "kept by you" override must also work in `route_timeout`, from memory (plan Task 2) |
| Router README, "Failover" | A 429, 5xx or connection error cools a resource down for `cooldown_seconds` (default 60) | A subscription answering 429 uses `subscription_wait_seconds` instead (default 3600, range 60 to 86400), reason `limit reached` |
| H6 gap V-11 | A module that runs but cannot work was invisible | Readiness shown on each rule in words (no quota on the primary, meter not running, no prices) |
| Operator decision Q-SY-H6-SD-1 (2026-12-06) | `hard_stop` stays off by default | "Stop and ask me" is a rule choice that turns it on through the change path, with the effect stated in words; the default does not change |

## 2. Research record

| Topic | Source (version or commit, date read) | Finding |
|---|---|---|
| Hermes API changes since v0.23.2: **version checked** | The installed Hermes Agent (per-user install directory), `install-stamp.json`: base version **0.23.6**, commit `a6d60eda2aa6d0bf59189a79647ca8e35600a141`, built 2026-12-03 (read 2026-12-07). Compared with v0.23.2 (commit `ae2a81ccc00e9b7c06301523e5bb09608397149c`, the tag CI pins as `HERMES_REF`), files fetched from `raw.githubusercontent.com/NousResearch/hermes-agent` at that commit (2026-12-07) | Compared against what Signalbox reads (below). No change in the arguments, so no adapter change for this phase. A diff of the whole tree was not made: only the three files below |
| `llm_request` middleware | `hermes_cli/middleware.py` (`apply_llm_request_middleware`) and `agent/turn_api_request.py` (call site) at 0.23.6 against v0.23.2 | The `apply_llm_request_middleware` function is byte-identical in both. Callbacks still get `request`, `original_request`, `task_id`, `turn_id`, `api_request_id`, `session_id`, `platform`, `model`, `provider`, `base_url`, `api_mode`, `api_call_count`. A failing middleware still logs a warning and sends the request unmodified (ADR-0013 holds). `VALID_MIDDLEWARE` now also lists `tool_request`, `tool_execution`, `llm_execution`; Signalbox registers only `llm_request` |
| `api_request_error` kwargs | `agent/api_request_hooks.py` (`_invoke_api_request_error_hook`) at 0.23.6 against v0.23.2 | Same keyword list in both: `task_id`, `turn_id`, `api_request_id`, `session_id`, `platform`, `model`, `provider`, `base_url`, `api_mode`, `api_call_count`, `api_duration`, `started_at`, `ended_at`, `status_code`, `retry_count`, `max_retries`, `retryable`, `reason`, `error` (`type`, `message`), `request`. `status_code` is what the 429 rule for subscriptions reads. The router and meter read `provider`, `api_request_id`, `request`, `model`, `turn_id` and `status_code` (`router_module.py` `on_error`, `meter_module.py` `on_error`): all still present |
| `pre_llm_call` and hook list | `hermes_cli/plugins.py` line 117 to 124 at 0.23.6 | `pre_llm_call`, `post_llm_call`, `pre_api_request`, `post_api_request` and `api_request_error` are still valid hooks. Not re-diffed against v0.23.2 beyond this; Signalbox's gate (`hard_stop`, ADR-0006) is unchanged by this phase |
| CI pin | `.github/workflows/ci.yml` line 71, `CONTRIBUTING.md` line 66 | CI still pins v0.23.2; the installed 0.23.6 is newer. Bumping `HERMES_REF` is a separate change, not part of this phase. Recorded so the operator knows the integration job has not run against 0.23.6 |
| Subscription limit signal | Same 0.23.6 source: `agent/turn_api_error.py` classifies the error and passes `status_code` to the hook | HTTP 429 reaches `api_request_error` with `status_code=429`, so "limit reached" can be detected without reading any allowance. Whether a particular provider's subscription reports its own reset time in the error was not checked; the design avoids depending on it (a fixed wait the operator sets) |
| Hermes profiles and switching a running gateway | Not researched in this phase | Plan 2 (projects). The spec's open builder question "how Hermes lets a running gateway or desktop app switch profile" stays open and is not needed for plan 1 |
| Module behaviour this phase builds on | READMEs of [router](../../src/hermes_signalbox/modules/router/README.md), [resources](../../src/hermes_signalbox/modules/resources/README.md), [meter](../../src/hermes_signalbox/modules/meter/README.md), [workers](../../src/hermes_signalbox/modules/workers/README.md), read 2026-12-07 | Router: only `model` changes; paid gating needs `llm.paid`, a rule and a budget; 1 000 decisions kept; cool-downs, pins, quota steering and opt-in `hard_stop`. Resources: cost class `free`, `paid`, `self-hosted`; pools and bindings per consumer. Meter: cost is an estimate from models.dev prices and needs `fs.read`; unpriced models add nothing; quotas on `requests`, `tokens`, `cost_usd`, day or month, scope model, provider or all; a response is priced after it returns. Workers: pool roles (consumer `subagent:<role>`) and personas (a Hermes profile). See question 3 for what each gains |
| Advisories for planned dependencies | None planned | No new dependency |
| Current best practice | The spec's own sources (section 6 constraints) | Prompt-cache cost of a mid-conversation model switch is why switches are rule-driven and History shows their cost |

## 3. Questions

| # | Question | Options | Recommended and why | Status |
|---|---|---|---|---|
| 1 | What is the smallest scope that meets the acceptance criteria? | (a) the plan 1 scope (strip, four tabs and a one-sentence Settings tab; the spec's Instances, Projects and Hermes writes are deferred to plan 2) with backend in resources, router and meter-read; (b) read-only area first; (c) include Instances, Projects and Hermes writes | (a). The spec fixes it: one provider, GUI-only, Settings holds one sentence. (c) is plan 2 and needs an ADR; (b) leaves the operator's main need (one-click primary, rules, limit) undone | default accepted |
| 2 | Which capabilities does the area need, and which can be dropped? | | None new for modules. The area asks for no grant by name: a rule that needs `llm.paid` or `llm.free` has the grant made inside the same change, shown in words. The meter keeps `fs.read` (prices), the router `llm.free` and `llm.paid`. `hermes.config.write` is not used in plan 1 | default accepted |
| 3 | Reuse, adapt or write? | | Adapt the existing modules and write the rest. **Resources**: add a "listed" flag (the short list), per-model good-at text, cost kind `subscribed`, a manual price for unpriced paid models. **Router**: primary (pin), keep and back, dollar limit in cents, the switch history table (5 000 rows), rule switches, `subscription_wait_seconds`. **Meter**: no new behaviour, read only (spend and quota share). **Workers**: reads of running children for the second strip line; one-model role creation from the GUI (pool of one bound to `subagent:<role>`). New pure module `hermes_signalbox/hermes/models_view.py` composes what the area shows, so wording is unit-tested without FastAPI. Plain JS in `dashboard/dist/index.js` (ADR-0009, no build step); host SDK components where they exist, with a fallback | default accepted |
| 4 | New dependencies: are all five rules in `THIRD-PARTY.md` met? | | None. Python stdlib, SQLite through `ModuleState`, the Hermes plugin SDK already in use | default accepted |
| 5 | What can go wrong for security (inputs, secrets, spend, egress)? How is each tested? | | See the table below this one | default accepted |
| 6 | State schema and migration; what is removed on uninstall? | | Additive only. Resources: `listed`, `good_at`, a price override, cost kind `subscribed`. Router: cents-per-day limit and after-limit choice, the keep override, `subscription_wait_seconds`, rule on/off state with last-acted time, and a new `switches` table (5 000 rows, pruned in one statement). Existing rows get defaults (not listed, no limit set) and nothing is rewritten on upgrade. Downgrade to 1.1 keeps the data usable: the older code ignores columns and tables it does not know. Everything is removed with its module unless `keep_data`, as today | default accepted |
| 7 | Control surface: tools, commands, panel, config keys | | GUI only for the area. Three read routes in `dashboard/plugin_api.py` (the area's view, History, readiness). Every write goes through `/change/check` then `/change/apply` using the existing ops `module action` and `module grant`. New router config key `subscription_wait_seconds`. The command line keeps working and is documented in the module READMEs and reference docs; nothing of it appears in the area (spec 2) | default accepted |
| 8 | Logs, metrics, report section, alerts | | Router logs each switch to its own log as well as to the `switches` table. Rule last-acted times and today's spend appear on the rules. A failing or stopped module (router, meter, workers, resources) shown on the tab that needs it, in words. History is the report. No new alerts: a switch is shown on the strip, marked by colour until seen (no sound or pop-up, spec 7.1) | default accepted |
| 9 | Update source and rollback check | | Ships in the next minor release with the H6 work (v1.2.0 line), with CHANGELOG and README updates. Rollback check: a test loads the new state into the previous schema rules and the module starts (extra columns and table ignored) | default accepted |
| 10 | Does anything need a core contract change (ADR)? | | Not in plan 1: no new core contract, no new Hermes write. An ADR is required for plan 2, where the deferred spec parts land (supersedes ADR-0005's allow-list for model, provider and profile settings). A short ADR note on the three new read routes is added to ADR-0009's list, as H6 did | default accepted |
| 11 | Operator input needed (names only for secrets)? | | None blocking. Operator already supplied the providers (Claude subscription, Hugging Face, OpenRouter, later self-hosted). Prices for any unpriced paid model are typed in the picker at use. No secret is entered or read by this area; keys stay in Hermes | default accepted |
| 12 | Audience and presentation: for each user-facing output, who reads it, what question it answers, and the human format | | See the table below question 13 | default accepted |
| 13 | Validation (ADR-0016): for each function this phase adds or changes, how does the operator see its configuration, operate it, see its status, see what it did and whether that was right, and read its log? | | See the table below | default accepted |

### Question 5: security

| Risk | Handling | Test |
|---|---|---|
| Text reaching the page as markup (model names and good-at text come from catalogues and the operator) | Everything rendered as text; lengths capped on write | Hostile-name test on every new section |
| Command text or capability ids leaking into the area (spec 5 anti-goal) | The view model never emits them; errors and empty states are written as sentences | Tests in plan Tasks 5 and 7 scan all area strings for `hermes `, `signalbox `, `/signalbox`, `--`, action names and capability ids |
| Spend: paid work after the limit | Choice and charge under the router's existing lock; the limit is checked from the meter's estimates; in-flight requests finish and the overshoot is shown; subagents are steered to free models; `route_timeout` fails closed from memory (ADR-0013) | Plan Task 2: limit reached while requests run; concurrent requests; timeout path |
| An unpriced paid model hiding spend | Cannot be listed as paid without a price per million tokens (input and output) | Plan Task 1 |
| Granting a capability the operator did not see | A grant is part of the same change and named in plain words in the check result; never a separate silent grant | Check-result wording test |
| Writes from another page or without the token | Existing `Sec-Fetch-Site` check, session token and 64 KiB limit; no new write route | Existing dashboard guard tests, extended to the new routes |
| Removing a model in use leaves a dangling primary or subagent | Refused with one sentence naming each use; replacements chosen in the same change | Plan Tasks 1 and 4 |
| Larger read routes | Bounded window (today, 7 or 30 days) and row cap (5 000) | Boundary tests |
| Secrets | None handled; no key or token is read, shown or stored | Review |

### Question 12: audience and presentation

| Surface | Reader | Question it answers | Human format |
|---|---|---|---|
| Status strip | Operator, always visible | Which model is in use now, is it my primary, and if not, why? | One light plus its word, the model name, one plain sentence ("Flash quota used up, on DeepSeek V3 (free) until 17:00"), Back now and Keep; second line for a working subagent; local times; a colour marker until looked at |
| Models tab | Operator | What can I use, what is it good at, what does it cost, how is it doing today? | Table: light and word, name (primary marked), provider, good at, cost kind, today, one action; "6 of 20" count |
| Subagents tab | Operator | Which job runs on which model? | One row per job: job, model, cost kind, Change |
| When to switch tab | Operator | When will Signalbox change models, and is each rule ready? | Four sentences with switches and clickable values; last-acted time; readiness and the overshoot note in words; today's spend |
| History tab | Operator | What switched, when, and why? | Newest first: local time, from to, the reason sentence the strip showed, how long, cost where priced; filters today, 7, 30 days; Undo where allowed |
| Settings tab | Operator | Where do instances and projects go? | One sentence in plan 1 |
| Check result before a change | Operator | What will this do? | A plain-language summary first, then any warning; no command text |

### Question 13: validation (ADR-0016)

All surfaces are in the Models area unless stated. "Observed" means the surface was looked at or the named test was
run and reported with the acceptance list; nothing is ticked from reading code.

| Function | Configuration in effect | Operate | Status | What it did, and was it right | Log | Correct it |
|---|---|---|---|---|---|---|
| Short list and good-at labels | Models tab rows | Add a model, row menu | Light and word, today column | The list itself; refusals in words | Router and resources logs; History shows list changes | Edit label, cost kind or quota; remove (refused while in use) |
| Make primary | Strip and primary mark | Make primary | Strip says "your primary · in use" | History: the next request went out on it | Router log | Undo, or Make primary again |
| Back now, Keep | Strip ("kept by you") | Buttons | Strip | History row for the switch and the return | Router log | Back now ends Keep |
| Quota rule | Rule sentence with values | Switch and clickable values | Readiness line; set-aside time left | History row "quota used up", and the return after reset | Router log | Switch off, change fallback |
| Deep-work rule | Rule sentence, Research subagent model | Switch; change the subagent | Strip's second line while a child runs | History row naming the subagent; cost of the handed-off part | Workers log | Change the subagent's model |
| Failure rule | Rule sentence, minutes | Switch and minutes | Red light with retry time | History shows the fallback | Router log | Change minutes |
| Spending rule | Amount, after-limit choice | Switch, amount, choice | Today's spend with any overshoot | Spend never above the limit except the stated overshoot; History | Router and meter logs | Change the amount |
| Subagents | Subagents tab | Add, Change | Light per row | The model a child actually used (workers ledger via the strip line and History) | Workers log | Change the model, remove the role |
| Core view | Dashboard Modules and Core screens (H6) | | | | Audit log | Unchanged by this phase |

## 4. Acceptance tests (written before code)

Each names the test or surface that ticks it. None is ticked yet.

- [ ] Every user-facing output from question 12 starts with a plain-language summary, explains its terms, and shows
      JSON only on request; a test fixes the summary text for known inputs (`models_view`, plan Task 5).
- [ ] No string the area shows contains a command, an action name or a capability id, errors and empty states
      included (plan Tasks 5 and 7).
- [ ] The 21st model is refused with exactly "The list holds 20 models; remove one first." (plan Task 1).
- [ ] A paid model with no known price cannot be added as paid; with a price it can (plan Task 1).
- [ ] `subscribed` ranks with free and self-hosted, is gated by `llm.free`, and never counts toward the dollar
      limit (plan Tasks 1 and 2).
- [ ] The dollar limit is stored as whole cents per day. At the limit no new paid request starts; requests in
      flight finish; today's spend shows the true total; "stay on free" steers and "stop and ask" blocks new main
      turns only (plan Task 2).
- [ ] A 429 from a subscription sets the model aside for `subscription_wait_seconds` with the reason
      `limit reached`, and it returns after the wait (plan Task 2).
- [ ] The switch history table keeps 5 000 rows, so 30 days of History still show switches after the router has
      pruned its decisions to 1 000 (plan Task 3).
- [ ] Removing the primary or a subagent's model is refused with one sentence naming each use, and a replacement
      for each use can be chosen in the same set of changes; Undo restores all of it (plan Tasks 1 and 4).
- [ ] With the Signalbox API off, or the router, meter or workers stopped, each tab says in words what is missing
      (plan Tasks 5 and 6).
- [ ] On an existing install the Spending rule starts from what is in effect, and nothing is rewritten on
      upgrade (plan Task 2).
- [ ] Downgrade check: the new state loads under the 1.1 schema rules (a test the plan does not yet name; added in Task 3 with the table).
- [ ] The three read routes and every write meet the existing dashboard guards; a hostile model name renders as
      text (plan Tasks 6 and 7).
- [ ] The area was opened in a browser at 1280, 1366, 1920 and one very wide width, by keyboard only, with every
      light also carrying its word (plan Task 7 pins keyboard and words; the widths follow the 1.1.0 usability rule and are not yet in the plan).

Deferred to plan 2 (final review F4): History's cost column (spec section 7.5, "its cost where the meter priced it"); plan 1's History shows when, from → to, why and how long, without cost.

VM walkthrough: pending (controller)

## 5. Retro (fill in after merge)

| Assumption that was wrong | Correction | Affects |
|---|---|---|
