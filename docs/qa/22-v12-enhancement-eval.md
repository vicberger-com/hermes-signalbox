# Evaluation Q&A: v1.2.0 enhancement candidates (#223)

Date: 2026-11-29. Input: issue #223 (ten ideas, operator 2026-11-26). Operator decision Q-SY-V12-SCOPE-1 (a):
evaluate after v1.1.0 ships, for v1.2.0; nothing is built before each idea has a scope class.

This file gives each idea a class: **build** (in v1.2.0), **defer** (kept, with the condition that reopens it)
or **drop** (with the reason). It follows the method set in #223:

1. Read the Hermes plugin API for each "first question" and record file and line.
2. Measure before proposing.
3. For each idea: user value, smallest slice, capability, security impact, hot-path cost.
4. One issue per idea that is kept.

v1.2.0 is already the H6 release ([21-h6-prework.md](21-h6-prework.md), operator validation surfaces).
Anything classed build here is added to that release only where it shares H6 code or is small. Everything
else goes into a later minor release, so H6 keeps its scope.

## 1. What was read and measured

**Hermes source:** the installed Hermes Desktop build 2026.7946.591.0 (agent payload `hermes-agent/`), read
on 2026-11-29 from the installed files. Nothing was executed against a provider. Paths below are relative to
that payload. The line numbers come from a research pass. The claims that decide a class (the subagent
lifecycle `cancel`, `transform_tool_result`, the `tool_execution` middleware and the SDK `ConfirmDialog`) were
checked again by reading those lines.

**Measurements:** taken from a read-only copy of the operator's install (Signalbox `state.db` and Hermes
session store), counts only, never message text or tool arguments:

| Measure | Value | Sample |
|---|---|---|
| Responses metered | 679 | 2026-11-27 to 2026-11-30 (4 days), 4 models |
| Prompt-cache hit rate, all responses (cache read / (input + cache read)) | 98.6% (129.2 M cache-read tokens, 1.8 M uncached input) | same |
| Prompt-cache hit rate, Anthropic models | above 99.9% (88.8 M read, 836 uncached input) | 368 responses |
| Prompt-cache hit rate, free OpenRouter models | 95.8% and 30.5% | 308 and 3 responses |
| Cache-write tokens | 1.95 M (Anthropic only) | same |
| Router decisions | 650, all "no candidate", none chosen: the resource registry is empty, so the router passed every request through | 2026-11-26 to 2026-11-30 |
| Tool calls | 2,264 in 309 sessions | Hermes session store |
| Identical repeat within 5 minutes, same session (tool name + argument hash) | 98 (4.3%), of which `terminal` 49, `read_file` 22, `tool_call` 13, `write_file` 9, others 5 | same |

Limits: four days on one operator's install, mostly one main model. The router figure says nothing about routing
quality, because no routing happened (gap analysis V-11). Repeats were matched on exact arguments, and file
contents may have changed between two reads. No figure here is a benchmark.

## 2. Per idea

