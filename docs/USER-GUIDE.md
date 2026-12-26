# User guide

Signalbox is a Hermes plugin with a small core and modules you switch on one at a time. Nothing a module does is
allowed until you grant it, and everything that changes is written to a hash-chained audit log. Command and
setting details: [REFERENCE.md](REFERENCE.md). Security model and its limits: [DESIGN.md](DESIGN.md) section 4.
Upgrading from release 1.0.x under the plugin's former name: [UPGRADING-1.1.md](UPGRADING-1.1.md).

## 1. Install

Needs Hermes Agent 0.22 or newer and Python 3.11 or newer. Signalbox has no Python dependencies.

```bash
# pin an exact release commit (recommended): see the release page for the SHA of a tag
hermes plugins install vicberger-com/hermes-signalbox --ref <40-character commit SHA>
# or with pip, which also installs the `signalbox` command
pip install "git+https://github.com/vicberger-com/hermes-signalbox@<40-character commit SHA>"
```

**Install by owner/repository and commit.** Signalbox is not in the Hermes plugin catalog, so
`hermes plugins install` needs the repository and a pinned commit. Always pass
`vicberger-com/hermes-signalbox` with `--ref <SHA>`. Because this repository is not in
the catalog, the install prints `Warning: custom (unreviewed) source — not from the Hermes catalog.`; that is
expected.

Releases carry `SHA256SUMS`, a CycloneDX SBOM of what the wheel installs, and a build provenance attestation
(`gh attestation verify <file> -R vicberger-com/hermes-signalbox`). Pin a commit SHA, not a tag name, for
both routes: tags are annotated but not yet signed.

The two routes differ in one way: Hermes 0.23 shows a plugin's dashboard tab only for plugins installed into a
plugins directory, so the Signalbox tab (section 5) needs `hermes plugins install`. A pip install provides the
plugin, the `signalbox` command and the model tools, without the tab; the wheel carries the dashboard files
under `hermes_signalbox/_plugin/` for when Hermes supports that.

Signalbox has no Python dependencies, and its `plugin.yaml` says so (`python_runtime: external`), so
`hermes plugins install` only places the plugin in the profile's plugins directory; Hermes's own environment is
not changed.
If `hermes plugins enable signalbox` asks whether the plugin may replace built-in tools, answer no
(`--no-allow-tool-override`): Signalbox replaces none.

With a plugin install, run the command line through Hermes for the profile, `hermes -p <profile> signalbox
<noun> <verb> ...`; every `signalbox ...` command in this guide works that way. The `signalbox` command itself
comes with the pip route.

## 2. First run

**Which data directory.** Signalbox keeps its state, grants, audit log and `config.toml` in one data directory.
A Hermes session uses the profile's plugin data directory; the `signalbox` command uses a platform default
(`%LOCALAPPDATA%\signalbox`, `~/Library/Application Support/signalbox` or `~/.local/share/signalbox`). These
are **two different stores** unless you point both at one: set `SIGNALBOX_DATA_DIR` (or pass `--data-dir`, which wins over the variable) to
the same absolute path everywhere. `hermes-signalbox config show` prints the directory in use and why it was chosen
(`data_dir_source`).

**Which process hosts modules.** Only one process hosts modules for a data directory: the Hermes gateway (or,
without a gateway, the Hermes process that runs your turns), or `hermes-signalbox api serve`. A one-shot command such
as `hermes gateway status` or `hermes signalbox ...` never becomes the host. If something else holds the
directory when Hermes starts, Hermes takes over within seconds of it letting go (audit record
`core.hosting_acquired`). `hermes-signalbox config show` prints the hosting process (`hosting.pid`). Commands marked `[daemon]` in `signalbox <noun> --help` (activate,
deactivate, health, panel, action, update, preview, rollback, check_updates, report) need that hosting process
with its loopback API. Other commands (list, show, grant, revoke, mode, remove, audit, config) work directly on
the data directory; `remove` only while no other process hosts it. A process that runs turns without hosting writes one `core.not_hosting` audit record.

For the commands in this guide, start the daemon first in its own terminal and leave it running (Ctrl+C stops
it):

```bash
hermes-signalbox api serve              # step 0: hosts the modules and the loopback API
```

Then, in another terminal:

```bash
hermes-signalbox module list            # every module, its status, mode and requested capabilities
hermes-signalbox audit verify           # the audit chain is intact
hermes-signalbox config show            # data directory in use, why, and core settings
```

In a Hermes session the same operations are under `/signalbox`, for example `/signalbox module list`.

Exit codes: 0 success, 1 error or a failed result, 2 usage error (unknown name or invalid value), 3 refused by
policy (capability not granted, or not declared by the module).

**When Hermes hosts the modules** (Hermes Desktop, or any running gateway: it serves every profile and loads the
plugin as soon as it is enabled). The gateway is then the hosting process, so do not start `hermes-signalbox api
serve` for that profile; it reports that another process hosts modules. What works:

