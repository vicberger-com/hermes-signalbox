# ADR-0020: Circuit breakers on tool calls

Status: accepted, 2026-12-06. Phase H6 (v1.2.0), work package 7 (#223 idea 8, #249). Pre-work:
[21-h6-prework.md](../qa/21-h6-prework.md), questions 2 and 10 (which named this record "ADR-0018" before that
number went to module results).

## Context

A turn can run away in two ways that nothing in Signalbox stopped: the model calls a tool that fails, and
calls it again with the same result, over and over; or a loop of requests spends tokens far faster than any
person would. On the operator's install, 98 of 2,264 tool calls (4.3 %) were an exact repeat within five
minutes. The router's budget and the meter's quotas act on paid requests and on totals per day; neither stops a
turn while it is running.

Hermes offers what is needed. `post_tool_call` fires after every tool call with the tool's name, a status and,
on error, the error's type and message. `post_api_request` fires after every response with its `usage`.
`pre_tool_call` may return `{"action": "block", "message"}`, and Hermes bounds that callback by
`plugins.hook_callback_timeout` and fails it **closed** (the call is blocked) when it times out or is still
running (`hermes_cli/plugins_dispatch.py`, `_HOOK_TIMEOUT_FAIL_CLOSED_HOOKS`; the same in v0.23.2, which CI
pins). `pre_llm_call` may block a turn; Signalbox already uses it for module gates (ADR-0006).

## Decision

### A new module surface: the tool gate

- **Capability `hermes.tool_gate`** ("Stop tool calls: block Hermes tool calls, with a stated reason, before
  they run"). Default-deny like every capability; a module also declares `gate:pre_tool_call` in
  `contributes.hooks`.
- **`ctx.hermes_tool_gate(fn)`**: `fn(metadata) -> reason code | None` runs before each tool call. The
  metadata is the tool's name and the call's ids, never its arguments.
- The core writes the sentence Hermes shows as the tool's result: "This tool call was stopped by the
  <module> module (<reason words>). Do not retry it; ask the operator to check Signalbox." Module text never
  reaches the model. Each block is audited (`module.tool_blocked`, with the tool's name and the code).
- **Failure.** A gate that raises, or answers in another form, does not block (audited), so a bug cannot stop
  every tool call; this matches the turn gate. A gate that hangs blocks the call, because Hermes fails the
  whole `pre_tool_call` callback closed on its timeout. A real-Hermes test pins that.
- In the adapter, the tool gates run first in the one `pre_tool_call` callback; a block wins over the WP8
  approval step, which runs only for `signalbox_request_change`.

### A new observer hook: `post_tool_call`, as metadata

Forwarded to modules with `hermes.hooks` like the other observer hooks (ADR-0004 decision 6). The allow-list
gains `tool_name` and `status`. For an error, the core adds `error_sha`, the first 16 hex digits of SHA-256
over the tool's name, the error type and the error message. A module can tell the same error repeating; it
never sees the error text, the arguments or the output (an error message can quote paths and arguments).

### The bundled `breaker` module

- Rule 1: the same tool fails with the same `error_sha` `same_error_limit` times in a row in one session
  (default 5; 0 off, otherwise 2 to 100). A success or another error resets the count.
- Rule 2: the tokens reported in `usage` (every `*_tokens` bucket except `reasoning_tokens`) over the last 60
  seconds go above `tokens_per_minute` (default 0, off; no value suits every install).
- When a rule trips: the stop is stored (a restart keeps it), one high Inbox notice says what tripped and how
  to lift it, every further tool call is blocked by the tool gate and every next turn by the turn gate.
- `acknowledge` lifts it. It changes state, so the model cannot lift its own stop.
- Off until the operator turns it on: `manual`, and it needs `hermes.tool_gate`.
- The five ADR-0016 parts: declared settings (configuration), `status` and `acknowledge` (controls), the
  `breaker.status` panel (status), `results` against its standard (ADR-0018), and its `breaker` log stream.

## Consequences

- A loop on one failing tool, or a burst of spend, stops within the turn, and the operator decides when work
  resumes.
- A stop blocks every session, not only the one that tripped it; acknowledging lifts it for all.
- The token rate is counted after each response, so one very large response is counted when it is done.
- Any module can now ask to stop tool calls. Granting `hermes.tool_gate` lets a module block the agent's
  tools, never run or change them, and every block is audited and explained.