| # | Idea | Host API (first question answered) | Measured value | Class | Reason |
|---|---|---|---|---|---|
| 1a | Cache-hit **telemetry** | `post_api_request` carries normalised `cache_read_tokens` and `cache_write_tokens` for Anthropic, Codex and Responses, OpenAI-chat-shaped (OpenRouter, DeepSeek, Kimi) and Bedrock (`agent/usage_pricing.py:668-692`, `agent/api_request_hooks.py:35-47`). Native Gemini counters were not found. The meter already stores both buckets | Already measurable: 98.6% here | **build** (H6 WP5) | Small, no new capability, and it is exactly the "results over a period" the meter screen needs. Report the hit rate and cache-write cost per model and per day |
| 1b | Cache-**sticky** routing | Hooks get `session_id`, but not the provider `prompt_cache_key`, which is derived inside the transports (`agent/transports/chat_completions.py:77-116`). The `llm_request` middleware may change only `model` (`bridge.py`) | The router routed nothing on this install (V-11), and the main model already keeps above 99.9% of its prefix cached | **defer** | No value to show until the router routes real traffic. Reopen when router results (H6 WP5) show routed traffic with model switches inside a session. The smallest slice then: keep a session's chosen model for its lifetime unless it fails |
| 2 | Tool-call deduplication | Possible: a `tool_execution` middleware can return a result without running the tool (`hermes_cli/middleware.py:136-195`). Tools declare no read-only flag (`tools/registry.py:840-847`) | 4.3% exact repeats, mostly `terminal` and `write_file`, which must never be replayed. The safe kind (`read_file`, `skill_view`, `tool_search`) is about 1.1% of calls | **drop** for now | Low value against real risk: a stale file read returned as current is a wrong answer the model trusts. It needs a Signalbox-owned list of read-only tools that Hermes does not supply. Reopen if a longer sample shows read-only repeats above 5% |
| 3 | Cache-aware compaction | One plugin context engine can replace Hermes's compressor (`hermes_cli/plugins_context.py:543-562`, `agent/context_engine.py:97-135`); there is no hook that tunes the built-in one | Not measured; the high cache rate suggests the built-in compressor already keeps the prefix | **defer** (unchanged) | ADR-0012 and #73: build the task-level evaluation suite first. Replacing the compressor is exclusive and changes what the model remembers |
| 4 | Schema compression, lazy tool stubs | A plugin cannot change the tool list per turn. Hermes already defers MCP and plugin tools behind Tool Search above a context share (`model_tools.py:558-575`), and treats a toolset change as a cache break (`agent/conversation_loop.py:875`) | n/a | **drop** | The host already does it (Tool Search), and doing it again per turn would break the prompt cache that idea 1 protects |
| 5 | Parallel fan-out with cancellation | `ctx.subagent_lifecycle` offers `launch`, `wait`, `cancel` and `steer` for children a plugin launches (`agent/subagent_lifecycle.py:277`, `:344-361`). Children the model starts with `delegate_task` can be stopped only by the model or by a private import (`tools/delegate_tool_registry.py:133-147`) | n/a | **defer** | The workers module routes the model's own `delegate_task` children, which a plugin cannot cancel through a public API. Correct the workers README now: Hermes does offer cancel for plugin-launched children. Reopen if Signalbox ever launches its own children |
| 6 | Worker checkpointing and replay | `subagent_stop` gives a redacted summary, status and metadata-only tool history (`tools/delegate_tool_results.py:370-390`). Hermes's own `delegate_task(action='continue')` resumes a child from its stored transcript (`tools/delegate_tool_continue.py`). No transcript API for plugins | n/a | **drop** | Hermes already has resume, and a plugin copy would need the session store, which is not a plugin API. The workers ledger can show "resumable with continue" next to a failed child at no cost (H6 WP5 note) |
| 7 | Tiered escalation (draft, then verify) | Failure signals reach plugins without an extra model call: `finish_reason`, `api_request_error`, tool `status` and `error_type`, `child_status`, turn outcome (`agent/turn_response_intake.py:66-110`, `model_tools.py:694-735`, `agent/turn_finalizer.py:915-925`) | Router not routing (V-11) | **defer** | Needs a working router and a definition of "failed" agreed per consumer. Reopen together with 1b, once router results show traffic. First slice: escalate a role's next request one tier after N tool errors in a turn |
| 8 | Loop and runaway-spend circuit breakers | Counters can live on hot-path hooks that fire anyway (`pre_api_request`, `post_api_request`, `api_request_error`, `pre_tool_call`, `post_tool_call`). `pre_llm_call` can block a turn (`agent/turn_context.py:912-960`). There is no clean mid-turn stop; blocking every further tool call is the approximation (`hermes_cli/plugins.py:1209-1260`) | 98 exact repeats in 2,264 calls (4.3%) | **build** (next minor, after H6) | Real protection with little cost: counters on hooks that already fire, a refusal with a reason, and an Inbox notice. Smallest slice: a repeated identical tool error N times in a row, or a token rate above a set limit per minute, blocks further tool calls in that turn and blocks the next turn until acknowledged. It needs `pre_tool_call`, which Signalbox does not use yet, so it adds a hook (fail-closed in Hermes on timeout, `hermes_cli/plugins_dispatch.py:42-64`) and its own capability |
| 9 | Blast-radius approval | `pre_tool_call` can return `approve` to send any tool call to Hermes's human-approval gate (`hermes_cli/plugins.py:1209-1260`, `tools/approval.py:1372-1397`). A live wait resumes in place; otherwise the model must re-issue. No dry-run mode | n/a | **defer** | Hermes already has the gate; a Signalbox rule set on top of it ("approve any `terminal` call that matches X") is a policy feature with security weight. Evaluate after idea 8 has added the `pre_tool_call` hook and its capability. Never a dashboard approval (dashboard token exposure, SECURITY.md) |
| 10 | Prompt-injection quarantine | `transform_tool_result` can rewrite or label a result before the model sees it, but it fails open on plugin error (`model_tools.py:894-912`). ADR-0008 keeps Signalbox transforms deletion-only | Not measured: no labelled sample exists | **defer** | The #223 bar stands: a screen that misses is worse than none if it is trusted. Reopen only with a labelled sample and a measured detection and false-positive rate. Any change would also need an ADR-0008 amendment, because labelling adds text |

## 3. Result

| Class | Ideas | Where |
|---|---|---|
| build | 1a cache-hit telemetry | H6 WP5 (meter results) |
| build | 8 circuit breakers | Next minor after H6, own issue and pre-work |
| defer | 1b sticky routing, 7 escalation | Reopen when router results show routed traffic |
| defer | 3 compaction | ADR-0012 evaluation suite first (#73) |
| defer | 5 cancellation | Reopen if Signalbox launches its own children; fix the workers README note now |
| defer | 9 approval rules | After 8 adds the tool-call hook |
| defer | 10 injection quarantine | Needs a labelled sample and measured rates |
| drop | 2 tool-call dedup, 4 lazy stubs, 6 checkpoint/replay | Reasons in section 2 |

Two findings change the picture:

1. **The router routes nothing on the install** (gap analysis V-11), so every routing idea (1b, 7) has no
   traffic to improve. The first step is the operator's: register resources and bind a consumer, or stop the
   router. H6 then makes the state visible.
2. **Hermes already does three of the ideas**: Tool Search (4), resume with `continue` (6) and the approval
   gate (9). Signalbox adds value only where it measures or limits, not where it repeats the host.

## 4. Follow-up

- One issue per kept idea: 1a goes into #241 (H6 WP5). Idea 8 gets a new issue. The deferred ideas stay listed
  in #223 with their reopen condition. #223 is closed once the operator confirms which release each kept idea
  goes into; that is a release-scope decision, asked once and recorded.
- Workers README: replace "Hermes gives plugins no handle to stop a delegated child" with the precise
  statement (no public cancel for model-started `delegate_task` children; `subagent_lifecycle.cancel` exists for
  children a plugin launches). This goes in the next docs pull request.

## 5. Retro (fill in when the kept ideas ship)

| Assumption that was wrong | Correction | Affects |
|---|---|---|
