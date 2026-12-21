# Router (bundled module, M3)

Picks the model for each Hermes LLM request from the resource registry (M2), then fails over to the next
candidate when a request fails. Q&A: [docs/qa/04-m3-prework.md](../../../../docs/qa/04-m3-prework.md).
Bridge: [ADR-0004](../../../../docs/adr/0004-hermes-bridge.md).

## How a request is routed

1. Hermes calls the `llm_request` middleware. If the active provider is not in `providers`, or this turn
   already failed `max_attempts` times, the request passes through unchanged.
2. The request is sized (estimated tokens = characters / 4, tools present, image input) and given a tier:
   T1 up to 2 000 tokens, T2 8 000, T3 32 000, T4 128 000, T5 above. Text is counted in every shape Hermes
   sends (`messages`, `input`, `system`, `instructions`, `prompt`, `contents`); a request with none of these is
   an unknown shape and is tier T5.
3. Candidates are `resources.resolve {consumer}` rows of the active provider (`<provider>/<model>` ids), in
   pool order. One resolve answer is reused for up to 5 seconds (1.1, H1 C-14), so a resource change reaches
   routing within that time; grants are applied on every request. The turn gate (`hard_stop`) always asks
   the registry fresh, so a stopped registry never blocks a turn. Only `auto` resources are chosen automatically; a `manual` resource is used only when pinned.
4. A candidate is skipped if it is cooling down, lacks the `tools` or `vision` tag the request needs, or its
   context window is smaller than the estimate plus 1 024 tokens.
5. **Paid gating.** A `paid` resource (pinned or not) is used only if all three hold: the module has the
   `llm.paid` grant, a rule for the consumer allows the request's tier (`rule_add {consumer, min_tier}`), and
   fewer paid requests than the daily budget (`budget {paid_requests_per_day}`, default 0) were made today.
   Every paid choice is audited as `module.router.paid_decision`.
6. Free and self-hosted first, then paid; pool order within each class. A pin wins if it is usable.
7. Only the request's `model` changes (the bridge drops any other change). The decision is stored (time,
   consumer, tier, token estimate, chosen id, cost class, reason; never prompt text; last 1 000 kept, pruned
   in one statement once 100 over).

## When nothing fits

If no candidate fits (or the turn's attempts are used up), passing the request through would send Hermes's
configured model. If that model is a **paid** registry resource and paid is not allowed right now, the router
sends it to any free or self-hosted `auto` resource that is not cooling down instead (size and tag checks
ignored). Only if none exists does the paid model go out, and that is audited as
`module.router.paid_passthrough` (once per resource per day) and counted against the day's paid requests,
so `status` can show more than the budget. The budget is therefore a routing limit, not a hard cap: to stop
turns that would go out paid, set `hard_stop = true`. After the turn's attempts are used up the router stays
free-first even when paid is allowed. A configured model the registry does not know is outside the router's
control: register it, or set Hermes's default to a free model. The exception is a delegated subagent (a worker
role, ADR-0007): a model the registry does not know is treated as **paid** there (H1 C-7), so a persona whose
profile model is unregistered is steered to a free resource, or passes through counted as paid. Register a
persona's model (with its real cost class) to route it as what it is.

## When routing is slow (ADR-0013)

The router routes within a 1 s state-store budget; the bridge allows 2 s. If no answer is ready in time, the
router's fallback answers from memory, using the candidates remembered from the last registry answer for the
consumer (up to 10 minutes old, cool-downs applied):

- configured model is paid and a free or self-hosted `auto` candidate is known: that candidate is sent
  (`module.router.timeout_fallback`);
- otherwise the configured model goes out; if it is paid it is charged as a paid pass-through at once
  (`module.router.timeout_passthrough`), and with `hard_stop = true` the next turn is blocked (`route timeout`);
- if nothing was known yet, the next route settles it: charged then if the registry says paid
  (`module.router.timeout_charged`).

A route result that arrives after the deadline never charges and never changes the failover map.

One exception: a route that had already claimed its result before the deadline (it was committing) but finished
only after the bridge's second wait. Then the fallback sends what that route chose and charges nothing itself,
because the route charges the request (`module.router.timeout_committed`). Each request is counted once (H6-D1).

## Failover

The router remembers which resource it sent for each Hermes request id. `api_request_error` counts the failure
against the turn and, for HTTP 429, 5xx and connection errors, puts that resource on cool-down for
`cooldown_seconds` (ten times longer for 401, 402, 403 and 404). Other 4xx (400, 413, 422) are caused by the
request, so they count as an attempt but cool nothing down. Hermes's retry then gets the next candidate.
The choice and the paid-budget charge happen under one lock, so concurrent requests cannot overspend.
The router cannot change provider, base URL or credentials: cross-provider routing needs a gateway resource.

## Quotas (M4)

When the `meter` module reports `meter.exhausted` for a quota, the router cools the quota's scope down until
the end of the quota period: one resource (`<provider>/<model>`), a whole provider (`provider:<id>`), or
everything (`all`). `cooldown_clear {id}` lifts it early (use the scope as the id). A later request error on
the same resource never shortens a quota cool-down or replaces its reason.

This is **steering, not a hard stop**: Hermes middleware can change a request's model but cannot refuse the
request. If the configured model is inside an exhausted scope (or paid while paid is not allowed), the router
sends the request to any free or self-hosted resource outside the scope; if there is none, the request goes
out unchanged and `module.router.quota_passthrough` (or `paid_passthrough`) is audited once per resource and
day.

