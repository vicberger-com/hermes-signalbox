# Pre-work Q&A: H6 operator validation surfaces (v1.2.0)

Date: 2026-11-29. Previous phase: H5, tag v1.1.0 (GitHub pre-release, 2026-11-29).

H6 is a minor-release phase. It adds user-facing behaviour, so it ships as **v1.2.0**. The scope comes from
[ADR-0016](../adr/0016-trust-but-validate.md) and the [gap analysis](20-validation-gap.md), tracked in #241.
The operator decided on 2026-11-29 (private decision record Q-SY-H6-TBV-1, answers 1a 2a 3a):

- H6 ships as v1.2.0, after 1.1.0. 1.1.0 is already tagged.
- Privileged changes stay at the terminal in H6: grant, revoke, install, update, remove and configuration
  changes. The dashboard shows each one with its exact command, ready to copy. Whether the dashboard may perform
  more operations is decided later, per operation, and recorded each time.
- The Hermes dashboard's session-token exposure (SECURITY.md, "Known limits") is reported to the Hermes
  project by the operator. It does not change this plan, but it is one more reason to keep the dashboard
  read-mostly (see question 5).

The ten enhancement ideas of #223 are evaluated in [22-v12-enhancement-eval.md](22-v12-enhancement-eval.md).
The operator decided on 2026-11-29 that both ideas classed "build" ship in v1.2.0 (Q-SY-V12-EVAL-1 (b)):
cache-hit reporting is part of WP5, and loop and runaway-spend circuit breakers are WP7 (#249).

Answer every question. Take the recommended option, mark it **default accepted**, and continue.

## 1. Carried forward

| From | What changed or was learned | Effect on this phase |
|---|---|---|
| ADR-0016 (2026-11-27) | Every function has five parts the operator can see: configuration, controls, status, results, log and report. The core has the same five | The five parts are the acceptance structure of every module screen |
| Gap analysis V-1 to V-10 | Every module registers a status panel, and the dashboard shows none of them. Module settings, operations and logs are shown nowhere | Each V finding is assigned to one work package (section 4) |
| Gap analysis V-11 (new, 2026-11-29) | The router was active on the install and made 650 decisions from 2026-11-26 to 2026-11-30. All of them were "no candidate", because the resource registry is empty. Every request went out unchanged, and nothing told the operator | Results views must say what a module did not do, and why. Health must flag a module that runs but cannot work (WP5) |
| 1.1.0 usability review | Width and layout rules: the page is as wide as its content needs, legends fold away, and tables fit an ordinary display | Apply to every new view; measure at 1280, 1366, 1920 and one very wide width |
| Independent re-review of 1.1.0 (#242) | Inbox reads are audited without the notice id. A health check run by `GET /modules` has a side effect. Unknown outcomes are shown as "Refused:" | A-4, A-6 and A-7 touch the same code as WP3 and WP4. Each one is fixed there, tests first, with its own disposition row |
| H5 presentation gate | Summary first, plain labels, local times, JSON only on request; one label source (`labels.py`) | New labels go into `labels.py`; the label completeness test covers them |

## 2. Research record

| Topic | Source (date read) | Finding |
|---|---|---|
| Hermes dashboard plugin page | Installed Hermes Desktop build 2026.7946.591.0, `hermes_cli/web_server_dashboard.py` around line 600 (2026-11-29) | The manifest has one `tab` object: `path`, `position`, `override`, `hidden`. A plugin gets one navigation entry and one route. There are no sub-routes, and the component receives no route parameters. A per-module screen is therefore state inside the one page, deep-linked by a query or hash value read at mount |
| Plugin SDK | The same build, `web_dist` bundle, `window.__HERMES_PLUGIN_SDK__` (2026-11-29) | The SDK provides React and hooks, `fetchJSON` and `authedFetch` (both add the session header), `useToast`, `useConfirmDelete`, and components including `Card`, `Badge`, `Button`, `ConfirmDialog`, `Dialog`, `Tabs`, `Select` and `Input`. Signalbox uses only `React`, `fetchJSON` and `register` today, and all three are still present |
| Plugin backend routes | The same build, plugin route mounting (2026-11-29) | Routes are mounted under `/api/plugins/<name>/`, behind the session token. The host has no Origin or CSRF check of its own, so Signalbox's `Sec-Fetch-Site` check and its 64 KiB body limit remain the only ones. There is no content security policy and no iframe: plugin code runs in the host page |
| Module contract | `src/hermes_signalbox/schemas/module.schema.json` (2026-11-29) | Top-level keys are `module`, `capabilities`, `contributes`, `lifecycle` and `update`. **No module declares its settings.** Keys, defaults and ranges live in each module's code (`int_setting`, `cfg.get`) and its README. "Configuration in effect" cannot be shown generically until the contract changes |
| Operations | `module.toml` `contributes.commands` of each bundled module (2026-11-29) | The twelve modules declare 70 actions by name; `resources` alone has 18. Only the names are declared. Meaning, arguments and whether an action changes state are in READMEs only |
| Dashboard allow-list | `src/hermes_signalbox/api.py:330-336`, `:400-416` | `DASHBOARD_OPS` lists 12 core operations. `DASHBOARD_ACTIONS` names only the inbox `list`, `ack` and `ack_all` as actions run as the dashboard actor (`api`). Any other module action sent through the dashboard server runs as the actor `hermes`, under that actor's rules. WP3 checks those rules before it adds any Controls button |
| Logs | Module code, `ctx.log` (2026-11-29) | `activation`, `inbox`, `scanner`, `trimmer`, `updates` and `workers` write no log lines at all; the others log a few events. `audit tail` takes a count only (`audit.py:289`) |
| Live install data | Read-only copy of the install's `state.db`, counts only (2026-11-29) | Router: 650 decisions, 0 chosen, all "no candidate"; resource registry: 0 resources, 0 pools, 0 bindings. Meter: 679 responses in 4 days with cache read counters filled (input to WP5 and #223) |

The module inventory behind these rows (settings, actions, panel fields, log events and audit actions per module,
each with file and line) is kept with the private phase record. Its numbers were taken from code reading and
are checked again in WP1 and WP2 by the guard tests named there.

## 3. Questions

| # | Question | Options | Recommended and why | Status |
|---|---|---|---|---|
| 1 | What is the smallest scope that meets the acceptance criteria? | (a) all five parts for all 12 modules and the core; (b) a first set of modules; (c) dashboard only | (a): ADR-0016 makes the five parts the definition of done for every module. A partial set leaves the same gap the H5 review found. The command line and chat come in the same change (ADR-0016), and the work is mostly generic once the contract declares settings and actions | default accepted |
| 2 | Which capabilities do modules need, and which can be dropped? | | WP7 adds one capability for the circuit breakers' tool-call gate (name settled in its ADR), default-deny like every other; nothing else is new. Reading settings, actions, panels, logs and audit records is core work under the existing `core.read` and `ui.panel`. No module gains write access | default accepted |
| 3 | Reuse, adapt or write? | | Write. Plain JS with no build step (ADR-0009). Use the host SDK components where they exist (`ConfirmDialog` for Start and Stop), with a fallback when a component is missing, so an older Hermes still renders the page | default accepted |
| 4 | New dependencies? | | None | default accepted |
| 5 | What can go wrong for security? | | (1) Module-written text (panel values, log lines, action descriptions) reaching the page as markup: everything is rendered as text, with a hostile-module test on every new section (R-1, R-4, R-9). (2) Settings that hold paths or names of secrets: values are shown, but a setting declared `sensitive` shows "set" or "not set" only, and secret values never leave the secrets module. (3) Log reading as a path read: logs are read only from the data directory's `logs/`, by module id, never by a path in the request. (4) The dashboard token exposure: no new write route; Controls show commands for everything outside `DASHBOARD_OPS`. (5) Larger read endpoints: bounded `limit` and time window, and the 64 KiB request cap unchanged | default accepted |
| 6 | State schema and migration; what is removed on uninstall? | | No change to state tables. The manifest gains optional `[settings.<key>]` and per-action metadata; existing third-party manifests stay valid, and their screens say "this module declares no settings" instead of failing | default accepted |
| 7 | Control surface | | CLI: `config show --module <id>`, `module actions <id>`, `module log <id> [--since] [--limit]`, `module results <id> [--period]`, and `audit tail` with `--module`, `--action`, `--since`. Chat: the same verbs. Dashboard: a module screen opened from the Modules view, with the module id in the address so it can be bookmarked, and a core screen. Read-only routes added to the plugin API | default accepted |
| 8 | Logs, metrics, report section, alerts | | Every module logs its main work (a list per module in WP4). Each module's results are measured against a standard stated in its README, for example router: "share of requests routed, and why the rest were not". Health warns on a module that is active but cannot do its work (V-11), as a supervisor finding that reaches the Inbox | default accepted |
| 9 | Update source and rollback check | | Rollback from 1.2.0 to 1.1.0 keeps the data directory usable: there is no schema change, and the new manifest fields are ignored by 1.1.0's loader (checked with a test that loads a 1.2 manifest through 1.1's schema rules) | default accepted |
| 10 | Does anything need a core contract change (ADR)? | | Yes: ADR-0017, "Modules declare their settings and operations"; ADR-0020 for WP7 (numbered ADR-0018 when this was written; a new Hermes surface, `pre_tool_call`, which Hermes fails closed on timeout); plus an ADR-0009 note on the new read routes | default accepted |
| 11 | Operator input needed? | | (1) Decide what to do about the router finding V-11 on the live install: register resources and bind a consumer, or stop the router. This is an operator action outside H6; the commands are in the router README. (2) The usability review and one counted run at phase close. (3) Any later request to let the dashboard perform an operation, decided per operation | default accepted |
| 12 | Audience and presentation | | See the table below | default accepted |
| 13 | Validation (ADR-0016) | | See the table below. Each row names the surface and the observation that ticks it | default accepted |

### Question 12: audience and presentation per surface

| Surface | Reader | Question it answers | Human format (default) |
|---|---|---|---|
| Module screen (dashboard) | Operator | What does this module do, how is it set, is it working, what did it do, what does its log say? | Summary line first; five sections in the ADR-0016 order; settings as a table with value, default and source; actions as a list with meaning and a copy button for the command; status as labelled fields; results with a period selector; log newest first with filters |
| Core screen (dashboard) | Operator | Is the control plane itself sound: hosting, audit chain, API, data directory? | The same five sections for the core |
| `config show --module <id>` | Operator at a terminal | What is this module's setting in effect, and where did it come from? | Table: key, value, default, source (`config.toml`, default), meaning |
| `module actions <id>` | Operator at a terminal | What can I do with this module, and how? | One line per action: name, what it does, changes state or not, the exact command |
| `module log <id>`, `audit tail --module` | Operator at a terminal | What did it do and when? | Local time, event label, labelled fields; `--json` for machines |
| `module results <id>` | Operator at a terminal | Did it do its job over this period? | Summary sentence against the module's standard, then the numbers |
| Chat equivalents | Operator in chat | The same | The shared formatter; `json=true` unchanged |
| Start and Stop confirmation | Operator | What happens if I do this? | The module's stated effect, for example "Stopping router: requests go out with the configured model, unrouted", then Confirm and Cancel |

### Question 13: validation of what H6 itself adds

| Function | Configuration seen | Operated | Status seen | Results seen | Log | Observed for acceptance by |
|---|---|---|---|---|---|---|
| Settings display | `config show --module` and the Configuration section | n/a | n/a | n/a | n/a | Test per module that every key read in code is declared and shown; operator review on the install |
| Actions catalogue | The Controls section | Copy the command; the allowed buttons | Inline result or refusal | n/a | Audit record with the surface as actor | Test that every registered action is declared; operator runs one copied command |
| Module log and audit filters | Filter state shown on screen | Filters | n/a | Matching records | n/a | Tests on fixtures; operator filters on the install |
| Results views | The stated standard shown with the numbers | Period selector | n/a | Per module | n/a | Test per module on known fixtures; operator review |
| Start and Stop confirmation | n/a | Confirm or cancel | New state after confirming | n/a | `module.activated` or `module.deactivated` with `actor=api` | Node view test and a real browser check |
| Health finding "active but cannot work" | Supervisor settings | Acknowledge in Inbox | Finding open or resolved | n/a | `module.supervisor.alert` | Test with an empty registry; operator sees it on the install, which has an empty registry today |

## 4. Work packages

| WP | Scope | Findings |
|---|---|---|
| WP1 | Contract: optional `[settings.<key>]` (type, default, range, meaning, `sensitive`) and per-action metadata (meaning, arguments, changes state) in the manifest schema; ADR-0017; all 12 bundled modules declare theirs; `config show --module`; guard tests that every key read in code and every registered action is declared | V-4, V-5 (data) |
| WP2 | Command line and chat: `module actions`, readable `module panel` through the shared formatter, chat verbs for the same | V-3, V-5 |
| WP3 | Dashboard module screen and core screen: five sections, deep link by module id, Controls with copyable commands and the allowed buttons, Start and Stop confirmation with the stated effect; #242 A-6 (unknown outcome shown as unknown) and A-7 (health read without side effect) fixed here | V-1, V-2, V-6, V-10 |
| WP4 | Logs and audit by module: each module logs its main work; `module log`; `audit tail` filters; the Log section; #242 A-4 (inbox audit records name the notice; a read is not an audited change) | V-7, V-8 |
| WP4b | Each bundled module writes a log line for its main work: activation, inbox, scanner, trimmer, updates and workers write none today, and meter and offload write only on errors; declared in each README. Split from WP4 so the reading side ships first | V-8 |
| WP5 | Results over a period and the stated standard per module; health finding for a module that runs but cannot work; router results show routed and not routed, with the reason. Cache-hit reporting for the meter: hit rate and cache-write cost per model and day (#223 idea 1a) | V-9, V-11 |
| WP5b | Results and a stated standard for the other ten bundled modules (activation, inbox, offload, resources, scanner, secrets, supervisor, trimmer, updates, workers), each with a test on known fixtures. Split from WP5 so the contract, the views and the two modules V-11 is about ship first | V-9 |
| WP7 | Loop and runaway-spend circuit breakers (#223 idea 8, #249): counters on hooks that already fire; a repeated identical tool error N times in a row, or a token rate above a set limit per minute, blocks further tool calls in that turn (`pre_tool_call` block with the reason) and blocks the next turn until the operator acknowledges the Inbox notice; its own capability, default off; the five ADR-0016 parts from the start | #223 idea 8 |
| WP6 | Docs: USER-GUIDE dashboard and command sections, REFERENCE, module READMEs (standard and log events), glossary; the gap analysis updated to show each gap closed | all |
| WP8 | Approved changes (operator decision 2026-11-30, after the registry fix on the live install had to be typed by hand): the model may ask for a module change action, and it runs only after the person approves that exact change in Hermes's own approval prompt (a `pre_tool_call` hook returning `approve`, Hermes's host-owned gate). The prompt states the module, the action, every argument and the action's declared meaning. Each approval is for one call only (a fresh rule key per call, so "session" or "always" never approves another). Refused when Hermes approvals are bypassed (`--yolo`, `/yolo`, `approvals.mode: off`), because then no person approved it. Audited as approved by the user, requested by the model; the answer says what changed and how to undo it. Runs on the ADR-0019 change path, so the same checks apply | operator |
| WP9 | One change path (ADR-0019, Q-SY-H6-GUI-1): validate, check by severity (info, warning, high, critical), apply, verify, audit (requester, approver, surface, findings, undo), keep the undo; `change undo <id>`; Check-then-Apply consent bound to one check (`change check`, `change apply`, `--apply-anyway --reason` on the CLI); the security recap per configuration session; core checks for grants, modes, settings and hosting; optional declared read-only `check {change}` per module; resources and router checks first (a pool bound with no enabled model is a warning). Every existing change operation moves onto it. Two PRs under ADR-0019, split as described below the table | operator |
| WP10 | Dashboard configuration (ADR-0019): settings forms from the ADR-0017 declarations, grants and revokes, start mode, the resources registry (import, enable, pools, bindings), module change actions as forms; direct and guided modes; check results shown before apply; Undo; the dashboard's operation list widened as ADR-0019 records. Layout from a mockup the operator approves first | operator, V-1, V-5 |

Order: WP1 first, because every later package reads the declarations. WP7 is independent of WP2-WP5 and
follows WP1 so that it declares its settings and actions from the start. WP2 and WP4 can follow in either order;
WP3 needs WP1 and WP2; WP5 needs WP4. One pull request per work package, tests first.
Re-plan (Q-SY-H6-GUI-1, 2026-11-30): after WP5, the order is WP9 (change path), WP10 (dashboard configuration,
mockup first), WP8 (model-requested changes), WP5b, WP7, WP6.
WP9 ships in two pull requests. **WP9a:** the change engine (check, consent bound to one check, apply, verify,
audit, undo, Inbox notice); the core's own changes (grant, revoke, mode, start, stop, remove) with their checks;
module change actions on the path, with the declared read-only `check` action and the resources module's check;
`change check|apply|undo` and `--apply-anyway --reason` on the CLI. Verify reads every running module's
`readiness` before and after, so a change that leaves another module unable to work is reported when it happens;
predicting it before apply needs declared dependencies and is WP9b. **WP9b:** configuration sessions and the
security recap (`change list|recap|finish`), declared dependencies between modules, `config set` for settings,
the router check, and the operator's decisions on the secure-defaults review (`23-h6-secure-defaults.md`).
WP9b in turn ships in three pull requests (2026-12-06), so that each one stays reviewable: **WP9b-1** the router
check and the secure-defaults decisions; **WP9b-2** configuration sessions and the security recap
(`change list|recap|finish`); **WP9b-3** declared dependencies between modules and `config set`.
WP10 ships in two pull requests (2026-12-06), on the layout of the approved mockup (`h6-config-mockup.html`):
**WP10a** the change form on every module screen (settings, permissions, start mode, change actions as forms),
Check then Apply with Apply anyway and its reason, Undo, Finish and review with the recap, Direct and Guided
modes, and the dashboard profile widened to the change operations; **WP10b** the resources registry screen of the
mockup (catalog import, models on and off, pools and bindings) and the router's paid-models card.
WP5b ships in two pull requests (2026-12-06): **WP5b-1** activation, inbox, secrets, trimmer and updates, with
the shared daily tally (`modkit.Tally`); **WP5b-2** offload, resources, scanner, supervisor and workers, which
keep richer records of their own.

## 5. Acceptance (written before code)

- [ ] Every bundled module declares every setting its code reads and every action it registers; a module that
      reads an undeclared key or registers an undeclared action fails a test.
- [ ] `config show --module <id>` shows value, default, source and meaning for each of the 12 modules; a
      `sensitive` setting shows only "set" or "not set".
- [ ] `module actions <id>` lists every action with meaning, state change and the exact command, and the
      command printed is accepted as written by both `hermes signalbox` and `hermes-signalbox`.
- [ ] The dashboard has a screen for each module and for the core, with the five ADR-0016 sections, reachable
      from the Modules view and by address; module-written text renders as text (hostile-module test).
- [ ] Start and Stop show the module's stated effect and act only after confirmation.
- [ ] `audit tail` filters by module, action and time; `module log <id>` reads only that module's log from the
      data directory, refusing any other path.
- [ ] Each module's results view states its standard and measures the period against it, fixed by tests on
      known fixtures.
- [ ] A module that is active but cannot do its work (the router with an empty registry) raises a health
      finding that reaches the Inbox, and it resolves when the cause is gone.
- [ ] #242 A-4, A-6 and A-7 each have a regression test and a disposition row.
- [ ] Every user-facing output from question 12 starts with a plain-language summary, explains its terms, and
      shows JSON only on request; a test fixes the summary text for known inputs.
- [ ] **Validation gate:** each row of the question 13 table observed as stated.
- [ ] **Presentation gate:** every surface in the question 12 table matches its row.
- [ ] **Operator usability gate:** the operator uses every new surface on a real Desktop install of the release
      candidate; every finding fixed or recorded with a disposition.
- [ ] Circuit breakers (WP7): a repeated identical tool error and a token rate over the limit each block the
      rest of the turn's tool calls with a stated reason and raise one Inbox notice; the next turn is blocked
      until acknowledged; nothing is blocked while the capability is not granted; a timeout in the hook fails
      closed as Hermes defines and is tested.
- [ ] Approved changes (WP8): a module change action the model asks for runs only after the person approves
      that exact call in Hermes's approval prompt; a denial, a timeout, no person present, or approvals bypassed
      each leave the state unchanged and say why; one approval never covers a second call; the audit record
      names the person as approver and the model as requester; tests cover each case.
- [ ] Change path (WP9): every change operation on every surface runs validate, check, apply, verify, audit;
      a critical finding refuses on every surface; a high one applies only with an explicit override that is
      audited and raises an Inbox notice; a warning applies and raises a notice; a check that raises counts as
      high; each change can be undone and the undo restores the before-state (tests on known fixtures).
      Apply consents to one check: an edit after the check, or a state change since it, refuses the apply.
- [ ] Security recap (WP9): a configuration session ends on "Finish and review" or after 30 minutes idle; its
      recap lists every change in plain words, what each now allows or no longer allows, the findings and
      overrides with reasons, the before and after of grants, paid routing and models in use, and an Undo per
      change and per session; a session that widened a module's rights or used "apply anyway" raises an Inbox
      notice (tests on known fixtures).
- [ ] Secure defaults (WP9, DESIGN section 4 principle 1): every setting and capability default of the core and
      the 12 bundled modules is listed with whether it is the safe choice; each that is not is either changed
      or kept by a recorded operator decision with the reason.
- [ ] Dashboard configuration (WP10): settings, grants, start mode, the resources registry and module change
      actions can be changed in the dashboard, with check results before apply and Undo after; the layout
      matches the mockup the operator approved (`docs/qa/h6-config-mockup.html`, 2026-11-30); the live router fix of 2026-11-30 can be done in the dashboard
      without typing.
- [ ] One counted acceptance run on the 1.2.0 release candidate.

## 6. Dispositions (filled in as each package merges)

| Finding | Work package | Pull request | Disposition |
|---|---|---|---|
| V-4: module settings shown nowhere | WP1 | #251 | Fixed: `[settings.<key>]` in every bundled manifest; `config show --module <id>`; guard test reads each module's code |
| V-5 (data): actions declared by name only | WP1 | #252 | Fixed: `[actions.<name>]` for all 70 actions; a registration that differs is refused and the operator sees why |
| V-5: actions reachable only by typing JSON | WP2 | #253 | Fixed: `module actions <id>` with the exact command; `--arg KEY=VALUE` typed by the declaration, in the CLI and in chat |
| V-3: panels printed as Python values | WP2 | #253 | Fixed: `module panel` through the shared formatter: labelled fields, local times, tables |
| Chat: action argument `id` read as the module id | WP2 | #253 | Fixed: `--arg id=...` is always an action argument (found while testing the printed commands) |
| #242 A-7: the Modules view's health read could stop a module | WP3 | #254 | Fixed: the dashboard reads health with `module health --probe`; a raising check is reported and the module keeps running; an explicit check still fails closed |
| #242 A-6: an unknown outcome shown as "Refused:" | WP3 | #254 (backend), #255 (view) | Fixed: the backend answers 504 "Outcome unknown:" instead of 400; the page shows "Outcome unknown: ... Refresh to see whether it was applied." for a 504 or a network failure, in the list and on the module screen, and "Refused:" only for a refusal |
| V-1, V-2, V-6, V-10: no module or core screen | WP3 | #254 (data and routes), #255 (view) | Fixed: **Details** on each row opens the module screen (address `#module=<id>`); a **Signalbox core** tab (`#core`); five sections each; Start, Stop and disabling a running module ask first with the module's stated effect (the host's dialog where it has one); read-only actions have a Run button, everything else a command to copy |
| V-7: `audit tail` takes a count only | WP4 | #256 | Fixed: `--module`, `--action` (exact or prefix ending in `.`) and `--since` (duration or local date); `--n` counts matches |
| V-8: module logs shown nowhere | WP4, WP4b | WP4 #256 (reading and showing), WP4b #257 (each module logs its main work) | Fixed: `module log <id>` reads only the module's declared streams and its own records, refuses what is not a regular file; the module screen's Log section shows the newest audit records and log lines (#256). Every bundled module now writes a log line for its main work, never prompt, task, notice or payload text; each README lists its events and fields, and `tests/core/test_h6_wp4b_log_events.py` keeps the list equal to the events the code writes. Regression tests: one `test_h6_wp4b_*` per module in `tests/modules/` |
| #242 A-4: inbox reads audited without the notice; dashboard and control API shared one actor | WP4 | #256 | Fixed: `audit = true` on a declared argument names it in the record (Inbox `ack` names the notice); the dashboard is its own actor `dashboard`, `api` is labelled Control API; a read-only action the dashboard runs to fill a page is not recorded. Narrower than "a read is not an audited change": typed commands and the model's reads are still recorded, because 1.1 S3-5 and #124 decided so and their tests stay; the operator can widen it |
| V-9: no per-module results over a period | WP5, WP5b | WP5 #258 (contract, command, Results section, router and meter), WP5b-1 #268 (activation, inbox, secrets, trimmer, updates), WP5b-2 #269 (offload, resources, scanner, supervisor, workers) | Fixed: `[results] standard` in the manifest and a declared read-only `results` action (ADR-0018); `module results <id> --period`; the module screen's Results section with 24h, 7d and 30d. Router and meter report against their stated standard, tested on known fixtures (`tests/modules/test_router.py`, `tests/modules/test_meter.py`, `test_h6_wp5_*`); WP5b-1: activation, inbox, secrets, trimmer and updates report against their standard, counted per UTC day with `modkit.Tally`, each tested on known fixtures in its `tests/modules` file (`test_h6_wp5b_*`); WP5b-2: offload, resources, scanner, supervisor and workers the same way; every bundled module now reports results (`test_h6_wp5b_every_bundled_module_states_a_standard_and_declares_results`) |
| V-11: a module runs and does nothing, and nothing says so | WP5 | #258 | Fixed: a declared read-only `readiness` action (ADR-0018); the supervisor raises `module:<id>:cannot_work` (high, reaches the Inbox) while a running module answers not ok, and resolves it when the cause is gone (`test_h6_wp5_v11_*`). The router answers not ok with an empty registry, nothing granted, or the resources module stopped. Narrower than "health warns": health keeps its meaning, because the module contract requires health to be ok for a module run alone (`test_unhealthy_module_fails_and_later_checks_are_skipped`) |
| #223 idea 1a: cache-hit reporting | WP5 | #258 | Done: meter results show, per model and day, the share of prompt tokens read from the cache and the cache-write cost (at the listed write rate; a one-hour write is not separated) |
| ADR-0019: one change path (Q-SY-H6-GUI-1) | WP9a | #261 | In part. Done here: check, consent bound to one check, apply, verify (the `readiness` of every running module before and after), audit (`change.applied`, `change.refused`), undo and the Inbox notice. Also the core's checks for grant, revoke, mode, start, stop and remove; module change actions on the path, each with a declared read-only `check`; the resources check (a bound pool with no model switched on); `change check|apply|undo`; `--apply-anyway --reason`. Tests: `tests/core/test_h6_wp9_change_path.py`. Left for WP9b: configuration sessions and the recap, declared dependencies, `config set`, the router check and the secure-defaults decisions |
| Secure defaults (DESIGN section 4, principle 1) | WP9b-1 | #262 | Done: `23-h6-secure-defaults.md` lists every default of the core and the 12 modules. The operator kept the four that needed a decision (Q-SY-H6-SD-1, 2026-12-06), each documented where it applies (router and scanner READMEs, REFERENCE) |
| ADR-0019: configuration sessions and the recap | WP9b-2 | #263 | Done: a session starts with the first change and ends with `change finish` or after 30 idle minutes (also by the clock, `Core.tick`). Recap: each change with time and actor, the security before and after (grants, running modules, the router's budget, rules and pins), findings, apply-anyway with reason, undo per change and per session (`change undo_session`, all or nothing). Inbox notice for a widening or apply-anyway session; the changes report keeps the recaps; operator only. An action declared `changes_state = false` is not a change (it was decided by the model flag `read_only`). Tests: `tests/core/test_h6_wp9b2_config_sessions.py` |
| ADR-0019: router check | WP9b-1 | #262 | Done: router `check` for pin, auto, rule_add, rule_remove, budget and cooldown_clear. A warning when paid models can then be used; undo for pins, rules and the budget; a cleared cool-down says it cannot be undone. Tests: `test_h6_wp9b_*` in `tests/modules/test_router.py` |
| ADR-0019: settings and declared dependencies (Q-SY-H6-WP9b3-1 1a 2a) | WP9b-3 | #264 | Done: `config set` on the change path: the declared type, range and choices checked first; Signalbox's own writer changes only the key's line (its comment kept) and verifies the result reads back as exactly that one change, or refuses with "edit it by hand"; backup and atomic replace; a running module restarts, and a refused value puts the old file back; undo restores and restarts; `--reset`; a sensitive setting is refused (critical). `[lifecycle] depends_on` in the manifest (schema and cross-field checks); the router declares `resources`; stopping, removing or revoking what keeps running a needed module is high; starting with a dependency down is a warning. Tests: `tests/core/test_h6_wp9b3_deps_config_set.py` |
| ADR-0019: the dashboard changes configuration | WP10a | #265 | Done: the module screen's change form (a field per setting that is not sensitive, the requested permissions, the start mode; a form per change action while the module runs); edits only collect pending changes; Check sends each to `change check` and shows the findings; Apply consents to those checks, Apply anyway needs a reason of at least five characters, a critical finding leaves no Apply; Undo per change; Finish and review with the recap and Undo for the session; Direct and Guided. The dashboard profile serves the change operations as `dashboard`; `change check` there accepts only the changes the page offers (no removal), the plugin routes check the same list and every id. SECURITY.md updated. Tests: `tests/core/test_h6_wp10_dashboard_changes.py`, `tests/core/test_h6_wp10_dashboard_view.py` |
| Mockup: the resources registry and the paid-models card | WP10b | #266 | Done: on the resources screen, the catalog line and staged imports (apply, discard, import again), each model with cost, abilities, context and state (switched-on first, "in a pool, but off" marked), the pools in order with who uses them and a warning when a bound pool has no model switched on, a new pool, and the router's paid card (permission, rule, budget, one sentence on what is missing). Every control adds a pending change; nothing applies without Check then Apply. Reads only, through the dashboard profile; `resources pools` lists each pool's models in order. Tests: `tests/core/test_h6_wp10b_registry_screen.py` |
| Approved changes (operator decision 2026-11-30) | WP8 | #267 | Done: model tool `signalbox_request_change`; a `pre_tool_call` hook checks the change on the ADR-0019 path and returns Hermes's `approve` directive with the module, the action and its meaning, every argument and the findings, and a fresh rule key per call; `post_approval_response` records the answer; the tool applies only a person's once, session or always for that call, those arguments, once, within the check's 15 minutes, by applying the check made for the prompt. Blocked before the prompt: approvals bypassed (Hermes's own `is_approval_bypass_active`) or not known, a read-only action, an uncheckable request, a high or critical finding. Smart approval (`decided_by = aux_llm`) is not a person. Audited as `hermes-approved`, `requested_by` hermes, `approved_by` the user. Tests: `tests/core/test_h6_wp8_approved_changes.py` |
| #223 idea 8, #249: loop and runaway-spend circuit breakers | WP7 | #270 | Done: the bundled `breaker` module (ADR-0020). The same tool failing with the same error `same_error_limit` times in a row in one session (default 5), or tokens above `tokens_per_minute` in the last 60 seconds (default off), stores a stop, raises one high Inbox notice, and blocks every further tool call (new tool gate, capability `hermes.tool_gate`) and every next turn (turn gate) until the operator runs `acknowledge`, which the model cannot. Modules see `post_tool_call` as metadata: tool name, status and an error digest, never the error text, arguments or output. Off until granted and started (`manual`). A gate that raises does not block; a gate that hangs does, because Hermes fails `pre_tool_call` closed on its timeout (real-Hermes test). One change to the plan: a stop blocks tool calls in every session until acknowledged, not only the rest of that turn, because the next turn is blocked anyway |
| Docs for H6 | WP6 | this PR | Done: USER-GUIDE (the breaker in sections 3 and 4, module settings changed on the change path, the module screen's change form and the resources registry, results for every module), REFERENCE (the tool gate, `module.tool_blocked` and the breaker's audit actions, what the dashboard serves since 1.2), m0-core (ADR-0020 for module authors), MODULES (M13), the glossary regenerated, and the gap analysis's new section "Status after H6" naming what closed each finding. The wiki is updated at release, as for 1.1.0 |

## 7. Retro (fill in after phase close)

| Assumption that was wrong | Correction | Affects |
|---|---|---|
