# Release 1.1.0

> **Type:** release · **Applies to:** v1.1.0 (pre-release) · **Last checked:** 2026-11-30 · **Status:** current

**Released:** 2026-11-29 · [Release page](https://github.com/vicberger-com/hermes-signalbox/releases/tag/v1.1.0) · [Changelog](https://github.com/vicberger-com/hermes-signalbox/blob/v1.1.0/CHANGELOG.md) · [Upgrade guide](https://github.com/vicberger-com/hermes-signalbox/blob/v1.1.0/docs/UPGRADING-1.1.md)

## Highlights

- **Renamed from Switchyard to Signalbox** (ADR-0015): plugin, commands, tools, package, and repository now use the `signalbox` name.
- **Human-readable output**: chat replies and CLI text are now Markdown/plain text by default; raw JSON via `json=true` / `--json`.
- **Dashboard overhaul**: Modules view has descriptions, versions, sources, update state, and settable start mode; Reports view shows purpose + summary first, raw JSON collapsed; Inbox has time, severity, filter, grouped repeats, open count.
- **Labels & summaries**: every capability, status, mode, severity, actor, and core audit action has a label; every report kind has a deterministic `purpose` and `summary`.
- **Acceptance**: one counted run (install → chat → upgrade 1.0.3→1.1.0 → uninstall, 0 differences) and operator usability review on a live Desktop install.

## Upgrading from 1.0.3

Follow [UPGRADING-1.1.md](https://github.com/vicberger-com/hermes-signalbox/blob/v1.1.0/docs/UPGRADING-1.1.md); key points:

1. Disable and remove old plugin: `hermes plugins disable switchyard` → `hermes plugins remove switchyard`
2. Install new plugin: `hermes plugins install vicberger-com/hermes-signalbox --ref <SHA> --no-enable` → `hermes plugins enable signalbox --no-allow-tool-override`
3. Restart gateway: `hermes gateway restart`
4. Data, grants, and audit log are copied to new data directory on first start; old directory kept for rollback (`migrated-to-signalbox.txt` marker added)
5. **All names changed** — update scripts, saved prompts, services:
   - `/signalbox`, `hermes signalbox`, `hermes-signalbox` (standalone), `signalbox_*` (tools), `hermes_signalbox` (Python package)
   - Env vars: `SIGNALBOX_DATA_DIR`, `SIGNALBOX_SECRET_<NAME>` (old `SWITCHYARD_*` still work with deprecation warning)
6. Text output is now human-readable; use `--json` / `json=true` for machine output
6. Chat shows web addresses as plain text; dashboard shows links with visible host

## Security

- 11 phase-end review findings (R-1 to R-11) and 11 independent re-review findings fixed or dispositioned: see [docs/qa/19-h5-prework.md sections 8-9](https://github.com/vicberger-com/hermes-signalbox/blob/v1.1.0/docs/qa/19-h5-prework.md).
- R-1 (Medium): Human formatter neutralises module-written text (control/format chars, Markdown constructs, bare links).
- R-3 (Low): First-start data copy refuses symlinks/junctions.
- R-5 (Info): Bare `https://` in module text stays clickable in Markdown renderers.
- Same-user limits documented in DESIGN §4 and SECURITY.md.

## Verify the download

```bash
sha256sum -c SHA256SUMS --ignore-missing
gh attestation verify hermes_signalbox-1.1.0-py3-none-any.whl -R vicberger-com/hermes-signalbox
```

---

**Sources:** [CHANGELOG.md](https://github.com/vicberger-com/hermes-signalbox/blob/v1.1.0/CHANGELOG.md)