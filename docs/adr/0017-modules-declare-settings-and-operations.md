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
edit. Changing a setting stays at the terminal, as ADR-0016 requires.

The module's own checks in `activate()` stay the authority on what it accepts. The declaration describes them,
and a guard test keeps the two equal for every bundled module: the set of declared keys equals the keys the
code accepts, and each declared default and range equals the one in code.

### Operations (second change, same work package)

Each action a module registers is declared too: its meaning, its arguments, and whether it changes state. A
registration that does not match its declaration is refused, so the declaration cannot drift from the code.
This lands in a separate pull request under this ADR; until then the action list comes from
`contributes.commands` and the registry as before.

## Consequences

- All twelve bundled modules declare their settings (activation declares none: it accepts no settings).
- The dashboard's per-module Configuration part (ADR-0016, H6 WP3) reads the same data; no screen needs to
  know a module's code.
- `sensitive` is a display rule, not storage protection. Secret values still never belong in `config.toml`;
  they go to the secrets broker (ADR-0002). It exists for values such as a webhook address whose path works
  like a password.
- A module author must update the declaration when adding a setting. For bundled modules the guard test
  fails until they do; for third-party modules an undeclared key shows as "not declared" in
  `config show --module`.
