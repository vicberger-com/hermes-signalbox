# Models area: security review before merge

The fresh security review AGENTS.md asks for before a merge. It covers the Models area work on branch
`feat/models-area`: the router's daily dollar limit, the always-registered turn gate, the `llm.paid` grant
bundled with the limit, the new dashboard routes and page, and the registry's short list. It was done by a
reviewer who had not seen the work before, on 2026-12-08.

## Scope and inputs

- Commit range `993e606..034e424` (19 commits, `8923aad` to `034e424`). Code read from the src and dashboard
  diff (`.superpowers/sdd/2026-12-07-models-area/branch-code.diff`), and from the files at `034e424` for line
  numbers.
- Files under review: `src/hermes_signalbox/modules/router/{router_module.py,engine.py,module.toml}`,
  `src/hermes_signalbox/modules/resources/{resources_module.py,catalog.py,module.toml}`,
  `src/hermes_signalbox/hermes/{models_view.py,models_changes.py}`, `dashboard/plugin_api.py`,
  `dashboard/dist/index.js`.
- Context read: DESIGN section 4 (controls, threats considered, security principles), ADR-0019, the design spec
  `docs/superpowers/specs/2026-12-07-models-area-design.md` sections 2, 7, 9 and 10, the router README and the
  USER-GUIDE spending paragraph, `src/hermes_signalbox/changes.py` (grant check), `bridge.py` (gate dispatch,
  `metadata_only`), `core.py` (model actor).

## Executed and only read (ADR-0016)

Executed, with the repo's `.venv` and `--no-cov`:

- Focused router tests, all passed: `test_limit_counts_subagents_and_operator_prices`,
  `test_unpriced_row_buckets_use_input_and_output_prices`, `test_limit_fails_closed_when_spend_is_unknown`,
  `test_hot_path_never_reads_the_meter`, `test_paid_use_asks_for_a_new_total_at_once`,
  `test_unpriced_paid_model_is_never_used_under_a_limit`,
  `test_unpriced_unregistered_child_model_is_steered_free_under_a_limit`,
  `test_route_timeout_under_an_ask_limit_blocks_the_next_turn`,
  `test_route_timeout_prefers_free_over_the_configured_paid_model`, `test_after_ask_blocks_new_main_turns`,
  `test_ask_gate_blocks_main_turns_only`, `test_route_timeout_block_survives_a_subagent_turn`,
  `test_h6_d1_b_route_timeout_sends_what_the_claimed_route_chose`,
  `test_task_3_actions_are_for_operators_not_the_model`.
- Page and change-set tests, passed: `tests/core/test_models_page_text.py` and `tests/core/test_models_changes.py`
  with `-k "recheck or spending or command or plain"` (11 tests).
- Review probes, written in the session scratchpad only (not in the repo), reusing the `core` and `clock`
  fixtures of `tests/modules/test_router.py`. All six ran and confirmed what the findings below say:
  1. Limit $1 reached, `after = "free"`, both free models cooling after a 429: a request configured for
     `paid/big` goes out as `paid/big`, and the turn gate returns nothing (H-1).
  2. Same state, main session configured for a model the registry does not know: it goes out unchanged (H-1).
  3. The router's `check spend_limit` before the grant answers `info` (`paid_inactive`); after the grant it
     answers `warning` (`paid`) for the same change (M-2).
  4. `list_add` of the catalogue-paid `openrouter/paid/big` with `cost_kind = "subscribed"`: the resources check
     returns no finding; $30 of metered use then counts 0 cents, and with `llm.paid` revoked the router still
     chooses it (M-1).
  5. The model actor (`hermes`) calling `spend_limit`, `rules_set`, `primary_set`, `keep`, `back`, `list_add`,
     `list_edit` and `list_remove` is refused each time ("not read-only"); `strip`, `history` and `listed` answer.
  6. With no dollar limit and `hard_stop = false`, the always-registered gate returns nothing for a main and a
     subagent turn.

Only read, not executed:

- `tests/integration/test_dashboard_api.py` (the `/models`, `/models/history` and `/models/catalog` tests): skipped
  here because FastAPI is not installed in the `.venv`. The route claims below are from reading
  `dashboard/plugin_api.py` and those tests.
