# ADR-0017: Modules declare their settings and operations

Status: accepted, 2026-11-30. Phase H6 (v1.2.0), work package 1. Follows from
[ADR-0016](0016-trust-but-validate.md) ("Module contract: a module declares its settings (with defaults and
meanings)") and the pre-work in [21-h6-prework.md](../qa/21-h6-prework.md).

## Context

ADR-0016 requires that, for every module, the operator can see every setting in effect, its value, its default
and where the value came from, and every operation the module offers and what it does. Until now that
knowledge lived only in code: each module's `activate()` reads `[modules.<id>]` from `config.toml` with its own
defaults and range checks, and registers its actions with argument types and a read-only flag. The core could
not show any of it, and a third-party module could not offer it.

## Decision

The manifest, `module.toml`, declares both. The core reads the declarations; it does not guess from code.

### Settings (this ADR, first change)

One `[settings.<key>]` table per key the module accepts in `[modules.<id>]`:

| Field | Required | Meaning |
|---|---|---|
| `type` | yes | `integer`, `boolean`, `string` or `list` (of strings) |
| `meaning` | yes | One plain sentence, at most 300 characters |
| `default` | one of the two | The value used when `config.toml` does not set the key; must fit type, range and choices |
| `default_text` | one of the two | For a default computed at run time (a path under the Hermes home, a per-platform list): how it is chosen |
| `minimum`, `maximum` | no | Integers only |
| `choices` | no | Strings and lists only: the allowed values |
| `sensitive` | no | `true`: the value is shown only as `set` or `not set`, never itself, on every surface |

`hermes_signalbox.manifest.check_settings` validates the declarations when a manifest is loaded; a bad
declaration refuses the module, like any other manifest error. A manifest without `[settings]` stays valid, so
third-party modules written for 1.1 keep loading; they show "declares no settings".

`config show --module <id>` returns each declared setting with the value in effect, its default, its source
(`config.toml` or `default`) and its meaning, plus any key in `[modules.<id>]` the module does not declare
(the module refuses to start with it). The text output starts with a one-line summary and names the file to
edit. Changing a setting stays at the terminal, as ADR-0016 requires. (Amended by ADR-0019, 1.2: `config set`
changes one declared setting on the change path, and a sensitive setting stays a hand edit.)

The module's own checks in `activate()` stay the authority on what it accepts. The declaration describes them,
and a guard test keeps the two equal for every bundled module: the set of declared keys equals the keys the
code accepts, and each declared default and range equals the one in code.

### Operations (second change, same work package)

One `[actions.<name>]` table per name in `contributes.commands`:

| Field | Required | Meaning |
|---|---|---|
| `meaning` | yes | One plain sentence: what the action does |
| `changes_state` | yes | `true` when running it changes anything: stored data, Hermes's configuration, a file, or a message sent out |
| `model` | no, default `false` | The Hermes model, and other modules through `ctx.call`, may run it. Never `true` together with `changes_state`. This is the `read_only` flag the action is registered with; some actions that change nothing stay operator-only on purpose (the Inbox list, whose text is for the operator; scanner findings; the trimmer preview) |
| `args.<name>` | per argument | `{ type = "integer" \| "boolean" \| "string", meaning = "...", required = true \| false }` |

`hermes_signalbox.manifest.check_actions` validates the declarations when a manifest is loaded. When a manifest
declares `[actions]`, `ModuleContext.register_action` refuses a registration that differs from its declaration:
an undeclared action, an argument missing or extra, a different argument type, a different `model` flag, or a
`required` flag that does not match the handler's signature (an argument the handler has no default for). The
refusal names the action and the difference, and the module does not start. A manifest without `[actions]`
registers as before, so third-party modules written for 1.1 keep working.

All twelve bundled modules declare all 70 of their actions. Showing them to the operator (`module actions`, the
dashboard's Controls part) is H6 WP2 and WP3; both read these declarations.

### Start and stop effects (H6 WP3)

Two optional `[lifecycle]` keys say what starting and stopping the module changes, in one plain sentence each:
`start_effect` and `stop_effect` (1 to 300 characters, no line breaks or other control characters; the schema
refuses anything else). The dashboard shows the sentence, prefixed "Starting router:" or "Stopping router:", before
the operator confirms Start or Stop, and `module show` returns both as `effects`. A module that declares none gets
a general sentence ("its hooks, schedules and actions end until it starts again").

The sentence is a product claim. Each bundled module's sentences were written from its code, not from the
README alone: for example that inbox notices raised while it is stopped are lost (the event bus keeps no
backlog), that with `secrets` stopped every lookup fails (the core starts with no secret backend of its own),
and that with `workers` stopped Hermes refuses `delegate_task` when `delegation.backend` is `signalbox` (the
delegation provider reports itself unavailable).

### Arguments named in the audit record (H6 WP4, #242 A-4)

A declared argument may carry `audit = true`. Its value (redacted, cut to 200 characters) is then named in the
audit record of every run of the action, so "Dashboard ran ack on inbox (id: 3f2a...)" says which notice was
acknowledged. It is meant for identifiers. Free text and anything that could hold a secret stay unmarked; the
default is `false`, and an argument named `action` is never recorded under that key. The Inbox's `ack` marks
its `id`.

In the same change, a read-only action the dashboard runs to fill a page (the Inbox list on every load) is no
longer recorded: it is a read, not a change. Everything else is recorded as before: every command an operator
types in a terminal or chat, every call by the model, a call refused at argument binding (1.1 S3-5), and
cross-module reads once per window (1.1 #124). The dashboard's requests are recorded under their own actor,
`dashboard`; `api` now names only the control API that the command line uses while Hermes hosts the modules.
Records written before 1.2 under `api` can be either, and the label says so.

## Consequences

- All twelve bundled modules declare their settings (activation declares none: it accepts no settings) and
  all their actions.
- The dashboard's per-module Configuration part (ADR-0016, H6 WP3) reads the same data; no screen needs to
  know a module's code.
- `sensitive` is a display rule, not storage protection. Secret values still never belong in `config.toml`;
  they go to the secrets broker (ADR-0002). It exists for values such as a webhook address whose path works
  like a password.
- A module author must update the declaration when adding a setting. For bundled modules the guard test
  fails until they do; for third-party modules an undeclared key shows as "not declared" in
  `config show --module`.
