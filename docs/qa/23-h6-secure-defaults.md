# H6 WP9: secure defaults review

DESIGN section 4, principle 1: start secure and turn down. This lists every setting and capability default of
the core and the bundled modules (12, and since H6 WP7 also `breaker`), and says whether each is the safe choice. A default that is not is either
changed or kept by a recorded operator decision with the reason (acceptance item "Secure defaults",
`21-h6-prework.md`).

Reviewed on branch `feat/h6-wp9-change-path`, 2026-11-30. Each "Checked in" entry names the code the claim was
read from.

## Core

| Default | Value | Safe? | Checked in |
|---|---|---|---|
| Control API (`[api] enabled`) | off | yes | `config.py` `ApiConfig.enabled = False` |
| Capabilities at install | none granted; only `module grant` grants | yes | `ops.py` (the only `policy.grant` call) |
| Grant of a capability the manifest does not request | refused on every surface (critical) | yes | `changes.py` `not_requested` |
| A module without its required grants | cannot start | yes | `lifecycle.py` activate (`missing`) |
| The model (`hermes` actor) | read-only operations only (`MODEL_OPS`); cannot give consent to a change | yes | `core.py` `run`, `changes.py` `split_consent` |
| A change on any surface | checked first; high needs "apply anyway" with a reason; critical refused | yes | `changes.py` |
| A tool gate that raises or answers in another form (WP7) | does not block the tool call; audited (`module.gate_rejected` or a bridge error). A gate that hangs blocks it: Hermes fails `pre_tool_call` closed on its timeout | decision (item 5): kept | `bridge.py` `dispatch_tool_gate`; `hermes/__init__.py` `_approval_pre_tool_call` |
| A check that cannot run | counts as high, never as passed | yes | `changes.py` `check_failed` |
| A held check (dashboard Check, then Apply) | used once, for 15 minutes, refused if the change or the state moved | yes | `changes.py` `_take`, `_apply_checked` |
| A warning on a typed command | applies at once and is printed (ADR-0019, informed consent) | decision | ADR-0019 |

## Modules

| Module | Start mode | Capability defaults | Settings defaults | Safe? |
|---|---|---|---|---|
| activation | auto | requests `hermes.config.write`, `hermes.hooks`, `ui.panel`; none granted | none | yes |
| inbox | auto | `core.read`, `ui.panel` | `min_severity = "low"` (keeps all but info) | yes |
| meter | auto | `hermes.hooks`, `ui.panel`; `fs.read` optional | `retention_days = 90`, no price file set | decision (retention) |
| offload | manual | `net.outbound` (loopback hosts only), `process.spawn` optional (`claude`, `codex` only), `ui.panel` | `allow = []` (connectors that are not open source are off), `jevk5_url` loopback, `n8n_webhook` empty | yes |
| resources | auto | `fs.read`, `ui.panel` | `max_catalog_mb = 16`; imported models arrive switched off; a model whose cost class changes is set from auto to manual | yes |
| router | auto | `hermes.hooks`, `ui.panel`; `llm.free`, `llm.paid` optional | paid budget 0 requests a day and no paid rule, so it never picks a paid model until both are set; `hard_stop = false` | decision (`hard_stop`) |
| scanner | manual | `process.spawn` (six named scanners), `schedule`, `ui.panel`; `notify` optional | `targets = []` (scans nothing until set); `semgrep_config = "p/security-audit"` | decision (semgrep rules source) |
| secrets | auto | `secrets.read`, `process.spawn` (`bw`, `secret-tool`, `security`), `ui.panel` | `allow_env_backend = false` | yes |
| supervisor | auto | `schedule`, `core.read`, `ui.panel` | checks every 300 s; audit chain every 24 h | yes |
| trimmer | manual | `hermes.output`, `ui.panel` | `tools = []` (terminal output only) | yes |
| updates | manual | `schedule`, `core.read`, `ui.panel`; `notify` optional | checks only; nothing is applied | yes |
| workers | auto | `hermes.hooks`, `hermes.delegation`, `schedule`, `ui.panel`; `llm.paid` optional | `default_role = ""` | yes |
| breaker (WP7) | manual | `hermes.hooks`, `hermes.tool_gate`, `notify`, `ui.panel`; none granted | `same_error_limit = 5`; `tokens_per_minute = 0` (off: no rate suits every install); a stop lasts until the operator acknowledges it, and the model cannot | yes: it only ever stops work, and it is off until granted and started |

"auto" starts a module at load only once its required capabilities are granted; nothing is granted at
install, so every module starts after the operator's own grant.

## Defaults that need a recorded operator decision

1. **Router `hard_stop = false`.** When the router cannot pick a model, the request goes out with the model
   Hermes chose, which may be a paid one. Signalbox itself spends nothing by default (budget 0, `llm.paid` not
   granted). `hard_stop = true` blocks the turn instead.
2. **Meter `retention_days = 90`.** Daily usage rows (model, tokens, cost) are kept 90 days on this machine.
3. **Scanner `semgrep_config = "p/security-audit"`.** A registry rule set, which semgrep downloads when it
   runs; the scanner is manual and scans nothing until targets are set.
4. **A warning on a typed command applies at once.** ADR-0019 shows it and raises an Inbox notice; the
   dashboard shows it before Apply.
5. **A tool gate that fails does not block (WP7, added 2026-12-06).** When a module's tool gate raises an
   error, the tool call runs, and the error is audited. Blocking instead would let one module with a bug stop
   every tool call of every session. A gate that hangs still blocks, because Hermes fails `pre_tool_call`
   closed on its timeout. The turn gate (ADR-0006) has worked the same way since 1.0.

Decision (operator, 2026-12-06, Q-SY-H6-SD-2): item 5 kept as it is. A tool gate that fails does not block the
call, and the failure is audited; a gate that hangs blocks it (Hermes's timeout).

Decisions (operator, 2026-12-06, Q-SY-H6-SD-1): all four kept as they are.

1. Router `hard_stop = false`: kept and documented in the router README. A request the router cannot place goes
   out unrouted. Signalbox spends nothing until `llm.paid`, a rule and a budget are all set, and the router's
   check warns when they are.
2. Meter `retention_days = 90`: kept. It matches the longest results period.
3. Scanner `semgrep_config = "p/security-audit"`: kept, and the download is documented in the scanner README.
4. A warning on a typed command applies at once and raises an Inbox notice: kept (ADR-0019, informed consent).
