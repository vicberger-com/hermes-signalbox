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
   Every paid choice is audited as `module.router.paid_decision`. What a budget of 0 means depends on the
   daily dollar limit: without a limit, `paid_requests_per_day = 0` means **no paid requests at all**; with a
   limit set (above 0), it means **no request ceiling**, and only the dollar limit bounds paid use.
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
  (`module.router.timeout_passthrough`), and with `hard_stop = true` the next turn is blocked (`route timeout`).
  Under a dollar limit (above 0) the next main turn is blocked too, whatever `after` is, when today's total
  (from the cache, memory only) is reached or unknown, and for an `ask` limit always; a subagent turn
  leaves the block in place for the next main turn;
- if nothing was known yet, the next route settles it: charged then if the registry says paid
  (`module.router.timeout_charged`). Under a dollar limit whose total is reached or unknown the next main turn is
  blocked as well, since that model may be paid.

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

**Hard stop (M6, opt-in).** With `[modules.router] hard_stop = true` the router's turn gate (always registered, see the dollar limit) also acts on that setting
(ADR-0006): before each Hermes turn, if the registry knows the configured model, no routed choice exists, and
that model is over an exhausted quota or is paid while paid is not allowed, the turn is blocked with a short
core-written message (`quota exhausted` or `paid model not allowed`; `module.router.hard_stop` audited). A
model the registry does not know, or a registry that is not running, never leads to a block. The gate also
blocks the one turn after a slow route let a paid model through with no free fallback (`route timeout`,
ADR-0013).

