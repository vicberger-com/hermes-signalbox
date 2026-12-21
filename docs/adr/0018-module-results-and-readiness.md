# ADR-0018: Module results against a stated standard, and readiness

Status: accepted, 2026-11-30. Phase H6 (v1.2.0), work package 5 (V-9, V-11; #223 idea 1a). Follows from
[ADR-0016](0016-trust-but-validate.md) ("results: what the function achieved over a period, measured against a
stated standard") and builds on the declarations of [ADR-0017](0017-modules-declare-settings-and-operations.md).
Pre-work: [21-h6-prework.md](../qa/21-h6-prework.md), questions 7 and 8.

## Context

ADR-0016 asks, for every function, "was it done, and was it done right?" Signalbox could not answer that per
module. Reports were organised by kind (health, usage, security, changes), not by module, and nothing measured
a period against what the module is for (V-9). On the 1.1 install the router ran for four days and made 650
decisions without routing a single request, because the resource registry was empty; every request went out
with the model Hermes chose, and no surface said so (V-11).

## Decision

### The standard

A module states what it is for, as one plain line in its manifest:

```toml
[results]
standard = "Every request Hermes sends is routed to a model from the registry; each one that is not says why."
```

The core shows the standard with the results, and while the module is stopped. The module README repeats it.

### The results

A module reports what it did over a period through a declared, read-only action named `results`, with the
integer arguments `since` and `until` (seconds since 1970, UTC). It returns:

| Key | Meaning |
|---|---|
| `summary` | One sentence measuring the period against the standard (required) |
| `met` | `true`, `false`, or `null` when the period gives nothing to judge |
| `measures` | Labelled numbers: `{label, value, unit?}` |
| `tables` | Optional: `{title, columns, rows}` |
| `note` | Optional: what the numbers do not cover (data kept, how days are counted) |

The core's `module results <id> --period 7d` (1h to 90d) adds the standard and the period, caps lengths and
counts (module text is third-party text), and says plainly when the module does not report results yet, is not
running, or answered in another form. The dashboard's module screen shows it under **Results** with a choice
of 24 hours, 7 days or 30 days; choosing reloads only that section.

No new module API is needed: `results` is an action like any other (ADR-0017 declarations, read-only check,
cross-isolation transport). A module that declares none shows "does not report results yet". The dashboard
profile may run `module results` because it calls only that one declared action and only as a read
(`read_only_only`), so it widens no module's rights; the dashboard's reads are not audited (#242 A-4), a typed
command and the model's calls are.

### Readiness: running is not working

A module that can run without being able to do its work declares a read-only action `readiness` returning
`{ok, reason}`. The supervisor asks every running module that declares it on each pass; an answer of
`ok: false` becomes the finding `module:<id>:cannot_work`, severity high, which reaches the Inbox as a
supervisor alert. The finding resolves at the first pass after the module answers `ok: true` again. Asking
changes nothing.

Health stays what it was: whether the module itself is alive. The module contract requires `health()` to
report ok when the module runs alone (`run_contract`), which a module that needs another one to work cannot
do; the contract's check is pinned by `test_unhealthy_module_fails_and_later_checks_are_skipped`. Readiness
is therefore a separate, declared question rather than a change to health. A side effect of keeping them apart:
modules whose health is already false for their own reasons (scanner with failing scanners, secrets with no
backend) do not start raising high findings in the Inbox.

### First users (this ADR's work package)

- Router: `results` counts requests routed and not routed, with each reason, and says when the period
  reaches past the 1000 decisions it keeps. `readiness` is not ok when no model can be chosen (the registry
  offers none for its providers, or none the router is granted) or the resources module is not running.
- Meter: `results` counts responses, tokens and estimated cost, and shows cache use per model and day: the
  share of prompt tokens read from the cache, and the cache-write cost (#223 idea 1a). Hermes reports input
  tokens without the cached ones (Hermes 2026.7946.591.0, `agent/usage_pricing.py`, `normalize_usage`), so
  the share is cache read / (input + cache read + cache write). Cache writes are priced at the listed write
  rate; a one-hour write that costs more is not separated.

The other ten bundled modules follow in WP5b.

## Consequences

- The operator can ask any module "what did you do this week, and was it what you are for?" in one command,
  in chat, or on its screen.
- A module that runs but cannot work is no longer silent: it says why, in the Inbox.
- `met` is the module's own judgement against its own standard. It is shown, not enforced.
- Third-party modules can adopt both actions without a core change; an undeclared `results` or `readiness`
  is never called.
