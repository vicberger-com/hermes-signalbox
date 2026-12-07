# Breaker: loop and runaway-spend circuit breakers

Stops a runaway turn before it uses up a budget (H6 WP7, #223 idea 8; ADR-0020). Off until you turn it on: it
starts `manual` and needs its own capability, `hermes.tool_gate`.

## What it does

It counts on two Hermes hooks that already fire, so it adds no work per request:

- **Rule 1, repeated tool error.** The same tool fails with the same error `same_error_limit` times in a row
  in one session (default 5). Signalbox compares a digest of the error: the module never sees the error text,
  the tool's arguments or its output.
- **Rule 2, token rate.** The tokens (input and output) of the last 60 seconds go above `tokens_per_minute`
  (default 0, off).

When a rule trips:

1. Every further tool call is blocked, with the sentence "This tool call was stopped by the breaker module
   (repeated tool error)." Hermes shows it as the tool's result.
2. One high notice goes to the Inbox, saying what tripped and how to lift it.
3. Every next turn is blocked the same way, until you acknowledge it.

The stop is kept in the module's state, so a restart does not lift it. Stopping the module does.

## Turning it on

```
signalbox module grant breaker --capability hermes.hooks
signalbox module grant breaker --capability hermes.tool_gate
signalbox module grant breaker --capability notify
signalbox module grant breaker --capability ui.panel
signalbox module activate breaker
```

Settings, `[modules.breaker]` in `config.toml` (or `signalbox config set --module breaker ...`):

| Setting | Default | Meaning |
|---|---|---|
| `same_error_limit` | 5 | The same error this many times in a row trips it; 0 off, otherwise 2 to 100 |
| `tokens_per_minute` | 0 | Tokens in the last 60 seconds above this trip it; 0 off |

## Lifting a stop

```
signalbox module action breaker --action acknowledge
```

The model cannot lift its own stop: `acknowledge` changes state, so the model's tools refuse it. The counts
start again after an acknowledgement.

## Results (`module results breaker`)

Standard: A turn that keeps repeating a failing tool call, or spends tokens faster than the set rate, is stopped, and nothing more runs until the operator acknowledges it.

`results` counts the stops over the period by rule, the tool calls and turns blocked, and the
acknowledgements. A period with no stop gives nothing to judge.

## Log (`module log breaker`)

| Event | When | Fields |
|---|---|---|
| `tripped` | A rule tripped and a stop is now in force | `rule` (`same_error` or `token_rate`), `tool` and `count`, or `tokens` |
| `acknowledged` | The operator lifted the stop | `rule` |

## Control surface

| Action | Changes state | Model may run it |
|---|---|---|
| `status` | no | yes |
| `acknowledge` | yes | no |
| `results` | no | yes |

Panel `breaker.status`: whether a stop is in force and why, the longest run of one repeated error, and the
tokens of the last minute.

## Limits

- A hung gate cannot let calls through: Hermes bounds `pre_tool_call` callbacks by
  `plugins.hook_callback_timeout` and blocks the call when one times out. A gate that raises does not block,
  so a bug in a module cannot stop every tool call; that is audited as `module.gate_rejected` or a bridge
  error.
- The token rate counts what Hermes reports in `usage` after each response. A single very large response is
  counted once it is done.
- A stop blocks every session, not only the one that tripped it.

## State and removal

One row (`stop`) in its own `kv` table, and the daily counts for `results` (`tally`). Removing the module
drops both.
