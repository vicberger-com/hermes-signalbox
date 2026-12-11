# H6 release-candidate test plan (1.2.0)

The checks of [21-h6-prework.md](21-h6-prework.md) section 5 that need a real install: the validation gate
(question 13), the presentation gate (question 12), the operator usability gate, the live checks that tests
cannot make, and the counted acceptance run. 1.2.0 also ships the Models area (plan 1,
[25-models-area-prework.md](25-models-area-prework.md)); its live checks are section 7. They run in the Hyper-V
test VM `signalbox-test` (Q-SAFE-1 decision 2c; operator decision 2026-12-06), never on the workstation's own
Hermes.

The release candidate is a commit on `main`, as for 1.1.0: the main commit after both the last H6 pull request
(#272) and the Models area pull request. The release workflow publishes only `vX.Y.Z` tags, so a candidate has no
tag. Write its SHA here before starting: `RC = ________________________________________`.

Every finding gets a row in "Findings" at the end, with a disposition (fixed in #..., or recorded).

## 0. Before each run

1. On the workstation: `Stop-VM -Name signalbox-test -Force`, then
   `Restore-VMSnapshot -VMName signalbox-test -Name clean-hermes-2 -Confirm:$false` and `Start-VM -Name signalbox-test`
   (operator decision Q-SY-H6-VM-2 (a), 2026-12-09: the first checkpoint `clean-hermes` had a command-line Hermes
   with no provider and is not a baseline). Every run starts from the same clean Windows with the current Hermes
   Desktop, one connected provider whose main model answers a chat, Python, and no Signalbox.
2. In the VM: `hostname` prints `SIGNALBOX-TEST` (otherwise stop: this is the workstation), and
   `hermes --version` (note it; CI pins v0.23.2, the workstation's Desktop reports Hermes Agent v1.0.0).

## 1. Counted acceptance run (as for 1.1.0)

Counted only if every step passes in one go; a failure stops the run, gets a finding, and the run starts again
from step 0.

| # | Step | Expected |
|---|---|---|
| 1.1 | Snapshot of the Hermes home before the install (file list with sizes and hashes; `hermes plugins list`; `config.yaml`) | Saved for 1.9 |
| 1.2 | `hermes plugins install vicberger-com/hermes-signalbox --ref <RC>`, then `hermes plugins enable signalbox` | No prompt except the expected "custom (unreviewed) source" warning; answer no to replacing built-in tools (it replaces none) |
| 1.3 | `hermes -p default signalbox module list` | 13 modules, every one `verified`; none granted, none running (`breaker` included) |
| 1.4 | `hermes -p default signalbox audit verify` | Chain intact |
| 1.5 | `hermes -p default signalbox config show` | Data directory in the profile's `plugin-data`; source given |
| 1.6 | A chat in Hermes Desktop: a normal question, then `/signalbox module list` | The chat works; the reply is the Markdown table |
| 1.7 | Another profile, if the VM has one | Unaffected |
| 1.8 | Uninstall per USER-GUIDE section 9 (disable, remove, delete the data directory) | `disable` reports the gateway unloaded signalbox |
| 1.9 | Snapshot again and compare with 1.1 | 0 differences |

## 2. Upgrade rehearsal 1.1.0 to the release candidate

1.2 has no core schema migration since 1.1.0 (no new file in `src/hermes_signalbox/migrations/`); new module
tables (`tally` for results, the breaker's `kv`) are created when a module first starts.

1. Restore `clean-hermes`. Install 1.1.0 by its SHA, enable it, grant and start `inbox` and `router` and
   `resources`, set one router budget, and acknowledge one notice, so that there is state to keep.
2. Note `module list`, the grants and modes (`module show <id>`), and `audit verify` (record count).
3. Install the release candidate over it (`hermes plugins install ... --ref <RC>`; restart Hermes).
4. Expected: the same data directory; the same grants, modes and router budget; the audit chain verifies and has
   grown; `breaker` appears `verified`, not granted; `module results router --period 1d` answers.
5. Models area on the upgraded state (its schema changes are additive: new columns get defaults, the router's
   `switches` table is created, nothing is rewritten): the Models tab lists no model as listed; the router
   budget from step 1 is unchanged; the Spending rule starts from what is in effect (off at $0 when paid use is
   impossible, otherwise on with an empty amount to fill in); History is empty, without an error.

## 3. Validation gate (question 13)

Each row is ticked by the observation in its last column, made in the VM.

| Function | Observe |
|---|---|
| Settings display | `config show --module router` and the router screen's Configuration section show the same values, defaults and sources; change one value in `config.toml` by hand, restart, and see the source become `config.toml` |
| Actions catalogue | On a module screen, copy one action's command, run it in a terminal, and see the result; the audit record names the surface as actor |
| Module log and audit filters | `audit tail --module router --since 1h`, `module log router`; on the screen, the newest records first |
| Results views | On three screens (router, inbox, breaker) the standard is shown with the numbers; switch 24 hours, 7 days, 30 days |
| Start and Stop confirmation | Stop and start `inbox` from the dashboard; the confirmation states the module's effect; Cancel changes nothing; the audit shows `module.deactivated` and `module.activated` with actor `api` |
| Health finding "active but cannot work" | With an empty registry, start `router` and `supervisor`: the Inbox shows the router cannot work; acknowledge it |

## 4. Presentation gate (question 12)

| Surface | Matches its row when |
|---|---|
| Module screen | Summary line first; the five sections in order; settings as value, default, source; actions with meaning and a Copy button; status as labelled fields; results with a period selector; log newest first |
| Core screen | The same five sections for Signalbox itself |
| `config show --module <id>` | A table: key, value, default, source, meaning |
| `module actions <id>` | One line per action: name, what it does, changes state or not, the exact command |
| `module log <id>`, `audit tail --module` | Local time, event label, labelled fields; `--json` gives the payload |
| `module results <id>` | A sentence against the standard first, then the numbers |
| Chat equivalents | The same content as Markdown; `json=true` gives the payload unchanged |
| Start and Stop confirmation | The module's stated effect, then Confirm and Cancel |

## 5. Live checks that tests cannot make

| Package | Check | Expected |
|---|---|---|
| WP10 | The live router fix of 2026-11-30, in the dashboard only: import a catalog into resources, apply it, switch one free model on, create a pool, bind it to the router | Done without typing a command; each step is Check then Apply; Undo works; Finish and review lists it |
| WP10 | The layout against `docs/qa/h6-config-mockup.html` | Matches, or differences recorded |
| WP9 | Grant a permission the module requests from the change form; then "Finish and review" | The recap names the widened permission; an Inbox notice says so; Undo per change and per session |
| WP8 | In a chat, ask the model to switch a model on in the resources registry | Hermes's own approval prompt shows the module, the action, its meaning, every argument and the check's findings; deny leaves it unchanged; approve once applies that call only; a second request prompts again; with `/yolo` on, the request is refused |
| WP7 | Grant and start `breaker` with `same_error_limit = 2`; ask the model to run a command that does not exist, twice | The second failure blocks further tool calls with the breaker's sentence; one Inbox notice; the next turn is blocked; `module action breaker --action acknowledge` lifts it; the model cannot |
| WP7 | `tokens_per_minute = 1000`, then a long answer | Blocked with "token rate"; acknowledge lifts it |
| WP5/5b | `module results <id> --period 1d` for every running module | A sentence against its standard; none says "does not report results" |

## 6. Operator usability gate

The operator uses every new surface above on the VM's Hermes Desktop: the module screens (all 13), the core
screen, the change form and the registry, Finish and review, a results view, the log, an approved change and a
breaker stop, and the Models area (strip and all five tabs). Each finding is fixed or recorded with a
disposition.

## 7. Models area (plan 1)

The live checks of [25-models-area-prework.md](25-models-area-prework.md) section 4 that tests cannot make. Run
them after step 0 on a fresh install of the RC (`hermes plugins install ... --ref <RC>`, then enable), with these
grants: inbox `core.read` and `ui.panel`; meter `hermes.hooks` and `ui.panel`; resources `fs.read` and `ui.panel`;
router `hermes.hooks`, `ui.panel` and `llm.free` (not `llm.paid`: the page grants it in M6); workers
`hermes.delegation`, `hermes.hooks`, `schedule` and `ui.panel`. Turn the API on (`[api] enabled = true` in the data
directory's `config.toml`) and restart the gateway. Hermes Desktop needs a provider with a main model that
answers; M6 and M7 also need one paid model of that provider, otherwise mark them "not run".

| # | Do (Hermes dashboard, Signalbox tab, Models) | Expected |
|---|---|---|
| M1 | Open the tab | Models is the first view: strip, then Models, Subagents, When to switch, History, Settings. No command, action name or permission id anywhere on the page |
| M2 | Add two free models and one paid model of the provider | Each is Check then Apply. A paid model with no known price asks for a price per million tokens (input and output) and cannot be added without one |
| M3 | Make primary on one free model; send one chat message | Strip: that model, "your primary, in use". History (24 hours) shows the change |
| M4 | Fill the list to 20, then add a 21st | Refused with exactly: `The list holds 20 models; remove one first.` |
| M5 | Remove the primary from the list | One sentence names each use and the page asks for a replacement in the same set of changes. Cancel leaves everything as it was |
| M6 | When to switch, Spending rule: $1 a day, "stay on free models" | One set with two steps, the limit first, then "Let Signalbox use paid models" with its money warning before Apply. One Apply sets both; Undo per step |
| M7 | Look at the Spending rule and today's spend | The amount, the choice and today's spend ($0.00); no error text |
| M8 | Primary's row menu: quota of 1 request; send two chat messages | The second goes out on another free model. Strip: "quota used up, on another model until ..." with Keep and Back now; History shows the switch |
| M9 | Keep; send a message | Strip says "kept by you"; the model does not move back |
| M10 | Back now; send a message | Back on the primary at the next request, or the strip says why not |
| M11 | Subagents, Add a subagent: name, one sentence, one model | It appears with its model and cost kind; Change opens a picker; Use this model and Cancel work |
| M12 | History: 24 hours, 7 days, 30 days | Newest first; M3, M6, M8, M9, M10 and M11 each have a row; Undo beside changes that can be put back; no cost column (deferred to plan 2) |
| M13 | Settings | Only: "Instances and projects arrive in the next release." |
| M14 | Whole area by keyboard only, at widths about 1280, 1366, 1920 and one very wide | Every control reachable; every light also carries its word; nothing cut off or overlapping |
| M15 | Stop the router (`module deactivate router`), reload; start it again | With the router stopped each tab says in words what is missing: no error code, no command |

Evidence for the record: `hermes --version`, `signalbox version`, `module list`, `audit verify`,
`audit tail --n 120`, `report show --kind health`, and a screenshot of the Models tab and of History.

## Findings

| # | Where | What was seen | Disposition |
|---|---|---|---|
| | | | |