- The page in a browser: not run. XSS claims are from reading `dashboard/dist/index.js`.
- The background spend refresh under real concurrency: read only; the tests run it inline.

## Threat table

| Threat | Where | Verdict | Evidence |
|---|---|---|---|
| Paid models used past the daily limit by the router's own choice | `_paid_ok` | Holds: under a limit a paid candidate needs a known total below the limit | `router_module.py:451-463` |
| Paid use when today's spend is unknown (meter down, read failed, total older than 30 s) | `_paid_ok`, `_cached_spend` | Holds, fails closed: unknown means no paid | `router_module.py:427-449`, `:457`; probe and `test_limit_fails_closed_when_spend_is_unknown` |
| Paid models past the limit through the pass-through of the configured model | `_guard_paid_default`, `_guard_eval`, `gate` | **Does not hold** under `after = "free"` (H-1) | `router_module.py:918`, `:932-939`, `:973-981`; probes 1 and 2 |
| Unpriced or unregistered paid models under a limit | `unfit` (`priced_only`), `_unregistered`, `_guard_eval` | Holds for routed choices and delegated children; not for the main session's unregistered configured model (H-1) | `engine.py` `unfit`; `router_module.py:79-83`, `:939` |
| A cheap operator price or a cost kind that hides paid spend | resources `list_add` / `list_edit`, router `_compute_spend` | Price: holds (a listing price only raises a known cost). Cost kind: **does not hold** (M-1) | `router_module.py:340-352`; `resources_module.py:201-205`, `:619-648`; `engine.py:18` |
| `route_timeout` pass-through spends past the limit | `route_timeout`, `_spend_not_below_limit` | Holds as designed: charged, and the next main turn is blocked when the total is reached or unknown (always under `ask`) | `router_module.py:844`, `_spend_not_below_limit`; tests above |
| Subagents and delegated children past the limit | `_paid_ok` (no consumer rule under a limit), `gate` (main turns only) | Routed choices hold; children's turns are not gated by design (documented); pass-through as H-1 | `router_module.py:451-463`, `:952-981` |
| Races around the spend cache and its refresh | `_kick_refresh`, `_refresh_quietly`, `on_response` | Holds: one refresh at a time under `_fast`, a failure stays "unknown" 5 s, the cache never invents a lower total. Overshoot window noted (L-2) | `router_module.py:381-425` |
| Always-registered gate changes installs with no limit (spec section 9) | `activate`, `gate` | Holds: returns nothing without `hard_stop` or an `ask` limit; a gate error or timeout fails open in the bridge | `router_module.py:205`, `:952-981`; `bridge.py` `dispatch_gate`; probe 6 |
| `llm.paid` granted without the person seeing the money warning | page change set, `changes.py` grant check | Holds: the grant step shows the `paid` warning before the first Apply | `changes.py:236-241`; `index.js` `FINDING_WORDS.paid` |
| `llm.paid` left granted with no limit | `set_spending` order, `applySteps` recheck | **Partly**: every first use stops after the grant (M-2) | `models_changes.py:53-58`; `index.js:141-160`; probe 3 |
| Model (prompt injection) changes the limit, rules, primary, Keep, list or prices | manifests, `core.run` | Holds: every new state-changing action is `model = false` and refused for the model actor | `router/module.toml`, `resources/module.toml`; probe 5 |
| New dashboard routes accept unsafe input or leak core text | `plugin_api.py` `/models*` | Holds: GET only, period and query and offset are matched whole, failures become fixed sentences; the view discards error text | `plugin_api.py:34-37`, `:400-509`; `models_view.py:127-128` |
| New write route, or same-origin and write protections changed | `plugin_api.py` | Holds: no new POST route; writes still go through `/change/check` and `/change/apply` with `_own_page_only` | `plugin_api.py:73-81`, `:331-351` |
| HTML or script injection from model names, catalogue text or core text | `index.js` | Holds: React `createElement` text only; no `innerHTML`, `dangerouslySetInnerHTML`, `eval` or new `href` sink | `index.js` (only `href` sink is the pre-existing `safeUrl` one, line 344) |
| Command text reaching the GUI | `index.js` `COMMAND_TEXT`, `FINDING_WORDS`, History templates | Holds for core text; catalogue names are not filtered (L-4) | `index.js:1197`; `models_view.py:540-575` |
| Secrets in logs or audit | router `ctx.log` / `ctx.audit` | Holds: only error type names, cents, model ids | `router_module.py` `_refresh_spend`, `spend_limit`, `gate` |
| `post_api_request` hook receives content | `bridge.dispatch_hook` | Holds: observers get `metadata_only` (scalars, usage numbers, model names) | `bridge.py:133-160`, `:517-540` |
| Capability creep in manifests | `router/module.toml`, `resources/module.toml` | Holds: requested capabilities unchanged; the new hook is under `hermes.hooks` | diff of both manifests |

