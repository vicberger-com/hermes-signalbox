# ADR-0019: One change path, checked on apply, on every surface

Status: accepted, 2026-11-30 (operator statement, with the layout of the approved mockup
`docs/qa/h6-config-mockup.html`). Phase H6 (v1.2.0). Operator decision Q-SY-H6-GUI-1 (1a 2a 3a). Changes part of
[ADR-0016](0016-trust-but-validate.md) ("What does not change") and widens the dashboard's fixed list of
operations ([ADR-0009](0009-notifications-dashboard.md), M9 review) by this record, as ADR-0016 requires.

## Context

Until now a change (granting a permission, changing a setting, the resources registry, removing a module)
could be made only by typing a command at the terminal or in a Hermes chat. The dashboard showed the command
to copy. The reasoning was that a typed command proves a person made the change.

Using it on the live install showed the cost and the gap:

- **No surface proves a person on this machine.** The model can reach the dashboard's API from the same
  machine, and with desktop control it can type into a chat. A typed command is not stronger proof than a
  button.
- **Typing is where mistakes happen.** Fixing the router's empty registry took eleven typed commands, two
  rounds and a stale import id; half of them failed without the operator seeing why. Nothing checked whether
  the result could work: a pool was bound to `main` with no model in it, and the router stayed unable to work.
- **Usability is the product.** A proficient operator should not wait on commands, approvals or step-by-step
  validation. Guided configuration is an assist for people who want it, not a gate for everyone.

The safeguard that does work is the same on every surface: check the change before and after applying it,
refuse what is dangerous, warn about what is risky, record who did it from where, and make it easy to undo.

## Decision

### One change path

Every change, from any surface, runs one core path:

1. **Validate** the arguments against the declarations (ADR-0017).
2. **Check** the state the change would produce (below) and return the findings with their severity.
3. **Apply** when the severity allows it (below).
4. **Verify** the result (read it back; a module's `readiness` where it declares one).
5. **Audit**: who asked, who approved, from which surface, the findings, and what to run to undo it.
6. **Keep the undo**: the before-state of what changed, so the dashboard can offer "Undo" and the CLI
   `change undo <id>`.

The dashboard, the CLI (`hermes signalbox`, `hermes-signalbox`), the `/signalbox` chat command and the model's
tool all call this path. A surface decides only how the person says "apply"; it never skips a step.

### Checks on apply, by severity

| Severity | Effect | Example |
|---|---|---|
| info | Applies; the answer says what was noticed | A fallback model with a smaller context than the first |
| warning | Applies; an Inbox notice says what is wrong and how to fix it | A pool bound to a consumer with no enabled model in it |
| high | Applies only with an explicit "apply anyway" from a person; the reason is audited and an Inbox notice is raised | Allowing paid models with no daily budget; stopping a module another running module depends on |
| critical | Refused on every surface, with the reason and the fix | Turning off the audit chain; a grant a module did not request |

The core owns the checks for its own state (grants, modes, settings, hosting). A module may declare a read-only
`check {change}` action that reviews a change to its own state (ADR-0017 declaration, `read_only_only`); a
module that declares none is checked only by the core. A check that raises or times out counts as **high**,
never as passed.

### Two ways to make a change

- **Direct.** The dashboard form or the typed command, checked and applied without waiting on anyone else.
- **Guided.** The same change walked through step by step, with the meaning of each value and the check
  results before apply. Optional, on the same path.

### Informed consent: Check, then Apply

The person sees the check results before anything changes. On the dashboard the button reads **Check**; it
becomes **Apply** only when the check has finished and either found nothing above a warning (warnings are
shown above the button) or a high finding has an "Apply anyway" with a reason. A critical finding leaves no
Apply. Any edit after the check turns the button back into Check.

Apply carries the id of the check it consents to. The core refuses the apply, and asks for a new check, when the
planned change or the state it was checked against has changed since (no check-then-swap).

The typed command follows the same severities: the command is the person's "apply", so it applies when nothing
above a warning is found and prints what the check found (warnings also raise an Inbox notice). A high finding
stops it with the findings and the way on: `--apply-anyway --reason "<why>"` consents to that same check. A
critical finding refuses it. `change check` shows the findings of any change without applying it, for anyone
who wants to see them first.

### Security recap after a configuration session

A run of changes is one configuration session: it starts with the first change and ends when the person
chooses **Finish and review**, or after 30 minutes without a change. Its recap is written then and kept in
Reports; it can also be opened at any time for any period ("changes since ...").

The recap is written for someone who does not remember each step:

- every change in plain words, with when, from where and by whom;
- what it does to security: what each module can now do that it could not before, or no longer can (grants,
  paid models, network, files, hooks), and what routing or counting now does differently;
- every finding the checks raised and every "apply anyway", with its reason;
- the before and after of the security-relevant state (grants, paid allowed and budget, models in use,
  modules running);
- an Undo for each change and one for the whole session.

When the session widened what a module may do, or included an "apply anyway", the recap also raises an Inbox
notice that links to it.

### Who may start a change

| Surface | Starts a change | "Apply" means | Recorded as |
|---|---|---|---|
| Dashboard | yes | Check, then the Apply it becomes; a high finding needs "Apply anyway" with a reason | `dashboard` |
| Terminal and chat | yes | the typed command; a high finding needs `--apply-anyway --reason` | `cli` / `hermes-user` |
| The model's tool | yes, since WP8 (`signalbox_request_change`, module change actions only) | Hermes's own approval prompt for that one call; refused when Hermes approvals are bypassed, when smart approval answered, and on a high or critical finding | `hermes-approved`: requested by `hermes`, approved by the user |

The model's own tool otherwise stays limited to reads (`MODEL_OPS`), enforced in the core as today.

### What the dashboard can now do

The dashboard's list of operations widens, by this record, to the change operations above: module settings,
grants and revokes of requested capabilities, start mode, start and stop, module change actions (for example
the resources registry), and removal. Install and update stay at the terminal in this phase (they fetch and run
new code).

## Consequences

- **The risk accepted:** a process that can reach the dashboard's API can change configuration, as it already
  could through a chat. Signalbox cannot tell such a change from the operator's own; nothing on this machine
  proves who clicked. What limits the damage: critical changes are refused everywhere; high ones need an
  explicit override with a reason; every change is audited with its surface, appears in the session recap and
  can be undone. Containing the model itself is Hermes's job (command approval, sandbox), as DESIGN section 4
  states for the same-user boundary.
- ADR-0016's rule "a change is made on a surface trusted to make it" is replaced by "a change is made through
  the one change path"; its other parts stand (complete visibility, module text as text, every change audited).
- The CLI keeps every operation; some (install, update, rollback, host commands) remain CLI-only.
- Work packages: the change path and checks first, then the dashboard configuration screens (after an approved
  mockup), then WP8, WP5b, WP7 and WP6 (see `docs/qa/21-h6-prework.md`).