| You want to | Do |
|---|---|
| Grant, revoke, set modes, read the audit log, show config | The command line as usual (`hermes -p <profile> signalbox ...`); it works on the data directory. Hermes applies a new mode or a revoke within its next tick (15 s): `disabled` stops a running module, `auto` lets the model start it, a revoked required capability stops the module |
| Remove a module | `/signalbox module remove <id>` in a Hermes chat; the command line refuses while Hermes hosts |
| Start or stop a module, check its health, run any module action | `/signalbox <noun> <verb> ...` in a Hermes chat of that profile, for example `/signalbox module activate router` |
| Use the command line for those too | Set `[api] enabled = true` in `<data_dir>/config.toml` and restart Hermes. The API inside Hermes serves `module activate`, `deactivate`, `health`, `panel` and read-only actions; anything else is refused with a message naming `/signalbox` |
| Apply a changed `config.toml` | Restart Hermes; settings are read when the plugin loads |

Modules in `auto` mode whose grants are complete start whenever Hermes loads the plugin. Module status is kept
per process: `module list` from the command line shows `verified` for a module Hermes is running. The audit log
(`module.activated`) and `/signalbox module health <id>` show the hosting process's view.

## 3. Grant capabilities and activate a module

Each module's README lists what it requests and why. A module starts only when every capability it needs to
start is granted; `module show` lists any that are missing under `missing_grants`. Optional capabilities turn
on extra features and can be granted later.

| Module | Needed to start | Optional | Default mode |
|---|---|---|---|
| `activation` | `hermes.config.write`, `hermes.hooks`, `ui.panel` | | auto |
| `breaker` | `hermes.hooks`, `hermes.tool_gate`, `notify`, `ui.panel` | | manual |
| `inbox` | `core.read`, `ui.panel` | | auto |
| `meter` | `hermes.hooks`, `ui.panel` | `fs.read` | auto |
| `offload` | `net.outbound`, `ui.panel` | `process.spawn` | manual |
| `resources` | `fs.read`, `ui.panel` | | auto |
| `router` | `hermes.hooks`, `ui.panel` | `llm.free`, `llm.paid` | auto |
| `scanner` | `process.spawn`, `schedule`, `ui.panel` | `notify` | manual |
| `secrets` | `process.spawn`, `secrets.read`, `ui.panel` | | auto |
| `supervisor` | `core.read`, `schedule`, `ui.panel` | | auto |
| `trimmer` | `hermes.output`, `ui.panel` | | manual |
| `updates` | `core.read`, `schedule`, `ui.panel` | `notify` | manual |
| `workers` | `hermes.delegation`, `hermes.hooks`, `schedule`, `ui.panel` | `llm.paid` | auto |

Grant only what you want the module to do, then start it (the daemon from section 2 must be running):

```bash
hermes-signalbox module show router
hermes-signalbox module grant router --capability hermes.hooks
hermes-signalbox module grant router --capability ui.panel
hermes-signalbox module activate router               # [daemon]
hermes-signalbox module health router                 # [daemon]
hermes-signalbox module mode router --mode auto       # start it with every hosting process
```

Grants and start modes are stored in the data directory and survive restarts of Hermes and of the daemon; you
grant once. A `manual` module never starts on its own, even with every grant: start it yourself.

A grant only records consent; it never starts a module. In a running Hermes, a module whose last missing grant
you just gave stays stopped until you start it (`/signalbox module activate <id>` in a chat, or the command
line through the API, section 2) or until Hermes next loads the plugin, which starts `auto` modules whose grants
are complete.

`module revoke` withdraws a capability (a module that needs it stops, in a running Hermes within 15 s). `module mode <id> --mode disabled` keeps a
module from starting. Removing a module (`module remove`) always drops its grants; `--keep-data` keeps only its
stored data.

Module settings live in `<data_dir>/config.toml` under `[modules.<id>]`; each module README lists its keys, and
`config show --module <id>` prints each one with its value, default, source and meaning. Since 1.2,
`config set --module <id> --key <key> --value <value>` (or the module screen's change form, section 5) checks
the value against the declaration, changes only that line, keeps a backup and restarts the module with it; when
the module does not start with the new value, the old file is put back. `change undo <id>` reverses it. If you
edit the file by hand instead, restart the hosting process.

## 4. What the model may do

The tools reach the model in the next chat after you enable the plugin: Hermes adds a plugin's tools to new
sessions only (`hermes plugins enable` prints `deferred: tools (next session)`), so start a new chat before
asking the model to use them. `/signalbox` commands work at once.

Hermes's model gets four tools: `signalbox_modules` (list, show, activate, health, and read-only module
actions), `signalbox_audit` (verify, tail), `signalbox_host`, and since 1.2 `signalbox_request_change`. The model may start only modules you set to
`auto` mode whose required capabilities you granted; a module you keep `manual` is yours to start. Everything else (grants, modes, removal,
deactivation, updates, budgets, settings, acknowledgements) is for you only, and the core refuses it for the
model actor. Module output reaches the model labelled as untrusted data.