## Findings

### H-1 (High): "Stay on free models" is not a cap when the configured model is paid

Under a dollar limit with `after = "free"`, once today's total reaches the limit, the router stops choosing paid
models, but the request still goes out paid when:

- the configured (Hermes) model is a paid resource and no free, self-hosted or subscribed `auto` model is free of a
  cool-down (`_guard_paid_default` passes it through, audited once per resource and day,
  `router_module.py:918`). Free models answering 429 and cooling down is a common way to get there; or
- the main session's configured model is not in the registry: only a delegated child's unknown model is treated
  as paid (`router_module.py:932-935`), so the main session's is never blocked (`:939` needs `current`); or
- the response has no price anywhere: it adds nothing to the total (`router_module.py:346`), so a limit is never
  reached by it.

The turn gate does not act on any of these with `after = "free"` (`router_module.py:973`). Probes 1 and 2
confirmed both pass-throughs and an empty gate answer after the limit was reached.

This is the recorded `hard_stop = false` decision (Q-SY-H6-SD-1) meeting a new control, but the new control
says more than it does. The page says "Spend at most $5 a day on paid models. After that, stay on free models";
USER-GUIDE.md:279-283 says "no new paid request starts" and "Signalbox goes on with free and subscribed models";
spec section 10 says "spend never above the limit unless keep going". DESIGN principle 2 (no security theater)
and the "runaway spend" threat apply.

