# Reference

Written by hand against the code (operations table: `hermes_signalbox.ops.OPERATIONS`; a test checks that every
operation is listed here). How to use them: [USER-GUIDE.md](USER-GUIDE.md).

CLI options: `--json` (print results as JSON; before the noun or after the operation) and, before the noun, `--data-dir PATH` (use this data
directory; it wins over `SIGNALBOX_DATA_DIR`).

Output formats (1.1): without `--json` the CLI prints text for a person: a summary line first, then a table
or a short list with plain-language labels, local times and a next step where one exists. A `/signalbox` chat
reply is the same content as Markdown; add `json=true` for the payload (`/signalbox module list json=true`).
A chat takes arguments as `key=value` and also in the command-line form (`--kind health`, `--kind=health`,
`--json`). At a terminal, a table wider than the window is written as one block per row.
`--json`, `json=true` and the model tools return the operation's payload unchanged, so scripts should read
those and never the text form. The labels come from one table (`hermes_signalbox.labels`): every capability,
status, mode, severity, actor and core audit action has a label and a one-sentence meaning.

Module states: `verified` (manifest valid, not running), `active` (running), `stopped` (deactivated or idle-stopped)
and `failed` (activation, health or a hook failed; `error` names the exception class). Modes: `manual` (only the
operator starts it), `auto` (started with the host; the model may start it too) and `disabled` (never started).
A bundled module's default mode is its manifest's `lifecycle.activation`.

## Operations