**A change the model asks for (since 1.2).** With `signalbox_request_change` the model can ask for one module
action that changes state, for example switching a model on in the resources registry. Hermes shows you its
own approval prompt with the module, the action and what it means, every argument, and what Signalbox's check
found. It runs only if you approve, and only that one call: answering "session" or "always" does not approve the
next one. Denying, not answering in time, or having nobody there to answer leaves everything as it was. When
Hermes's approvals are bypassed (`--yolo`, `/yolo`, `approvals.mode: off`) Signalbox refuses these requests,
because then no person approves them; Hermes's smart approval does not count as a person either. A change the
check finds risky (high or critical) is never offered for approval; apply it yourself with `--apply-anyway
--reason`. The audit log records you as approver and the model as requester, and `change undo <id>` undoes it.

**Stopping a runaway turn (since 1.2).** The `breaker` module stops a turn that keeps calling a tool that fails
with the same error (5 times in a row by default) or that spends tokens faster than a rate you set
(`tokens_per_minute`, off by default). It then blocks every further tool call, with a sentence that tells the
model why, and every next turn, and raises one Inbox notice. Nothing more runs until you lift it:

```bash
hermes-signalbox module action breaker --action acknowledge
```

The model cannot lift its own stop. The breaker starts `manual` and needs its own permission,
`hermes.tool_gate`, so it does nothing until you grant it and start it. It sees only a fingerprint of each error,
never the error text, the tool's arguments or its output. Its README has the details.

These rules apply to the Signalbox tools. A model that also has an unrestricted shell running as your user can
do what your user can, including running `signalbox` itself; use Hermes's own command approval or sandboxing
for that.

## 5. Dashboard

Set `[api] enabled = true` in `config.toml` and restart Hermes. The Hermes dashboard then shows a **Signalbox**
tab with five views: Models, Modules, Inbox, Reports and Signalbox core. Requests go through Hermes's authenticated dashboard to a
loopback API that serves a fixed list of operations (section "What the page cannot do" below). The tab uses the
plugin's own data directory; no extra setting is needed for it to find the API.

The page opens with a collapsed **What is this page?** introduction, and each view starts with a line saying
what it is for. **Refresh** reloads the view you are on: the button reads "Refreshing…" while it works, and the
time beside it ("Updated 14:02:07") is when the page last loaded.

### Modules

One row per installed module:

| Column | What it shows |
|---|---|
| Module | The module's name, an **About** control (ⓘ), a **Details** button that opens its screen, and one sentence on what it does |
| State | **Running**, **Not running**, **Needs permissions** or **Error**. A running module whose own check reports a problem shows it underneath. Point at the state, or move to it with Tab, for the meaning; Esc closes the note |
| Start mode | A selector: **Starts with Hermes**, **Manual start** or **Disabled**. Changing it takes effect at once and is written to the audit log; choosing **Disabled** for a running module stops it, so it asks first |
| Version | The installed version |
| Action | **Start** or **Stop**. Both ask first, saying what the change does in the module's own words, and act only when you confirm |

A line above the table counts the modules that are running, failed and waiting for permissions.

**About** (ⓘ) opens on pointing at it, on moving to it with Tab, and on a click or tap; Esc closes it. It says where the module comes from ("Bundled and updated with Signalbox", or the git commit and channel with its last known update state), how it runs, which permissions it has and which it asked for and was not given, its licence, and links to its repository and documentation where the module names them. The page never contacts the network: an update state is what the `updates` module last found (section 7). What is out of the ordinary is shown beside the name without opening anything: **From git**, **Update available**, **Update check failed**.

A button that cannot work is disabled, with the reason beside it. A module that still needs permissions lists
them in plain words with the command that grants the first one, ready to copy. If an action is refused anyway,
the row shows "Refused:" and the reason, and keeps it until your next action. If the request was sent but no answer
came back, the row says "Outcome unknown" instead: the change may have been applied, so press **Refresh** and look
before trying again. **What the columns mean**, folded away under the table, explains
every state and start mode; the same words are in the glossary (section 12).

### A module's screen

**Details** on a module's row opens its screen; **← All modules** goes back. The address ends in
`#module=<id>` (for example `#module=router`), so a screen can be bookmarked. The screen starts with one line
on the module's state, then five sections:

| Section | What it shows |
|---|---|
| Configuration | Every setting the module reads: the value in effect, its default, where it came from and what it means. A sensitive setting shows only "set" or "not set". Since 1.2 also the change form: a field per setting that is not sensitive, the permissions the module requests (grant or revoke) and its start mode. Each change you make is added to a pending list; **Check** shows what it does and what the check found, and nothing changes until **Apply** (see "What the page cannot do" below). The resources screen also shows its registry: the catalog and staged imports, each model with its state, the pools in order with who uses them, and the router's paid-models card; each control there adds a pending change too |
| Controls | **Start** and **Stop** (they ask first, as in the list). Each of the module's actions with what it does and whether it changes anything. An action that only reads and needs no values has a **Run** button and shows its result here; every other action is a command for a terminal and the same command for chat, each with a **Copy** button. Permissions, updates and removal are commands too |
| Status | The state, start mode, health, permissions and the process it runs in, then each of the module's panels as labelled fields and tables |
| Results | What the module did over a period, measured against the standard it states: one sentence first (whether the standard is met), the standard itself, the numbers and any tables, with **24 hours**, **7 days** and **30 days** to choose (7 days at first), and the same as a command: `module results <id> --period 7d`. The router shows requests routed and not routed, with the reason for each one not routed; the meter shows responses, tokens, estimated cost and cache use per model and day. Every bundled module reports results; each README states its standard and what it counts. A module that is not running says so |
| Log and report | The newest audit records about the module (who did what, when) and the newest lines of its own log (the event and its details), each newest first, with the commands that show more: `audit tail --module <id>` and `module log <id>` |