**Daily dollar limit.** `spend_limit {cents_per_day, after}` (0 to 10000000; 0 removes it). While it is above 0,
a paid model may be used when `llm.paid` is granted and today's paid spend is below the limit; no paid rule is
needed, and the request budget counts only when it is above 0. Today's spend (`spend`) is the meter's cost for
today's responses on resources the registry does not call free, self-hosted or subscribed (a model the registry
does not know counts as paid), in cents, subagents included. Responses models.dev has no price for are priced
from the model's listing price: input, cache-read and cache-write tokens at the input price, output tokens at
the output price (reasoning tokens are not priced, as in the meter). A paid response with no price anywhere adds
nothing and is shown as `unpriced`. While a limit is set, a paid model with no known price (no operator price and
no non-zero catalogue price; a delegated child's unregistered model is one) is never chosen or let through by the
guard, because its cost could not be counted. Requests only read the cached total (valid 30 seconds); a missing,
old or failed total counts as unknown, so no paid model is used, and a refresh runs off the request path (also
after each paid request, when the limit changes, and when Hermes reports a response from a paid model
(`post_api_request`: the read waits half a second, because the meter records the same response in parallel, and
a read already running is repeated once after it). One refresh runs at a time. The refresh also reads the
operator price list (never on the request path): until it has been read, or when its read fails, no paid model
counts as priced. The stored limit is read when the module starts. A failed read, or one that raises, is
written to the router log once, when reading goes from working to failing (and once when it recovers); it is not tried again for 5 seconds. The turn gate reads inline only when there is no usable
total and no recent failure, and only for an `ask` limit; otherwise it starts a read off the turn path. `spend` reads
fresh and fails when the meter or the registry cannot answer. After more than 30 seconds without a fresh total,
today's spend counts as unknown, so a request that times out then can block the next main turn.
`after = "free"` goes on with free and subscribed models once the limit is reached; `after = "ask"` also blocks
new main turns (not subagent turns, which carry `parent_session_id`) through the turn gate (code `paid_limit_reached`; the gate is always registered, and the bridge writes
the sentence). The limit's own wording, "Today's paid limit is reached. Raise it in Signalbox to continue on
paid models.", is in the `module.router.hard_stop` audit record. Whatever `after` is (security review H-1), a
main turn is also blocked while the total is reached (`paid_limit_reached`) or unknown (`paid_spend_unknown`) and routing could not
keep that turn off paid models: no free, self-hosted or subscribed `auto` model of the main consumer is free of a
cool-down, and the configured model is paid or not in the registry. A configured model that is not paid is never
blocked. An unregistered configured model, or a paid one with no known price (no operator price and no non-zero
catalogue price), is blocked on those terms whenever a limit is set, even below it (security re-check N-1), with
`model_price_unknown` (`paid_limit_reached` once the limit is reached): its spend is never counted, so nothing
else would bound it. A priced paid model the turn might move to does not count as somewhere to go: routing's
fallback for a configured model that may not go out considers non-paid models only, so when the priced model is
not chosen (it failed, the request does not fit it, the turn ran out of attempts) the configured model would go
out uncounted. A priced paid main model below the limit is allowed. The gate's docstring holds the whole decision table.
Each stop is audited (`module.router.hard_stop`) with its reason and its own wording. `spend` also answers
`model_unpriced`: under a limit, whether the main session's configured model (as its last turn or request named
it) has no known price. Middleware cannot refuse a request, so this is the only place such a turn can be stopped. Under a dollar
limit the main session's unregistered model counts as paid and unpriced, like a delegated child's, so routing
sends a free model in its place whenever one is usable. The gate judges availability from memory only (the
remembered candidates, else the resolve cache, and the cool-downs); with neither (after a start, before the
warm-up that activation starts under a limit) it counts the configured model as paid (fail closed) and reads the
candidates off the turn path; setting a limit also starts that read. When the gate needs the total and it is
missing or stale, it reads it once (not inside the 5 s failure back-off, and with no background refresh beside
it), waiting at most 1 s under a store deadline of the same length (N-2), well inside the bridge's 2 s gate
timeout; a failed or late read is unknown. That read is single-flight (N-3): while one runs, a later turn starts
none and counts the total as unknown, so a read that hangs cannot pile up threads.
Otherwise, a limit whose total cannot be read does not block turns. A request whose route timed out and that no free model could replace goes out
as configured (middleware cannot refuse); the next main turn is then blocked (`route timeout`) when the total is
reached or unknown, and always under `after = "ask"`.
Without a dollar limit that block applies to the next turn of any kind, as before; under a limit it waits for a main turn (a subagent turn leaves it set).

**Subscribed models** rank with free and self-hosted ones, need `llm.free`, are never charged and never count
toward the limit. A subscribed model that answers 429 is set aside for `subscription_wait_seconds` (reason
`limit reached`) instead of `cooldown_seconds`; that wait belongs to the quota rule below.

**Rule switches.** `rules_set {quota, failure}` (both on by default). `quota` off: a quota cool-down or a subscription's
`limit reached` wait does not apply to the pinned primary, so it stays chosen. `failure` off: failed requests
count as attempts but nothing is cooled down (a subscribed model's 429 wait is not a failure and still applies).

## Primary, keep and back

The **primary** is the model the main session is pinned to. The main session is the routed consumer (the
`consumer` setting, `main` by default); every pin, strip and switch code below is about that consumer.
`primary_set {id}` stores the primary, pins the consumer to it and
ends any Keep; an empty id removes it). When the pinned primary cannot be used (a used-up quota, a subscription's
`limit reached` wait, a failure cool-down, or paid use that is not allowed), the router chooses another model as
usual. `keep {id}` pins the consumer to a model and remembers it as kept (an empty id ends the Keep and leaves the pin);
`back` pins the primary again, ends the primary's own cool-down (not a quota on its provider) and ends the Keep.

`strip` answers `{consumer, primary, current, code, since, until}` for the status strip. `current` is the model
of the consumer's newest decision. `since` is when `current` was switched to (empty when no switch is on record) and
`until` is when the cause ends (a cool-down's end; empty otherwise). `code`, first match wins:

| Code | When |
|---|---|
| `no_primary` | No primary is set |
| `in_use` | `current` is the primary (also before any request, when `current` is empty) |
| `kept` | `current` is the model the operator kept |
| `quota` | The primary (or its provider, or everything) is cooling down for a used-up quota |
| `limit_reached` | The primary is a subscription in its `limit reached` wait |
| `failing` | The primary is cooling down after failures, or the turn used up its attempts |
| `paid_not_allowed` | The primary is paid and paid use is not allowed now |
| `not_suited` | The primary could not take that one request: no tool calling, no image input, or too small a context |
| `other` | Nothing above explains the difference: the primary is no longer pinned, or it can't be used for any request (no known price under a daily limit, an unknown cost class, a provider the router does not route) |
| `hermes_model` | The newest request went out on Hermes's own model (the router chose none, `current` is empty) and none of the causes above explains it; with a cause (a quota, a limit, a failure, paid not allowed) that cause's code is given, still with `current` empty |

A request the pinned model could not take records why in its decision's `reason` (`...; pinned <id> <why>`).
When the why is about that request only (`not_suited`), the one-request detour is not a switch: neither it nor the way back is written to the switch history, and
`since` stays empty for it.

Sentences for the codes belong to the page, not the router.

## Switch history

Every time a consumer is given a different model than its previous choice, the router writes a row to the
`switches` table (`at`, `consumer`, `from_id`, `to_id`, `code`, `cost_class`); the newest 5000 are kept, far more
than the 1000 decisions, so a month of switches survives. `code` is the strip code for the routed consumer and empty for any
other consumer. The first choice a consumer ever gets is not a switch.
`history {since, until}` (seconds since 1970, UTC, like `results`) answers `{switches: [{at, consumer, from, to,
code}], from, consumer}`, newest first (`consumer` is the routed consumer); `from` is the earliest time the history covers (when it began, or the oldest kept
switch once older ones were dropped).

## Log (`module log router`)

Stream `router`. No prompt or message text is logged.

| Event | When | Fields |
|---|---|---|
| `route` | A request was sent to a different model than Hermes chose | `tier`, `chosen` (resource id), `reason` |
| `cooldown` | A resource was set aside after an error | `resource`, `reason`, `seconds` |
| `quota_cooldown` | A quota scope was set aside because its quota ran out | `scope`, `until` |
| `cooldown` (limit reached) | A subscribed model answered 429 and was set aside for `subscription_wait_seconds` | `resource`, `reason`, `seconds` |
| `spend_read_failed` | Today's paid total could not be read (the meter or registry did not answer, or the read raised); logged when reading goes from working to failing, not on every try | `error` (`unreadable` or the error type) |
| `spend_read_recovered` | Today's paid total could be read again after a failure | |

Audited changes (`module.router.<name>`): `pin`, `auto`, `rule_add`, `rule_remove`, `budget`, `spend_limit`
(`cents_per_day`, `after`), `rules_set` (`quota`, `failure`), `primary_set`, `keep` and `back` (each with the
model, or `none`), `hard_stop` (reason `paid limit reached` for the dollar limit), plus the paid-use records
listed under Quotas.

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
| Action | `status`, `explain {tokens, tools, vision}`, `results {since, until}`, `readiness`, `spend`, `strip`, `history {since, until}`, `check {action, args}` | yes |
| Action | `pin {consumer, id}`, `auto {consumer}`, `rule_add {consumer, min_tier}`, `rule_remove {consumer}`, `budget {paid_requests_per_day}`, `cooldown_clear {id}`, `spend_limit {cents_per_day, after}`, `rules_set {quota, failure}`, `primary_set {id}`, `keep {id}`, `back` | no |
| Panel | `router.status` | |
| Config | `[modules.router]` `consumer` (`main`), `providers` (`["conversation"]`: the provider the main conversation's requests use; or a list of provider ids), `max_attempts` (3, 1-10), `cooldown_seconds` (60, 5-86400), `subscription_wait_seconds` (3600, 60-86400), `hard_stop` (false) | |

Changes are checked before they apply (ADR-0019). `check` is what Signalbox runs for each of the change
actions (`pin`, `auto`, `rule_add`, `rule_remove`, `budget`, `spend_limit`, `rules_set`, `primary_set`, `keep`, `back`, `cooldown_clear`). A paid rule or a higher budget is a warning when paid models can then actually be used (the
`llm.paid` grant, a rule and a budget above 0 all present). Otherwise the check notes what is still missing.
Pins, rules, the budget, the primary, Keep and Back can be undone with `change undo <id>` (Back's ended cool-down cannot be put back). A cleared cool-down cannot be put back.

`hard_stop` stays off by default (operator decision Q-SY-H6-SD-1, 2026-12-06,
`docs/qa/23-h6-secure-defaults.md`). With it off, a request the router cannot place goes out with the model Hermes
chose, and that model may be a paid one. Signalbox itself sends nothing paid until you grant `llm.paid` and set a
rule and a budget.

Capabilities: `hermes.hooks` and `ui.panel` (required to start); `llm.free`, `llm.paid` (optional in the
manifest, so auto-start does not wait for them, and checked on every request: without `llm.free` no free or
self-hosted resource is chosen, without `llm.paid` no paid one). The router needs the `resources` module running; without it every request passes through.

## State and removal

Tables `rules`, `pins`, `cooldowns`, `spend` (paid requests per day), `kv` (the paid budget, the dollar limit and
its `after`, the rule switches, where the switch history begins), `decisions` (newest 1000) and `switches` (newest 5000). Removed with the module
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