The same operations run from the CLI (`signalbox <noun> <verb>`), the `/signalbox` slash command in Hermes,
and the loopback API (`POST /v1/<noun>/<verb>` with a JSON body). "Model" marks what the `hermes` actor (the
model's tools) may run; the core refuses everything else for it. "Dashboard" marks what the dashboard's API
profile accepts. Also: `hermes-signalbox version`, `hermes-signalbox api serve [--port N]` (run the hosting daemon and API;
SIGTERM, Ctrl+C and Ctrl+Break stop it and remove `api.port` and `api.token`).

Operations that need a running module instance (`module activate`, `deactivate`, `health`, `panel`,
`action`, `update`, `preview`, `rollback`, `check_updates`, `report show`) need the hosting process for the
data directory and are marked `[daemon]` in `signalbox <noun> --help`. `module list` and `module show` include
`missing_grants` (capabilities needed to start that are not granted). `config show` prints `data_dir` and
`data_dir_source` (why that directory was chosen) and nested settings as `section.key: value`.

Which process hosts: `config show` prints `hosting.here` (whether the answering process hosts the modules) and
`hosting.pid` (the process that does; `None` when nobody hosts the data directory). `module show` and
`module health` carry the same pid as `host_pid`.

Changes (1.2, ADR-0019): every operation that changes something (`module grant`, `revoke`, `mode`,
`activate`, `deactivate`, `remove`, and `module action` for an action that changes state) is checked before it
is applied, on every surface. Notes and warnings apply and are printed with the result (a warning also raises an
Inbox notice); a high finding stops the change until it is repeated with `--apply-anyway --reason "<why>"`; a
critical finding is refused (exit 3). The result carries `change`: its id, what the check found and whether it
can be undone (`change undo <id>`). Each applied change is audited as `change.applied` beside the record of its
effect; a refused one as `change.refused` (a refused grant keeps `policy.grant_refused`). A module reviews changes
to its own state through a read-only `check` action. In 1.2 the resources and router modules have one. Changes to
other modules are applied as asked, and the result says they cannot be undone from Signalbox.

Configuration sessions (1.2, ADR-0019): a run of changes is one session. It starts with the first change and
ends with `change finish` or after 30 minutes without a change. Its recap (`change recap`) lists every change
with when and by whom (the actor: CLI, Dashboard, chat), what the session did to security as a before and after
(grants, modules started or stopped, the router's paid budget, rules and pins), every finding and every
"apply anyway" with its reason, and how to undo each change or the whole session (`change undo_session <id>`).
A session that widened what a module may do, or used "apply anyway", raises an Inbox notice that names it. The
last 100 sessions are kept; the changes report lists them. The model can read, finish or undo none of them.

CLI exit codes: 0 success; 1 operation error, or a result that reports failure (`status: failed`, `ok: false`);
2 usage error (an unknown name or an invalid value, including an unknown capability name); 3 refused by policy
(a capability not granted, or something the module's manifest does not declare).

`report show --kind usage` has one section per usage module (`meter`, `router`, `trimmer`, `workers`); a
module that cannot report shows `unavailable` with the reason `not installed`, `not active` or `action failed`.

`module show` also reports (1.1): `source` (`bundled`, or `git` with `url`, the installed `ref` and `channel`);
`links` (`homepage`, `docs`) and `based_on`, from the optional manifest keys `[module] homepage`, `docs` and
`based_on = [{name, url, license}]`, which accept plain `https://` URLs only (a manifest with any other link
fails to load); and `update`, the last known update state: `bundled` (updates with Signalbox), `not_checked`,
`up_to_date`, `available` (with `available`, the new commit) or `check_failed`, with `checked_minutes_ago`.
`module show` never contacts the network: checks are made by the `updates` module or `module check_updates`.
It also carries `effects` (1.2): `start` and `stop`, one plain sentence each from the optional manifest keys
`[lifecycle] start_effect` and `stop_effect` (at most 300 characters, one line), saying what starting or stopping
the module changes; the dashboard shows it before Start or Stop is confirmed. `config show` names the file its
values come from as `config_file` (1.2). A manifest may also declare `[lifecycle] depends_on = ["<id>", ...]`
(1.2, at most 16 module ids, not itself): the modules it needs running to do its work. Stopping, removing, or
revoking what keeps running a module that a running module depends on is a high finding; starting a module whose
dependency is not running (or not installed) is a warning. The bundled router depends on `resources`.

Every report carries `purpose` (the question it answers) and `summary` (1.1): `headline` (one sentence),
`counts` (the numbers behind it) and `lines` (what needs attention). The summary is computed from the report
payload alone, so the same data always gives the same text.

| Kind | Question it answers | Headline, for example |
|---|---|---|
| `health` | Is everything working, and what needs your attention? | `2 of 12 modules running · 0 failed · 10 waiting for permissions` |
| `usage` | What did Hermes route and use, and what did it cost? | `1 of 4 usage sources reporting` |
| `security` | Has the audit log been tampered with, and what was refused? | `Audit log intact: 72 records, chain verified · 3 recent refusals` |
| `changes` | Who changed what, and when? | `2 changes recorded; latest: Dashboard started router` |

| Command | Parameters | What it does | Model | Dashboard |
|---|---|---|---|---|
| `audit ack` |  | Acknowledge a recorded audit-chain failure after investigating it (operator only). |  |  |
| `audit tail` | `--n` (optional), `--module` (optional), `--action` (optional), `--since` (optional) | Show the most recent audit records, newest first. Filters (1.2): `--module <id>` only records about that module; `--action` one action (`module.activated`) or every action under a prefix ending in `.` (`module.`); `--since` a duration back from now (`30m`, `6h`, `2d`) or a date or time (`2026-11-29`, local time unless an offset is given). `--n` counts matching records. | yes | yes |
| `audit verify` |  | Verify the audit hash chain against the stored head anchor. | yes | yes |
| `change apply` | `--check-id`, `--apply-anyway` (optional), `--reason` (optional) | Apply a change that `change check` checked, exactly as it was checked (1.2, ADR-0019). Each check is used once, within 15 minutes, by the process that made it; it is refused if the change or what it changes has moved since. A high finding needs `--apply-anyway` with `--reason`; a critical one is refused. |  | yes |
| `change check` | `--op`, `--args` | Check a change without applying it (1.2, ADR-0019): what it does, what the check found (notes, warnings, high and critical findings, each with a fix) and whether it can be undone. `--op` names the operation (`"module grant"`), `--args` its arguments as JSON. Answers a `check_id` for `change apply`. |  | yes |
| `change finish` | none | Finish the open configuration session and show its recap (1.2, ADR-0019). Refused when no session is open. |  | yes |
| `change list` | `--n` (optional, 1 to 500, default 50) | Recent changes, newest first, each with the configuration session it belongs to, plus a summary of the latest closed sessions (1.2). |  | yes |
| `change recap` | `--session` (optional), `--since` (optional, Unix seconds) | The security recap of a configuration session (1.2, ADR-0019): the open one, or the latest one when none is open; `--session` names one, `--since` covers every change in a period instead. |  | yes |
| `change undo` | `id`, `--apply-anyway` (optional), `--reason` (optional) | Undo a recorded change (1.2, ADR-0019): its undo steps are checked like any change, then applied; a change is undone once. Changes that cannot be undone from Signalbox say so when they are made. |  | yes |
| `change undo_session` | `id`, `--apply-anyway` (optional), `--reason` (optional) | Undo every change of a configuration session that is not undone yet, newest first, each checked like any change (1.2). When one of them cannot be undone, nothing is undone and the answer names it. |  | yes |
| `config show` | `--module` (optional) | Show the effective core configuration (no secret values exist in it). With `--module <id>`, that module's declared settings: value in effect, default, source (`config.toml` or `default`) and meaning; a setting marked `sensitive` shows only `set` or `not set` (ADR-0017). | yes | yes |
| `config set` | `--module`, `--key`, `--value` (optional), `--reset` (optional), `--apply-anyway`, `--reason` (optional) | Change one declared module setting (1.2, ADR-0019), checked like any change. The value is read by the declared type (a list is a JSON array or `a,b,c`) and must fit the declared range and choices. Only that key's line in `config.toml` changes; the rest of the file stays as it was, a copy of the old file is kept in `<data_dir>/config-backups/` (the last 20), and the file is replaced in one step. A running module restarts to use the value; when it does not start with it, the old file is put back and the module runs as before. `--reset` removes the key so the default applies. A `sensitive` setting is refused: set it by hand. A file layout Signalbox cannot change safely (an inline table, dotted keys, a value over several lines) is refused with the same advice. `change undo <id>` puts the old value back and restarts the module again. |  |  |
| `host profile` |  | Show the host profile used to pick capacity defaults. | yes | yes |
| `module action` | `id`, `--action`, `--args` (optional), `--arg KEY=VALUE` (repeatable) | Run an action a running module registered (ADR-0002). Give arguments either as one JSON object (`--args`) or one `--arg KEY=VALUE` each; text values are converted by the action's declared argument types (ADR-0017), so `--arg paid_requests_per_day=25` is a number. In chat: `/signalbox module action router budget paid_requests_per_day=25` or the same `--arg` words. | yes | yes |
| `module actions` | `id`, `--action` (optional) | List what a module's actions do: for each, what it does, whether it changes state, and the exact command, with capital-letter placeholders for the values to fill in. `--action NAME` shows one action with every argument (type, required or optional, meaning). Reads the manifest only; no running module needed. |  | yes |
| `module activate` | `id` | Start a module (needs the hosting process: daemon or Hermes session). | yes | yes |
| `module check_updates` |  | Compare git-installed modules with the head of their update channel. |  |  |
| `module deactivate` | `id` | Stop a running module. |  | yes |
| `module grant` | `id`, `--capability` | Grant a requested capability to a module. |  |  |
| `module health` | `id`, `--probe` (optional) | Run a module's health check. A check that raises stops the module (fails closed); with `--probe` it is only reported, which is how the dashboard reads health (#242 A-7). | yes | yes |
| `module list` |  | List every discovered module with status, mode and capabilities. | yes | yes |
| `module log` | `id`, `--stream` (optional), `--n` (optional), `--since` (optional) | Show a module's own log records, oldest first, with the time, the event and its fields as labelled words (1.2). Reads only the log streams the module declares (`<stream>.jsonl` and the rotated `<stream>.1.jsonl` in the data directory's `logs` folder) and only records Signalbox wrote for that module; anything there that is not a regular file is refused. `--n` (default 50) keeps the newest. No running module needed. |  | yes |
| `module results` | `id`, `--period` (optional) | What a module did over a period, measured against the standard it states in its manifest (1.2, ADR-0018): one sentence first (with whether the standard is met), then the standard, the numbers and any tables. `--period` is a length back from now, `1h` to `90d` (default `7d`). Says plainly when the module does not report results yet or is not running. In 1.2 the router (routed and not routed, with each reason) and the meter (responses, tokens, cost, and cache use per model and day) report results, and so does every other bundled module (each module's README, section Results, states its standard and what it counts). |  | yes |
| `module mode` | `id`, `--mode` | Set activation mode: manual, auto or disabled. |  | yes |
| `module panel` | `id`, `--panel` | Show one of a running module's panels: a summary line, labelled fields (times in local time, yes or no, lists as words) and a table for each list of records. `--json` gives the data as the module returned it. | yes | yes |
| `module preview` | `id`, `--ref` | Stage a commit without applying it: SBOM delta, patch notes and tree digest. |  |  |
| `module remove` | `id`, `--keep-data` (optional) | Stop and forget a module; drops its grants, and its data unless keep_data is true. |  |  |
| `module revoke` | `id`, `--capability` | Revoke a capability from a module. |  |  |
| `module rollback` | `id`, `--accept-wider` (optional) | Restore the previous version of a git-installed module; refused if its files changed since they were set aside; reports the health check (exit 1 when it fails). |  |  |
| `module show` | `id` | Show one module, including its declared contributions and live panels. | yes | yes |
| `module update` | `id`, `--ref`, `--digest` (optional), `--accept-wider` (optional), `--allow-downgrade` (optional) | Update a git-installed module to a pinned commit; rolls back if it fails. An older version needs `--allow-downgrade`. |  |  |
| `report show` | `--kind` | Operator report: health, usage, security or changes (redacted; M9). | yes | yes |

## Dashboard tab

The Signalbox tab in the Hermes dashboard talks to the plugin's own routes under `/api/plugins/signalbox`, which
pass a fixed list of operations to the loopback API under the dashboard profile ("Dashboard" column above).
Writes are refused for requests that do not come from the dashboard page itself.

| Route | Serves |
|---|---|
| `GET /modules` | One row per module: `module list` plus summary, state in words, source, links, update text and missing grants. The Health cell comes from `module health --probe`: a check that raises is shown as failing and does not stop the module |
| `GET /modules/{id}` | `module show` |
| `GET /screen/{id}` | The module screen (ADR-0016): a summary line and five sections in order: configuration (declared settings in effect, the file they come from; since 1.2 also the change form: a field per setting that is not sensitive, the requested permissions, the start mode; on the resources screen also the registry: the catalog and staged imports, the models and their state, the pools in order with who uses them, and the router's paid-models card, each control adding a pending change), controls (Start and Stop with the module's stated effect, each action with its command for a terminal and for chat, a button for an action that changes nothing and needs no values, and since 1.2 a form for an action that changes state while the module runs), status (state, health, start mode, version, hosting process, each panel as labelled fields and tables), results, log and report. Reads only |
| `GET /modules/{id}/actions/{action}` | Run one action that needs no values and returns `result` plus `view` (summary, fields, tables). It runs as the model actor, so the core refuses every action not registered read-only |
| `GET /core` | The core screen: the same five sections for Signalbox itself (configuration in effect, commands, hosting, audit chain, machine, report headlines, the 20 newest audit records as sentences). Reads only |
| `POST /modules/{id}/activate`, `/deactivate` | Start or stop a module |
| `POST /modules/{id}/mode` | Set the start mode (`auto`, `manual`, `disabled`); it cannot grant anything, and `auto` starts nothing that lacks a grant |
| `POST /change/check` | 1.2, ADR-0019: `{op, args}` for one change the module screen offers (`config set`, `module grant`, `module revoke`, `module mode`, `module activate`, `module deactivate`, `module action`), passed to `change check`; anything else is refused before the core. Answers the check: summary, findings, `next` (`apply`, `apply anyway` or `none`) and `check_id` |
| `POST /change/apply` | `{check_id, apply_anyway?, reason?}`: `change apply` for exactly that check. A high finding needs `apply_anyway` with a reason; a critical one is refused |
| `POST /change/undo/{id}` | `change undo` for one recorded change, checked like any change |
| `GET /changes` | `change list`: the 50 newest changes and the recent configuration sessions |
| `GET /change/recap?session={id}` | `change recap` for one session, plus `view` (title, changes as sentences, security groups) |
| `POST /change/finish` | Finish and review: `change finish`, plus `view` |
| `POST /change/undo_session/{id}` | `change undo_session`: the whole session, newest first, or nothing |
| `GET /labels` | The label table behind the tooltips and the legend (the glossary in the user guide, section 12) |
| `GET /report/{kind}` | `report show`, plus `view`: what the page lays out (module rows with failures first, refusals grouped with a count, changes as sentences, usage lines per source) |
| `GET /inbox?state=open\|acked\|all` | The stored `items`, plus `groups` (identical notices merged with a count, severity and detail fields labelled) and `open` (how many are still open) |
| `POST /inbox/{id}/ack`, `/inbox/ack_all` | Acknowledge one notice or all open ones |
| `GET /panel/{id}/{panel}` | A module's panel data |

Since 1.2 settings, grants of requested permissions and module actions that change state are served, only through `POST /change/check` and `/change/apply`. Installs, updates, removal, sensitive settings and grants a manifest does not request are not served: use the command line or `/signalbox` in a chat.

## Hermes tools and command

| Name | Arguments | Notes |
|---|---|---|
| `signalbox_modules` | `action`: list, show, activate, health, run; `id`; `name` and `args` for run | `run` reaches read-only module actions only; results are wrapped as `{"untrusted_data": ..., "note": ...}` |
| `signalbox_audit` | `action`: verify, tail; `n` | |
| `signalbox_host` | none | Host profile |
| `signalbox_request_change` | `id`, `name`, `args` | Since 1.2. Asks for one module action that changes state. A `pre_tool_call` hook checks it on the change path and hands it to Hermes's approval prompt (module, action and its meaning, every argument, the check's findings), with a fresh rule key per call; it runs only after a person answers once, session or always for that call, with exactly those arguments, within 15 minutes. Blocked before the prompt: approvals bypassed or not known to be on, a read-only action, a request that cannot be checked, a high or critical finding. Audited as actor `hermes-approved` (`requested_by` hermes, `approved_by` the user) |
| (tool gate) | | Since 1.2 (ADR-0020). Not a tool: Signalbox's `pre_tool_call` callback first asks every running module with `hermes.tool_gate` (the bundled `breaker`) whether the tool call may run. A block reaches the model as "This tool call was stopped by the <module> module (<reason>)", is audited as `module.tool_blocked`, and wins over the approval step above |
| `/signalbox <noun> <verb> [args]` | as the CLI, `key=value` arguments; `json=true` for the payload | Runs as the operator (`user` actor); replies in Markdown |

## Core settings (`<data_dir>/config.toml`)

| Key | Default | Meaning |
|---|---|---|
| `data_dir` | plugin data directory | Absolute path for all state (also `SIGNALBOX_DATA_DIR`) |
| `[api] enabled` | `false` | Start the loopback control API in the hosting process (needed by the dashboard) |
| `[api] port` | `0` | Port; `0` picks a free one (written to `api.port`) |
| `[log] level` | `INFO` | DEBUG, INFO, WARNING, ERROR |
| `[host] profile` | `auto` | auto, tiny, laptop, workstation, server: capacity defaults |
| `[tools] git` | first runnable `git` on `PATH` | Absolute path of the git used by module updates. When set, only this git is used. `config show` prints the git in use (`tools.git`) |
| `[modules.<id>]` | | Module settings: see each module's README |

## Audit actions

Core actions (detail values are redacted before writing):

`api.start_failed`, `audit.acknowledged`, `audit.verify_failed`, `change.applied`, `change.refused`, `core.hosting_acquired`, `core.migrated`, `core.not_hosting`, `core.tick_failed`, `event.depth_exceeded`, `event.handler_failed`, `fs.read`, `fs.read_failed`, `hermes.config.rollback`, `hermes.config.write`, `module.action`, `module.activated`, `module.auto_skipped`, `module.deactivate_failed`, `module.deactivated`, `module.delegation_failed`, `module.delegation_refused`, `module.failed`, `module.gate_blocked`, `module.gate_rejected`, `module.hook_failed`, `module.hook_timeout`, `module.job_skipped`, `module.job_timeout`, `module.middleware_rejected`, `module.mode_changed`, `module.notify`, `module.rejected`, `module.reloaded`, `module.removed`, `module.rolled_back`, `module.tool_blocked`, `module.transform_paused`, `module.update_check_failed`, `module.update_previewed`, `module.update_rejected`, `module.updated`, `module.verified`, `net.request`, `policy.denied`, `policy.grant_refused`, `policy.granted`, `policy.grants_removed`, `policy.revoked`, `process.spawned`, `secret.backend_added`, `secret.backend_removed`, `secret.leak_blocked`, `secret.unavailable`, `secret.used`, `trigger.failed`.

Module actions are recorded as `module.<id>.<name>`:

| Module | Actions |
|---|---|
| `activation` | `module.activation.drift`, `module.activation.expired`, `module.activation.preset_add`, `module.activation.preset_remove` |
| `breaker` | `module.breaker.acknowledged`, `module.breaker.tripped` |
| `inbox` | `module.inbox.ack_all` |
| `meter` | `module.meter.quota_add`, `module.meter.quota_remove`, `module.meter.threshold` |
| `offload` | `module.offload.offload` |
| `resources` | `module.resources.bound`, `module.resources.import_applied`, `module.resources.list_edited`, `module.resources.list_removed`, `module.resources.listed`, `module.resources.pool_created`, `module.resources.pool_deleted`, `module.resources.pool_member_added`, `module.resources.pool_member_removed`, `module.resources.priority_set`, `module.resources.state_set`, `module.resources.unbound` |
| `router` | `module.router.auto`, `module.router.budget`, `module.router.back`, `module.router.hard_stop`, `module.router.keep`, `module.router.paid_decision`, `module.router.paid_passthrough`, `module.router.pin`, `module.router.primary_set`, `module.router.quota_passthrough`, `module.router.rule_add`, `module.router.rule_remove`, `module.router.rules_set`, `module.router.spend_limit`, `module.router.timeout_charged`, `module.router.timeout_committed`, `module.router.timeout_fallback`, `module.router.timeout_passthrough` |
| `scanner` | `module.scanner.scan` |
| `secrets` | `module.secrets.expiry_set`, `module.secrets.rotated` |
| `supervisor` | `module.supervisor.ack`, `module.supervisor.alert` |
| `updates` | `module.updates.checked` |
| `workers` | `module.workers.loop_refused`, `module.workers.role_remove`, `module.workers.role_set`, `module.workers.stuck`, `module.workers.team_remove`, `module.workers.team_set` |

## Events

| Type | Published by | Data |
|---|---|---|
| `core.notify` | notify broker (any module with `notify`) | `module`, `severity`, `title`, `detail` (redacted, capped) |
| `meter.threshold`, `meter.exhausted` | meter | `quota`, `scope`, `metric`, `percent`, `used`, `limit`, `period`, `period_end` |
| `supervisor.alert` | supervisor | `key`, `severity`, `message` |
| `scanner.finding` | scanner | `severity`, `title` |
| `workers.loop` | workers | `role`, `goal_sha` |
| `workers.stuck` | workers | `role`, `child`, `minutes` |
| `trigger.fired`, `trigger.skipped` | scheduler | `trigger`, `owner` (and `reason` when skipped) |
| `module.*`, `module.rejected` | lifecycle | `module` and the audit detail; `path`, `reason` for rejected |

Subscribing to `*` or to `core.*` events needs `core.read`.

## Data directory

| Path | Contents |
|---|---|
| `config.toml` | Settings (you edit it) |
| `state.db` | Grants, module state, audit anchor |
| `audit/` | Hash-chained audit log (`audit-NNNNNN.jsonl`) |
| `logs/` | Per-stream JSON Lines logs, 20 MB per stream plus one rotated file |
| `modules/` | Modules you installed from git (run as subprocesses) |
| `staging/` | Update staging, previous versions (3 kept), SBOM deltas |
| `backup/` | State database backups taken before schema migrations |
| `host.lock`, `api.token`, `api.port` | Hosting lock; API token and port (user-only permissions) |