### The Models area

The **Models** view, the first in the tab, is where you choose which models Hermes uses and when it changes them.
Everything in it is done with buttons and fields on the page. This release works within the one provider your main
conversation already uses. Writing Hermes's own model, provider and profile settings, a primary on another
provider, subagents on other providers, the list of Hermes instances and projects come in the next release (plan 2,
behind its own decision record); the Settings tab says so.

**The status strip** sits above the tabs and always answers "which model am I on, and why?". It shows a light with
its word (**in use**, **switched**, **failing** or **not known**), the model in use, and a
sentence such as "your primary, in use", "quota used up, on another model until 15:00" or "kept by you". When the
model changed since you last looked, it says **Changed**; **Seen** clears that. While Signalbox has moved you off
your primary, the strip offers **Keep**, which stays on the model now in use and stops Signalbox moving you back,
and **Back now**, which returns to your primary at the next request. A subagent that was handed work is shown
on a line under the strip; the strip cannot stop it.

**Models** is your short list, at most 20 models. Each row shows the light, the model, what it is good at, its
cost (**Free**, **Subscribed**, **Paid** or **Self-hosted**) and today's use. **Make primary** sets the model the main
conversation starts on. A row's menu changes what it is good at and its cost, sets a quota on it, and **Remove from
my list**. A model that is still in use (your primary, or a subagent's model) is not removed on its own: the page
asks which model should take over for each use, and puts the replacements and the removal in one set of changes.
**Add a model** lets you pick from the provider's models; a paid model Signalbox has no price for asks you for its
price per million tokens (input and output), and without one it cannot be added as paid. A subscribed model costs
nothing per use and never counts toward the daily limit.

Adding a model does not change what your conversation uses. The first **Make primary** hands your list to the
router: from then on it chooses among the listed models, and models you add later join it.

**Subagents** shows each helper (such as Research) with what it is for, the model it uses and its cost. **Change**
opens a picker; **Use this model** and **Cancel** apply or drop your choice. **Add a subagent** takes a name, one
sentence on what it is for (Hermes reads that sentence when it chooses a subagent) and a model; a Research subagent
is offered first, because the deep work rule uses it.

**When to switch** lists the rules, each with a switch and a sentence you can read aloud:

- **Quota rule:** when your primary runs out of quota, use a model you name (default: the best free model on your
  list) until the quota resets, then go back. A subscription that reports its limit is left alone for the time you
  set. **Set a quota on your primary** appears when Signalbox does not know the primary's quota.
- **Deep work rule:** hand research to the Research subagent, then return to your primary. It is on while a Research
  subagent exists, and the page says that Hermes decides when to hand work off.
- **Failure rule:** when a model fails, try the next one on your list and leave the failed one alone for the time
  you set.
- **Spending rule:** spend at most an amount a day on paid models, then either **stay on free models** or **stop and
  ask me**. Click the amount or the choice to edit it.

**The daily limit, in plain words.** It counts all paid spend of the day (UTC), the main conversation and subagents
together. Requests already running when it is reached finish, so today's spend can show a little more than the
limit; no new paid request starts. After the limit is reached you choose one of two things. With **stay on free
models**, Signalbox goes on with free and subscribed models. With **stop and ask me**, new turns in the main
conversation are blocked with a message until you raise the limit (subagents cannot be blocked). Whichever you
choose, when the limit is reached and no free model can take over, Signalbox pauses your conversation instead of
using a paid model: a new turn in the main conversation is blocked with that message when Hermes is set to a paid
model or to one that is not on your list and no free model on your list can take it right now (for example, they
are resting after errors). The same holds while today's spend cannot be read. A paid model with no known price
cannot be used while a limit is set, because its cost could not be counted; enter its price on the model's row.
While a limit is set, a model that is not on your list counts as a paid model with no known price. Signalbox sends a
free model from your list in place of either, and when no free model can take over, it pauses your conversation
with the same message even before the limit is reached. Spend counts only while Signalbox has a fresh total from the meter. After more than 30 seconds without
one, today's spend counts as unknown, so paid models are paused until it is read again. Paid models also need your
permission to use them: setting the first limit is one change with two steps, applied with one **Apply**. The limit
is set first, then the permission ("Let Signalbox use paid models"), whose money warning the page shows before you
apply. If the change stops after the first step, the limit is set but paid models are not allowed yet, so nothing is
paid for; set the amount again to finish, or **Undo** the limit.

Every change goes through the same steps: the page shows what will change, checks it, and applies nothing until you
press **Apply**; a finding that needs a reason asks for one, and **Cancel** drops the whole set. Each applied step has
an **Undo**.

**History** lists what Signalbox did over the last **24 hours**, **7 days** or **30 days**, newest first: when, what
changed, why, and how long it lasted, with an **Undo** beside each change that can be put back.

**Settings** holds only one sentence in this release: "Instances and projects arrive in the next release."

### Signalbox core

The **Signalbox core** tab (address `#core`) shows Signalbox itself in the same five sections: the settings in
effect and the file they come from, the commands for the checks you run from a terminal, whether the audit chain
is intact and where Signalbox runs, the headline of each report, and the newest audit records as sentences.

### Inbox

Notices from Signalbox and its modules that need a person: a module failed, a limit was reached, something was
refused. It needs the `inbox` module running (section 6). Each notice shows when it arrived, how serious it is
(a word and a symbol, with the meaning on focus), which module sent it, and its details as labelled fields.
Identical notices are merged into one with a count. Show **Open, Acknowledged or All** with the buttons above the
list; **Acknowledge** marks a notice (or every copy of a merged one) as seen, and the Inbox tab shows how many
are still open. Notices stay on this computer, and the model cannot list or acknowledge them.

### Reports

Choose Health, Usage, Security or Changes. Each report starts with a one-line summary and the question it
answers, then a table: modules with what each still needs, refusals grouped with a count, or changes as
sentences ("Dashboard started router"), with times in your time zone. A broken audit log is announced as an
alert. The stored report is under **Raw data (JSON)** at the bottom, collapsed until you open it. Reports only
read; choosing one changes nothing.

### What the page cannot do

The page can start and stop modules, set their start mode, run a module's actions that only read and need no
values, show reports and acknowledge notices. Since 1.2 it can also change a module's settings, grant and revoke
the permissions its manifest requests, and run its actions that change state, on the module screen's change form
(ADR-0019). Every such change is checked first and shown to you; nothing changes until you press Apply, a high
finding needs Apply anyway with a reason, and a critical one cannot be applied. Each applied change has an Undo,
and Finish and review shows what the session did to security. The page cannot install, update or remove a module,
change a sensitive setting, or grant anything a manifest does not request: for those it shows the exact command.

```text
hermes-signalbox module grant inbox --capability core.read      (terminal)
/signalbox module grant id=inbox capability=core.read            (Hermes chat)
```

## 6. Notifications and reports

The `inbox` module collects alerts from the supervisor, meter, scanner, workers and updates modules:

```bash
hermes-signalbox module grant inbox --capability core.read
hermes-signalbox module grant inbox --capability ui.panel
hermes-signalbox module activate inbox                # [daemon]
```

Reports (`--kind` is `health`, `usage`, `security` or `changes`; all need the daemon). When Hermes hosts the
modules, run them in a chat instead: `/signalbox report show kind=health` (a chat takes `key=value`; the
command-line form `--kind health` works there too). In the usage report, a module that
cannot report shows `unavailable: not installed`, `not active` or `action failed`.

```bash
hermes-signalbox report show --kind health
hermes-signalbox report show --kind security
```

## 7. Updates

Bundled modules update with Signalbox itself (`hermes plugins update signalbox`). Modules you installed
from git under `<data_dir>/modules` are updated by commit:

```bash
hermes-signalbox module check_updates                          # [daemon] installed commit vs the head of each channel
hermes-signalbox module preview <id> --ref <sha>               # [daemon] files changed, new permissions, notes, digest
hermes-signalbox module update <id> --ref <sha> --digest <digest>
hermes-signalbox module rollback <id>
```

When Hermes hosts the modules (section 2), `check_updates`, `preview`, `update` and `rollback` are chat-only:
run them as `/signalbox module check_updates` and so on in a Hermes chat. The API inside Hermes does not serve
them, so the command line refuses them there with a message naming `/signalbox`.

Updates run git. Signalbox uses the first git on `PATH` that it can actually run (on Windows with Hermes
Desktop, the packaged copy that comes first on `PATH` cannot be run by other programs, so a Git for Windows
install behind it is used). To choose one, set `[tools] git = "<absolute path>"` in `config.toml`;
`hermes-signalbox config show` prints the git in use.

An update that adds capabilities, hosts, secrets or contributions, or weakens isolation, is refused unless you
pass `--accept-wider`. An update to an older version (by the manifest's version number; a pre-release counts as
older than its release) is refused unless you pass `--allow-downgrade`; `module preview` shows `downgrade: true`.
A failed health check rolls the update back.

`module rollback` restores the version that the last update replaced. It refuses when that version's files were
changed after it was set aside, and it runs the health check afterwards: an unhealthy result is printed and the
command exits 1, so check the module before relying on it. The `updates` module checks on a schedule and alerts;
it never installs.

## 8. Audit log

```bash
hermes-signalbox audit tail --n 50
hermes-signalbox audit tail --module router --since 2d
hermes-signalbox audit tail --action module. --since 2026-11-29
hermes-signalbox audit verify
```

`--module` keeps the records about one module, `--action` one action (`module.activated`) or every action that
starts with a prefix ending in `.` (`module.`), and `--since` keeps what happened since a time: `30m`, `6h` and
`2d` count back from now, and a date or time such as `2026-11-29` is your local time. `--n` then counts the
records that match.

Each module also keeps its own log of its work, separate from the audit log:

```bash
hermes-signalbox module log router
hermes-signalbox module log router --since 6h --n 200
```

It shows the module's records oldest first: when, the event, and its details as labelled words. Only the log
streams the module declares are read, and only records Signalbox wrote for that module. The dashboard shows the
newest of both on the module's screen, under **Log and report**.

The dashboard's own clicks are recorded as **Dashboard**. Lists the dashboard reads to fill a page (the Inbox on
every load) are not recorded, because they change nothing; everything you type in a terminal or a chat and
everything the model runs still is.