**Hard stop (M6, opt-in).** With `[modules.router] hard_stop = true` the router also registers a turn gate
(ADR-0006): before each Hermes turn, if the registry knows the configured model, no routed choice exists, and
that model is over an exhausted quota or is paid while paid is not allowed, the turn is blocked with a short
core-written message (`quota exhausted` or `paid model not allowed`; `module.router.hard_stop` audited). A
model the registry does not know, or a registry that is not running, never leads to a block. The gate also
blocks the one turn after a slow route let a paid model through with no free fallback (`route timeout`,
ADR-0013).

## Log (`module log router`)

Stream `router`. No prompt or message text is logged.

| Event | When | Fields |
|---|---|---|
| `route` | A request was sent to a different model than Hermes chose | `tier`, `chosen` (resource id), `reason` |
| `cooldown` | A resource was set aside after an error | `resource`, `reason`, `seconds` |
| `quota_cooldown` | A quota scope was set aside because its quota ran out | `scope`, `until` |

## Results (`module results router`)

Standard: Every request Hermes sends is routed to a model from the registry; each one that is not says why.

`results` counts, over the period, the requests the router saw, how many it routed (by model) and how many
went out with the model Hermes chose (by reason). The standard is met when it routed at least one; the shares
say how much. The router keeps its newest 1000 decisions; when the period reaches further back, the answer says
from when it is counted.

`readiness` answers whether the router can do its work now. It is not ok when no model can be chosen: the
registry offers none for its providers (or none it is granted: free and self-hosted models need `llm.free`),
or the resources module is not running. The supervisor turns a "not ok" into the finding
`module:router:cannot_work` in the Inbox, and resolves it once a model can be chosen again (ADR-0018).

## Control surface

| Kind | Name | Model may run |
|---|---|---|
| Action | `status`, `explain {tokens, tools, vision}`, `results {since, until}`, `readiness`, `check {action, args}` | yes |
| Action | `pin {consumer, id}`, `auto {consumer}`, `rule_add {consumer, min_tier}`, `rule_remove {consumer}`, `budget {paid_requests_per_day}`, `cooldown_clear {id}` | no |
| Panel | `router.status` | |
| Config | `[modules.router]` `consumer` (`main`), `providers` (`["openrouter"]`), `max_attempts` (3, 1-10), `cooldown_seconds` (60, 5-86400), `hard_stop` (false) | |

Changes are checked before they apply (ADR-0019). `check` is what Signalbox runs for each of the six change
actions. A paid rule or a higher budget is a warning when paid models can then actually be used (the
`llm.paid` grant, a rule and a budget above 0 all present). Otherwise the check notes what is still missing.
Pins, rules and the budget can be undone with `change undo <id>`. A cleared cool-down cannot be put back.

`hard_stop` stays off by default (operator decision Q-SY-H6-SD-1, 2026-12-06,
`docs/qa/23-h6-secure-defaults.md`). With it off, a request the router cannot place goes out with the model Hermes
chose, and that model may be a paid one. Signalbox itself sends nothing paid until you grant `llm.paid` and set a
rule and a budget.

Capabilities: `hermes.hooks` and `ui.panel` (required to start); `llm.free`, `llm.paid` (optional in the
manifest, so auto-start does not wait for them, and checked on every request: without `llm.free` no free or
self-hosted resource is chosen, without `llm.paid` no paid one). The router needs the `resources` module running; without it every request passes through.

## State and removal

Tables `rules`, `pins`, `cooldowns`, `spend` (paid requests per day), `kv`, `decisions`. Removed with the module
unless `keep_data`.

## Security review (M3 gate)

Reviewed 2026-11-20 by a fresh subagent with the M3 diff and the threat table; findings checked against the
code and the Hermes v0.23.2 sources.

| Finding | Disposition |
|---|---|
| (high) Failover cooled the wrong resource: Hermes's `api_request_error` carries the sent kwargs under `request.body` and the configured model at the top level | **Fixed.** The router maps request id to the resource it sent; `request.body.model` is the fallback. Tests use the real event shape |
| (high) A paid configured model bypassed the paid gate when the router passed a request through | **Fixed.** Falls back to any free or self-hosted resource; a remaining paid pass-through is audited. Unknown models documented as outside the gate |
| (medium) In-place mutation of shared nested objects passed the model-only check | **Fixed.** Modules get deep copies; only `model` is adopted; type-strict comparison (no custom `__eq__`) |
| (medium) No time bound on module callbacks | **Fixed.** Worker threads, 2 s timeout, `module.hook_timeout` audit |
| (medium) Paid budget check and charge were not atomic | **Fixed.** One lock around choice and charge |
| (low) 400/413/422 cooled resources down | **Fixed.** Attempt only |
| (low) `ctx.call` needs no capability | **Accepted, documented** (ADR-0004): read-only actions must return no secret or sensitive data; the existing ones return metadata only |

**Delegated children (M7).** Requests from a subagent started by a worker role (ADR-0007) are routed within
that role's consumer `subagent:<role>`, with paid rules, budget, quotas and failover; `free_only` children never
get a paid model. `explain {consumer}` answers for any consumer, such as `subagent:<role>`.
