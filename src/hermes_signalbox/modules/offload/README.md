# Offload (bundled module, M11)

Sends work you choose to cheaper resources on this machine. Q&A:
[docs/qa/12-m11-prework.md](../../../../docs/qa/12-m11-prework.md); broker: [ADR-0010](../../../../docs/adr/0010-net-outbound-broker.md).

## Connectors

| Connector | License class | Talks to | Sends only | Default |
|---|---|---|---|---|
| `jevk5` | local | `jevk5_url` (`http://127.0.0.1:8090/v1/systemone`) | `state`, `questions`, `kind` | on |
| `n8n` | source-available | `n8n_webhook` (loopback only) | `task`, `input` | off until allowed |
| `claude-code` | proprietary | `claude -p --tools ""` (no tools; prompt on stdin; empty working directory) | `prompt` | off until allowed |
| `codex` | proprietary | `codex exec --sandbox read-only -` (prompt on stdin; empty working directory) | `prompt` | off until allowed |

A payload field outside a connector's list is refused before anything is sent. Claude Code runs with all tools
disabled, so it can only see the prompt. **Codex has no no-tools mode:** its read-only sandbox can still read
files your account can read, so treat allowing `codex` as allowing it to read local files. Only loopback hosts are allowed.
The audit log records the connector and field names, never values; the webhook path (a credential) is never
shown.

Process connectors run in a new empty temporary directory. On Windows a helper the CLI leaves running can hold
it for a moment; removal is retried for up to 1.5 s, and if it still fails the run still succeeds and the
`offload` log stream records `workdir_cleanup_failed` (connector, error class, path). Empty leftovers older than
10 minutes are removed on the next run.

## Results (`module results offload`)

Standard: Each task handed to an outside agent or service is sent with only the fields its connector allows, and a process run leaves no working directory behind.

`results` counts, per connector, the runs over the period, those that failed (the other side's answer or exit code) and the working directories a process run could not remove. The standard is met when none was left behind.

## Log (`module log offload`)

Stream `offload`. Field names only: the data sent and the answer are never logged.

| Event | When | Fields |
|---|---|---|
| `run` | A `run` was sent to a connector (refused payloads are not sent and not logged) | `connector`, `fields`, `outcome` (`ok` or `failed`), `error` (class, on failure), `duration_ms` |
| `workdir_cleanup_failed` | A process run's empty working folder could not be removed | `connector`, `error` (class), `path` |

## Control surface

| Kind | Name | Model may run |
|---|---|---|
| Action | `connectors` (declarations, enabled state), `report` (runs and failures) | yes |
| Action | `run {connector, payload}` (`payload`: a JSON object encoded as a string) | no |
| Panel | `offload.status` | |
| Config | `[modules.offload]` `allow` ([]), `jevk5_url`, `n8n_webhook`, `timeout_seconds` (60, 5-600) | |

Grant `net.outbound` and `ui.panel` (and `process.spawn` for the agent CLIs), then activate (manual).

## Security review (M11 gate)

Reviewed 2026-11-20 by a fresh subagent with the M11 diff and threat table.

| Finding | Disposition |
|---|---|
| (high) Agent CLIs ran with their tools in Signalbox's working directory, so they could read local files beyond the declared `prompt` | **Fixed** for Claude Code (`--tools ""`); Codex runs in its read-only sandbox (still reads files: documented); both run in an empty working directory (broker gains `cwd`) |
| (low) A bare manifest host allows any port | **Accepted**, documented in ADR-0010; offload only uses the URLs you configure |
| (low) Malformed URLs raised raw errors before the policy check | **Fixed** |
| (low) A trickling server could hold a call far past its timeout | **Fixed.** Total deadline |
| (low) A response cut short before its length was returned as success | **Fixed.** Treated as a failure |