If verification fails, the failure is recorded and reported until you investigate and run
`hermes-signalbox audit ack`. The audit log and its anchor are on your disk: they detect changes, but someone who can
rewrite both files as your user can forge history.

## 9. Uninstall

First note the data directory in use (`data_dir` in the output), since the plugin command goes away with the
plugin:

```bash
hermes -p <profile> signalbox config show
```

Then disable and remove the plugin:

```bash
hermes plugins disable signalbox
hermes plugins remove signalbox                          # also accepted: uninstall; pip route: pip uninstall hermes-signalbox
```

`hermes plugins disable` asks the running gateway to reload its plugins. When it prints `The running gateway
reloaded its plugins and unloaded signalbox`, Signalbox has stopped there: its modules are deactivated
(audit reason `unload`), the loopback API is closed and `api.port` / `api.token` are removed, and the data
directory is free. When it prints that the gateway refused, or that no running gateway answered while one is
running, restart it (`hermes gateway restart`) before removing the plugin. `hermes plugins remove` only deletes
the plugin files; it does not stop anything that is still running.

The data directories are left in place; delete them yourself if you do not need the audit history (audit log,
state, logs, `config.toml`):

- the plugin's data directory in the profile's Hermes home, `plugin-data/agent-plugin-signalbox-<digest>`
  (the `data_dir` you noted; a `data_dir` plugin setting or `SIGNALBOX_DATA_DIR` points it elsewhere);