Proposed disposition (operator decision): either (a) under a dollar limit, treat a paid pass-through while the
total is reached or unknown like the timeout case, so the next main turn is blocked whatever `after` is, and add a
readiness line on the Spending rule when the configured main model is paid or not on the list; or (b) keep the
behaviour and say it plainly on the rule and in the guide ("if nothing free can take a request, it goes out on
the model Hermes is set to; choose Stop and ask me to block it"). (a) is the safe default.

### M-1 (Medium): A cost kind override takes a paid model out of every paid control, unchecked

`list_add` and `list_edit` accept `cost_kind` `free`, `subscribed` or `self-hosted` for a model the catalogue
calls paid. The override becomes the model's effective cost class (`resources_module.py:201-205`). The router then
ranks it with free models (`engine.py:18`), routes it without `llm.paid`, and never counts it toward the limit
(`router_module.py:56`, `:340`). The resources check gives no finding for this (`resources_module.py:619-648`),
and `list_add` also switches the model to `auto`. Probe 4: no finding, $30 of metered use counted as 0 cents,
chosen with `llm.paid` revoked.

Only the operator can do this (`model = false`, probe 5), and a flat-fee plan is a real case. The gap is informed
consent: the page offers "subscription" for any model with no word that its spend will no longer count or be
limited.

Proposed disposition: the resources check raises a warning when the effective kind moves from the catalogue's
`paid` to a kind that is not paid ("This model is billed per use by its provider. As a subscription it is used
without the paid permission and its spend no longer counts toward your daily limit."), and the page shows it in
its own words.

### M-2 (Medium): Setting the first limit always leaves the grant applied without a limit in between

`set_spending` puts the `llm.paid` grant before `spend_limit` (`models_changes.py:53-58`, mirrored in
`index.js` `setSpending`). The router's check of `spend_limit` answers `info` without the grant and `warning`
with it (`router_module.py:1480-1489`, probe 3). The page re-checks each later step before applying it and stops
the set when the fresh answer is more serious (`index.js:148`). So every first use stops after the grant:
paid models allowed, no dollar limit. The design accepts and documents this ("two Apply steps",
USER-GUIDE.md:286-292; view text `r_paid_no_limit`), and the person did see the money warning on the grant step.

The risk is in what "no limit" means: the older paid settings decide. On a fresh install (budget 0, no rule) that
spends nothing. On an install with a paid rule and a request budget set earlier from the command line, the first
Apply turns those on with no dollar ceiling, and a person who closes the panel there is left in that state.
ADR-0019 lists "allowing paid models with no daily budget" as a high finding; the grant check here is a warning.

Proposed disposition: apply `spend_limit` first and the grant second. The limit's check without the grant is
`info`; the grant's re-check after the limit stays a warning, so the set applies with one Apply and no gap. Make
the guide and the grant step's label match.

### L-1 (Low): The core's `llm.paid` grant finding describes the old rules

`changes.py:236-241` says the router uses a paid model "only with a rule for the consumer and within its daily
paid budget". Under a dollar limit no rule is needed and a request budget of 0 means no request ceiling. The page
replaces this text with its own words; the command line and `/signalbox` still show it.

Proposed disposition: reword to cover both ("... only within the daily limit set on the router, or with the older
paid rules and request budget when no limit is set").

### L-2 (Low): Overshoot window larger than requests in flight

The total is cached for up to 30 s and renewed after 10 s, after each paid route and 0.5 s after each paid response
(`router_module.py:51`, `:381-449`, `on_response`). The meter prices a response only when it returns. Under a
limit with a request budget of 0 there is no count ceiling, so parallel subagents can start many paid requests
before the first one is counted. The spec accepts in-flight overshoot; this window adds requests started after the
limit was in fact reached but before the next total.

Proposed disposition: state the window in the guide; optionally count an estimate for paid requests in flight
(from the request size and listing price) until the meter's figure arrives.

### L-3 (Low): The "stop and ask me" gate fails open when the total cannot be read

With `after = "ask"`, a total that is unknown and inside its 5 s failure back-off does not block the turn
(`router_module.py:973-981`); the router README says so. Routed paid choices still fail closed, so the effect is
limited to the pass-throughs of H-1. Bridge gate errors and timeouts also fail open (recorded decision, secure
defaults item 5).

Proposed disposition: keep, and cover it with the H-1 decision.

### L-4 (Low): Catalogue text is shown without the command-text filter

Model names come from the catalogue (models.dev or an imported file: the "poisoned upstream" threat) and are
shown in the list, the strip and History. They are rendered as text, so there is no script injection, but the
`COMMAND_TEXT` filter (`index.js:1197`) is applied only to core messages, so a name can carry command-like text
onto a page whose principle is that no command appears.

Proposed disposition: show a catalogue name only when it passes a plain-name pattern, otherwise the model id.

### Noted, no finding

- The always-registered gate adds one state read per turn on every install. On error or timeout the bridge does
  not block, so installs with no limit and `hard_stop = false` behave as before (probe 6).
- `history` and `strip` are open to the model; they return model ids, times and codes only.
- `primary_set` and `keep` accept any well-formed id, but a pinned model still passes paid gating
  (`router_module.py` `choose`).

## Conclusion

The routed-choice path of the dollar limit is sound: it fails closed on an unknown total, keeps unpriced and
unregistered models out under a limit, never reads the meter on the request path, and the model cannot change any
of it. The new dashboard routes are read-only with validated input and no new HTML sink. Three gaps need a
decision before merge: H-1 (the limit does not stop paid pass-through under "stay on free models", which the page
and guide claim it does), M-1 (a cost kind override takes a paid model out of every paid control without a
warning) and M-2 (the grant is applied before the limit, which can enable older paid rules with no dollar
ceiling). H-1 should be fixed or its wording corrected by operator decision; M-1 and M-2 are small changes. The
Low items can follow.

## Dispositions

Recorded after the fix round on 2026-12-08. "This commit" is the commit that adds this section,
`fix(models): paid stops at the limit in every case; limit before grant; relabel warning; security review record`.

- **H-1: fixed in this commit, rule corrected in the follow-up commit `fix(models): H-1 blocks only when
  nothing free can take a paid turn; no false limit after idle`.** Under a dollar limit, when today's total is
  reached or unknown, the turn gate blocks a main turn with `paid_limit_reached` whatever `after` is, only when
  both hold: no free, self-hosted or subscribed `auto` model of the main consumer is free of a cool-down, and the
  configured main model is paid or not in the registry. Under a limit the main session's unregistered model counts
  as paid and unpriced in routing, so a usable free model always replaces it. Availability is read from memory
  (remembered candidates, else the resolve cache, and the cool-downs); with neither, the configured model counts
  as paid (fail closed) and the candidates are read off the turn path; activation under a limit starts that read.
  A missing or stale total is read once inline, respecting the 5 s failure back-off. With no limit the gate is
  unchanged. Tests in `tests/modules/test_router.py`: `test_h1_limit_reached_free_cooling_blocks_a_paid_main_model`,
  `test_h1_unregistered_main_model_is_blocked_only_when_nothing_free_is_usable`,
  `test_h1_paid_main_model_with_a_free_candidate_is_not_blocked`,
  `test_h1_limit_reached_with_a_free_candidate_is_not_blocked_under_free`,
  `test_h1_unregistered_main_model_under_a_limit_falls_back_to_free`,
  `test_h1_unknown_spend_blocks_like_a_reached_limit`,
  `test_h1_under_ask_unknown_spend_blocks_when_nothing_free_is_left`,
  `test_h1_stale_total_is_read_once_inline_after_idle`, `test_h1_no_read_when_the_turn_stays_off_paid`,
  `test_h1_resolve_cache_serves_when_candidates_are_not_remembered`,
  `test_h1_cold_start_fails_closed_then_warms_off_the_turn`,
  `test_h1_activation_under_a_limit_warms_the_candidates`, `test_h1_gate_reads_memory_only_for_availability`,
  `test_h1_below_the_limit_nothing_is_blocked`, `test_h1_no_limit_gate_is_unchanged`. The Spending rule also says
  when paid models are not yet allowed within a limit, and that the conversation pauses rather than paying
  (`tests/core/test_models_view.py`, `tests/core/test_models_page_text.py`).
- **M-1: fixed in this commit.** The resources check gives a `relabel_paid` warning when `list_add` or `list_edit`
  moves a model the catalogue calls paid from paid to free, subscribed or self-hosted; the page shows it in its
  own words. Tests: `test_m1_list_add_of_a_paid_model_as_not_paid_warns`,
  `test_m1_list_edit_of_a_listed_paid_model_to_subscribed_warns`,
  `test_m1_no_relabel_warning_when_the_kind_stays_or_the_model_is_free` (`tests/modules/test_resources.py`),
  `test_the_relabel_warning_has_page_words` and `test_every_known_finding_code_has_page_words`
  (`tests/core/test_models_page_text.py`).
- **M-2: fixed in this commit.** `set_spending` (and the page's `setSpending`) applies `spend_limit` first and the
  `llm.paid` grant second, so a set that stops in between leaves a limit without the grant. The grant's re-check
  after the limit is the same warning the person saw, so the first limit now applies with one Apply; the user
  guide says so. Tests: `test_set_spending_sets_the_limit_before_the_grant` (`tests/core/test_models_changes.py`),
  `test_the_first_limit_applies_with_one_apply_and_no_grant_without_a_limit` and
  `test_the_js_change_lists_equal_models_changes[set_spending]` (`tests/core/test_models_page_text.py`),
  `test_m2_the_grant_after_the_limit_is_checked_as_before_it` (`tests/modules/test_router.py`).
- **L-1: fixed in this commit.** The core's `llm.paid` grant warning now says paid models cost money and are used
  within the router's daily limit, or, with no limit, as the paid rules and request budget allow. Test:
  `test_l1_the_paid_grant_warning_describes_the_daily_limit` (`tests/modules/test_router.py`).
- **L-2: deferred.** The 30 s cache window is known, and a refresh is started on each paid response.
- **L-3: deferred.** With "ask", an unknown total does not block the turn by the "ask" rule, but paid routing is
  refused, so nothing is spent. (Since H-1, a main turn that routing could not keep off paid is blocked while the
  total is unknown, under "ask" too.)
- **L-4: deferred.** Names render as text only; filtering command text out of data names is out of scope.