- with the pip route, the `hermes-signalbox` command's own directory (section 2), unless `SIGNALBOX_DATA_DIR`
  or `--data-dir` pointed it at the same place;
- after an upgrade from the plugin's former name, the old data directory that 1.1.0 copied from; see
  [UPGRADING-1.1.md](UPGRADING-1.1.md).

## 10. Running the daemon as a service

Use this only when no Hermes process hosts the data directory: a pip install with a data directory of its own,
or Hermes not running on that machine. Under Hermes the gateway already is the service (section 2).

Run `hermes-signalbox api serve` from a service manager that starts it at logon and restarts it if it stops. The
daemon needs no administrator rights; run it as your own user, with the same `SIGNALBOX_DATA_DIR` that your
`signalbox` commands use. After a crash, the next command removes the daemon's stale `api.port` and
`api.token` and reports that no daemon is running.

The Windows recipe was run end to end on Windows 11 (1.1): start, commands through the daemon, a hard kill,
restart, and stop. The systemd and launchd recipes follow each service manager's documented form and have not
yet been run end to end.

Windows (Task Scheduler, as your user, no administrator rights). Replace the program path with the output of
`where signalbox` and the data directory with yours; passing `--data-dir` keeps the task independent of
environment variables:

```powershell
$exe     = "C:\Path\To\hermes_signalbox.exe"
$action  = New-ScheduledTaskAction -Execute $exe -Argument '--data-dir "C:\Path\To\data" api serve'
$logon   = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$watch   = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)
$set     = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit 0
Register-ScheduledTask -TaskName "Signalbox daemon" -Action $action -Trigger @($logon, $watch) -Settings $set
```

Task Scheduler's "restart on failure" setting only retries a task that fails to start; it does not restart a
daemon that stops later. The repeating trigger does: every 5 minutes it starts the task again, and
`IgnoreNew` makes that a no-op while the daemon runs. Task Scheduler does not keep the program's output; if the
task's "Last Run Result" is not 0x41301 (running), run the same command in a terminal to see the error.
Remove the task with `Unregister-ScheduledTask -TaskName "Signalbox daemon"`.

Linux (systemd user unit `~/.config/systemd/user/signalbox.service`, then
`systemctl --user enable --now signalbox`):

```ini
[Unit]
Description=Signalbox daemon

[Service]
ExecStart=%h/.local/bin/signalbox api serve
Restart=on-failure

[Install]
WantedBy=default.target
```

macOS (launchd agent `~/Library/LaunchAgents/com.vicberger.signalbox.plist` with `ProgramArguments` set to the
`signalbox` path, `api`, `serve`, and `RunAtLoad` and `KeepAlive` set to true; load it with
`launchctl load ~/Library/LaunchAgents/com.vicberger.signalbox.plist`).

`systemctl --user stop` and `launchctl unload` send a stop signal, and the daemon shuts down cleanly and removes
its `api.port` and `api.token`. Ending the task in Task Scheduler terminates the process instead; the next
`signalbox` command then removes the stale files.

## 11. Security notes (H3 evaluation)

**H3-26: Challenge context versioning.** The API challenge-response proof uses a static context string (`signalbox-api-v1:`). If the proof format ever changes, the context string will be versioned (e.g., `signalbox-api-v2:`). Clients should not hardcode the context string.

**H3-27: Unix environment variable hardening.** The process broker blocks dangerous environment variables on both Windows and Unix. On Unix, variables like `LD_PRELOAD`, `LD_LIBRARY_PATH`, `DYLD_INSERT_LIBRARIES`, `DYLD_LIBRARY_PATH`, `PYTHONPATH`, `PYTHONHOME`, `JAVA_TOOL_OPTIONS`, and variables with prefixes `LD_`, `DYLD_`, `PYTHON`, `SSH_`, `GPG_`, `PINENTRY_` are refused. See `src/hermes_signalbox/process.py` for the complete list.

## 12. Reading the output, and a glossary

Chat replies and command-line output are written for a person: a summary line first, then a table or a short
list with plain labels, then the next step when there is one. For example, `hermes-signalbox module list` on a
new install begins and ends with:

```text
0 of 12 modules running · 0 failed · 12 waiting for permissions

Next step: a module starts once it has every permission it needs. Grant one with hermes-signalbox module grant activation --capability hermes.config.write.
```

In a Hermes chat, `/signalbox module list` gives the same content as Markdown. At a terminal, the rows between
those two lines are a table when the window is wide enough, and one short block per module when it is not.

For scripts, ask for the data instead: `--json` at a terminal, before the noun or at the end of the command
(`hermes-signalbox module list --json`), or `json=true` in a chat (`/signalbox module list json=true`). Both
return the operation's payload unchanged from earlier versions. The model's tools always receive that payload,
never the text for people.

The tables below list every label the program shows, with its internal name (what `--json` and the audit log
contain) and its meaning. They are generated from the program's own label table, so they cannot drift from what
you see.

<!-- glossary:start (generated by tools/gen_glossary.py; do not edit by hand) -->
### Permissions

| Capability | Shown as | Meaning |
|---|---|---|
| `core.read` | Read Signalbox state | See the module list, audit records and reports. It cannot change them. |
| `fs.read` | Read files | Read the files and folders listed in its manifest, and nothing else. |
| `fs.write` | Write files | Create and change files in the folders listed in its manifest. |
| `hermes.config.write` | Change Hermes settings | Edit Hermes configuration; each change is audited and can be rolled back. |
| `hermes.delegation` | Run sub-agents | Hand tasks to Hermes sub-agents and choose which model they use. |
| `hermes.hooks` | Watch and steer Hermes requests | See Hermes events and act before a model call is made. |
| `hermes.output` | Edit Hermes output | Shorten or transform tool output before the model sees it. |
| `hermes.tool_gate` | Stop tool calls | Block Hermes tool calls, with a stated reason, before they run. |
| `hermes.tools` | Add Hermes tools | Offer its own tools to the model. |
| `llm.free` | Use free models | Make model calls on the free pool. No spend. |
| `llm.paid` | Use paid models | Make model calls on paid providers. This can cost money. |
| `net.outbound` | Network access | Connect to the hosts listed in its manifest, and to no others. |
| `notify` | Send alerts | Post notices to the Inbox. |
| `process.spawn` | Run programs | Start the programs listed in its manifest. |
| `schedule` | Run on a timer | Run its jobs on a schedule while Signalbox is hosted. |
| `secrets.read` | Use stored secrets | Use the secrets named in its manifest. Their values are never shown. |
| `ui.panel` | Show a dashboard panel | Add its panel to the Signalbox dashboard tab. |

### Module states

| State | Shown as | Meaning |
|---|---|---|
| `active` | Running | Started and doing its work. |
| `failed` | Error | Could not start or stopped with an error. The error text says why. |
| `stopped` | Stopped | Was running and has been stopped. Start it again to use it. |
| `verified` | Ready | Checked and installed, but not started. |

### Start modes

| Mode | Shown as | Meaning |
|---|---|---|
| `auto` | Starts with Hermes | Starts on its own once every permission it needs is granted. |
| `disabled` | Disabled | Never starts until you change its mode. |
| `manual` | Manual start | Starts only when you start it. |

### Notice severities

| Severity | Shown as | Meaning |
|---|---|---|
| `critical` | Critical | Act now: security or spending is at risk. |
| `high` | High | Act today: a module failed or a limit was reached. |
| `info` | Information | For your records. Nothing to do. |
| `low` | Low | Worth a look when convenient. |
| `medium` | Medium | Look at it soon: something is not working as intended. |

### Who did it

| Actor | Shown as | Meaning |
|---|---|---|
| `api` | Control API | A request through Signalbox's local control API, such as the command line while Hermes runs the modules. Before 1.2 the dashboard's clicks were recorded under this name too. |
| `cli` | CLI | A command typed in a terminal. |
| `core` | Signalbox | Signalbox itself, enforcing a rule or running a scheduled step. |
| `dashboard` | Dashboard | A click in the Signalbox dashboard tab. |
| `hermes` | The model | The Hermes model, through its Signalbox tools. |
| `hermes-user` | You (chat) | A /signalbox command typed in a Hermes chat. |

### Audit log actions

| Action | Shown as | Meaning |
|---|---|---|
| `api.start_failed` | Local API did not start | The local control API could not start; the detail says why. |
| `audit.acknowledged` | Audit problem acknowledged | An operator confirmed they looked into an audit-log failure. |
| `audit.verify_failed` | Audit check failed | The audit log failed its integrity check. Treat this as tampering until explained. |
| `change.applied` | Change applied | A change was checked and applied; the detail says what the check found and how it was approved. |
| `change.refused` | Change refused | A change was refused because its check found a critical problem. |
| `core.adapter_error` | Hermes adapter error | The link to Hermes hit an error and carried on. |
| `core.hosting_acquired` | Started hosting modules | This process took over running the modules. |
| `core.migrated` | Data copied from Switchyard | A 1.0.x data directory was copied to the new location. |
| `core.not_hosting` | Not hosting modules | Another process runs the modules for this data directory. |
| `core.tick_failed` | Scheduled step failed | A background step failed; the next run retries it. |
| `core.transform_skipped` | Output edit skipped | An output transform was skipped to protect the request. |
| `event.depth_exceeded` | Event loop stopped | Modules triggered each other too deeply; the chain was cut. |
| `event.handler_failed` | Event handler failed | A module failed while handling an event. |
| `fs.read` | File read | A module read a file it is allowed to read. |
| `fs.read_failed` | File read refused | A module tried to read a file and was refused or failed. |
| `hermes.config.rollback` | Hermes setting rolled back | A change to Hermes settings was undone. |
| `hermes.config.write` | Hermes setting changed | A module changed a Hermes setting; a backup was kept. |
| `module.action` | Module command run | A module command was run. |
| `module.activated` | Module started | A module was started. |
| `module.auto_skipped` | Auto-start skipped | A module set to start with Hermes was skipped; it lacks a permission. |
| `module.deactivate_failed` | Module stop failed | A module raised an error while stopping. |
| `module.deactivated` | Module stopped | A module was stopped. |
| `module.delegation_failed` | Sub-agent routing failed | A module failed while routing a sub-agent. |
| `module.delegation_refused` | Sub-agent routing refused | A sub-agent request was refused by a rule. |
| `module.failed` | Module failed | A module could not start or crashed. |
| `module.gate_blocked` | Request blocked | A module blocked a Hermes request by rule. |
| `module.gate_rejected` | Block ignored | A module tried to block a request without the right to. |
| `module.hook_failed` | Hook failed | A module failed while watching a Hermes event. |
| `module.hook_timeout` | Hook too slow | A module took too long on a Hermes event and was skipped. |
| `module.hooks_paused` | Hooks paused | A module's hooks were paused after repeated failures. |
| `module.installed` | Module installed | A module was installed. |
| `module.job_skipped` | Scheduled job skipped | A scheduled job was skipped because the last run was still going. |
| `module.job_timeout` | Scheduled job too slow | A scheduled job ran past its time limit. |
| `module.middleware_rejected` | Request change ignored | A module's change to a request was rejected. |
| `module.mode_changed` | Start mode changed | A module's start mode was changed. |
| `module.notify` | Alert sent | A module posted a notice to the Inbox. |
| `module.rejected` | Module rejected | A module failed verification and was not loaded. |
| `module.reloaded` | Module reloaded | A module's files were read again. |
| `module.removed` | Module removed | A module was uninstalled. |
| `module.rolled_back` | Update rolled back | A module was restored to its previous version. |
| `module.tool_blocked` | Tool call blocked | A module's tool gate stopped a Hermes tool call before it ran. |
| `module.transform_paused` | Output edits paused | A module's output edits were paused after failures. |
| `module.update_check_failed` | Update check failed | Checking a module's update source failed. |
| `module.update_previewed` | Update previewed | An update was staged for review; nothing was applied. |
| `module.update_rejected` | Update refused | An update was refused by a safety check. |
| `module.updated` | Module updated | A module was updated to a new version. |
| `module.verified` | Module verified | A module passed verification. |
| `net.request` | Network request | A module connected to an allowed host. |
| `policy.denied` | Permission refused | Something was refused because a permission is missing. |
| `policy.grant_refused` | Grant refused | A permission could not be granted; the module does not request it. |
| `policy.granted` | Permission granted | A permission was granted to a module. |
| `policy.grants_removed` | Permissions removed | All of a module's permissions were removed. |
| `policy.revoked` | Permission revoked | A permission was taken away from a module. |
| `process.spawned` | Program started | A module started an allowed program. |
| `secret.backend_added` | Secret store added | A secret store was connected. |
| `secret.backend_error` | Secret store error | A secret store returned an error. |
| `secret.backend_removed` | Secret store removed | A secret store was disconnected. |
| `secret.leak_blocked` | Secret leak blocked | A secret value was about to appear in output and was removed. |
| `secret.unavailable` | Secret unavailable | A module asked for a secret that could not be read. |
| `secret.used` | Secret used | A module used a stored secret (name only; the value is never recorded). |
| `trigger.failed` | Trigger failed | A lazy-start trigger failed to start its module. |
<!-- glossary:end -->
