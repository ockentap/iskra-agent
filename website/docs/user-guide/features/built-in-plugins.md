---
sidebar_position: 12
sidebar_label: "Built-in Plugins"
title: "Built-in Plugins"
description: "Plugins shipped with Iskra that run automatically via lifecycle hooks — disk-cleanup and friends"
---

# Built-in Plugins

Iskra ships a small set of plugins bundled with the repository. They live under `<repo>/plugins/<name>/` and load automatically alongside user-installed plugins in `~/.iskra/plugins/`. They use the same plugin surface as third-party plugins — hooks, tools, slash commands — just maintained in-tree.

See the [Plugins](./plugins.md) page for the general plugin system, and [Build a Iskra Plugin](../../developer-guide/plugins/index.md) to write your own.

## How discovery works

The `PluginManager` scans four sources, in order:

1. **Bundled** — `<repo>/plugins/<name>/` (what this page documents)
2. **User** — `~/.iskra/plugins/<name>/`
3. **Project** — `./.iskra/plugins/<name>/` (requires `ISKRA_ENABLE_PROJECT_PLUGINS=1`)
4. **Pip entry points** — `iskra_agent.plugins`

On name collision, later sources win — a user plugin named `disk-cleanup` would replace the bundled one.

`plugins/memory/` and `plugins/context_engine/` are deliberately excluded from bundled scanning. Those directories use their own discovery paths because memory providers and context engines are single-select providers configured through `iskra memory setup` / `context.engine` in config.

## Bundled plugins are opt-in

Bundled plugins ship disabled. Discovery finds them (they appear in `iskra plugins list` and the interactive `iskra plugins` UI), but none load until you explicitly enable them:

```bash
iskra plugins enable disk-cleanup
```

Or via `~/.iskra/config.yaml`:

```yaml
plugins:
  enabled:
    - disk-cleanup
```

This is the same mechanism user-installed plugins use. Bundled plugins are never auto-enabled — not on fresh install, not for existing users upgrading to a newer Iskra. You always opt in explicitly.

To turn a bundled plugin off again:

```bash
iskra plugins disable disk-cleanup
# or: remove it from plugins.enabled in config.yaml
```

## Currently shipped

The repo ships these bundled plugins under `plugins/`. All are opt-in — enable them via `iskra plugins enable <name>`.

| Plugin | Kind | Purpose |
|---|---|---|
| `disk-cleanup` | hooks + slash command | Auto-track ephemeral files and clean them on session end |
| `security-guidance` | hooks | Pattern-match dangerous code on `write_file`/`patch` and append a security warning (or block) — 25 rules (Apache-2.0 fork of Anthropic's `claude-plugins-official` patterns) |
| `image_gen/openai` | image backend | OpenAI GPT Image 2 and 2.5 Flare/Sunburst generation and editing (API key) |
| `image_gen/openai-codex` | image backend | OpenAI image generation via Codex OAuth |
| `image_gen/xai` | image backend | xAI `grok-2-image` backend |
| `iskra-achievements` | dashboard tab | Steam-style collectible badges generated from your real Iskra session history |
| `kanban/dashboard` | dashboard tab | Kanban board UI for the multi-agent dispatcher — tasks, comments, fan-out, board switching. See [Kanban Multi-Agent](./kanban.md). |
| `watch-for` | tool + hook + slash command | Wake the conversation itself when a hand-off to the user is done — the agent arms a shell check and a ticker wakes the same session when it passes |
| `work-loop` | hooks + slash command | Keep open work moving: a work contract every turn plus a turn-end guard that arms one hidden self-wake when a reply leaves work open with no armed wake |

Memory providers (`plugins/memory/*`) and context engines (`plugins/context_engine/*`) are listed separately on [Memory Providers](./memory-providers.md) — they're managed through `iskra memory` and `iskra plugins` respectively. The full per-plugin detail for the two long-running hooks-based plugins follows.

### watch-for

Wakes the conversation itself when the user's side of a hand-off is done — the agent never has to end a turn with "tell me when it's done".

**How it works:**

- `watch_for(what=..., check='<shell, exit 0 = done>', next=..., every='15s', timeout='2h')` arms a watcher: `check` is a shell probe, exit 0 means done (anything else = not yet). A per-profile ticker runs it every `every` seconds (default 15 s, min 5 s).
- The moment it exits 0, the plugin injects an auto-wake turn into the **same conversation** (`PluginContext.inject_message`, the session key first, the chat origin as fallback) carrying `what`, the check output and `next`. At `timeout` (default 2h; `0` = never) it fires a "still not done" wake instead.
- `watch_for(action='list')`, `watch_for(action='cancel', id=...)` and `/watch [list | cancel <id>]` manage armed watchers. A `pre_llm_call` hook injects the armed list and a one-line rule telling the agent to arm a watcher instead of asking the user to report back (`plugins.entries.watch-for.settings.rule` toggles the rule).
- State lives at `$ISKRA_HOME/watch-for/waiters.json` (ticker lease `ticker.lock`). Check commands run as `bash -c` in the gateway's environment.
- Bundled plugins are trusted for gateway injection; a third-party plugin needs `plugins.entries.<id>.allow_gateway_injection: true`.

**Enabling:** `iskra plugins enable watch-for` (a fork default — enabled on fresh homes).

### work-loop

Keeps an agent from starting a task, hitting a snag, then sitting on it — the turn-end guard acts like a person who notices work is still open.

**How it works:**

- A `pre_llm_call` hook injects the work contract: every turn ends DONE, ARMED (`live_message` / `watch_for` / cron will wake you), HANDOFF (one concrete question for the user, with what you tried), or WORKING. On a snag, try 2–3 different routes before handing off (`plugins.entries.work-loop.settings.rule`).
- A zero-token `post_llm_call` hook checks each final reply. When it leaves work open — a promise/next step, an in-progress todo in this conversation, or a reply that stopped on a snag — and no `live_message`, `watch_for`, or soon cron wake is armed here, it arms **one** hidden self-wake ~45 s later. The wake carries a person-like self-check: continue with the next concrete step, close the task, or hand off with one clear ask.
- Wakes are capped (`max_auto`, default 2) and back off: a wake turn that used tools and still has open work re-arms fast; a stalled one waits 15 min. A user message cancels the pending record.
- `/workloop [list | close <id>]` shows or closes this conversation's records. State lives at `$ISKRA_HOME/work-loop/loops.json` (ticker lease `ticker.lock`). Gateway failures stay on their own retry path — this guard never keys on user phrases or polls on a timer.

**Enabling:** `iskra plugins enable work-loop` (a fork default — enabled on fresh homes).

### disk-cleanup

Auto-tracks and removes ephemeral files created during sessions — test scripts, temp outputs, cron logs, stale chrome profiles — without requiring the agent to remember to call a tool.

**How it works:**

| Hook | Behaviour |
|---|---|
| `post_tool_call` | When `write_file` / `terminal` / `patch` creates a file matching `test_*`, `tmp_*`, or `*.test.*` inside `ISKRA_HOME` or `/tmp/iskra-*`, track it silently as `test` / `temp` / `cron-output`. | <!-- no-tmp: ok — documents the plugin's scope guard -->
| `on_session_end` | If any test files were auto-tracked during the turn, run the safe `quick` cleanup and log a one-line summary. Stays silent otherwise. |

**Deletion rules:**

| Category | Threshold | Confirmation |
|---|---|---|
| `test` | every session end | Never |
| `temp` | >7 days since tracked | Never |
| `cron-output` | >14 days since tracked | Never |
| empty dirs under ISKRA_HOME | always | Never |
| `research` | >30 days, beyond 10 newest | Always (deep only) |
| `chrome-profile` | >14 days since tracked | Always (deep only) |
| files >500 MB | never auto | Always (deep only) |

**Slash command** — `/disk-cleanup` available in both CLI and gateway sessions:

```
/disk-cleanup status                     # breakdown + top-10 largest
/disk-cleanup dry-run                    # preview without deleting
/disk-cleanup quick                      # run safe cleanup now
/disk-cleanup deep                       # quick + list items needing confirmation
/disk-cleanup track <path> <category>    # manual tracking
/disk-cleanup forget <path>              # stop tracking (does not delete)
```

**State** — everything lives at `$ISKRA_HOME/disk-cleanup/`:

| File | Contents |
|---|---|
| `tracked.json` | Tracked paths with category, size, and timestamp |
| `tracked.json.bak` | Atomic-write backup of the above |
| `cleanup.log` | Append-only audit trail of every track / skip / reject / delete |

<!-- no-tmp: ok — documents the plugin's scope guard -->
**Safety** — cleanup only ever touches paths under `ISKRA_HOME` or `/tmp/iskra-*`. Windows mounts (`/mnt/c/...`) are rejected. Well-known top-level state dirs (`logs/`, `memories/`, `sessions/`, `cron/`, `cache/`, `skills/`, `plugins/`, `disk-cleanup/` itself) are never removed even when empty — a fresh install does not get gutted on first session end. User project trees (`workspace/`, `projects/`, `plans/`, `home/`) are never tracked or swept at all: a `test_*.py` or `tmp_*` file inside your project is source code, not scratch. `kanban/` (task attachments and workspaces) is never tracked either, and a tracked *directory* under a protected top level such as `cache/` is never removed — only the files inside it age out.

**Enabling:** `iskra plugins enable disk-cleanup` (or check the box in `iskra plugins`).

**Disabling again:** `iskra plugins disable disk-cleanup`.

### security-guidance

Fast pattern-matched security warnings on file writes. When the agent's `write_file` / `patch` / `skill_manage` calls carry content matching a known-dangerous code pattern — `pickle.load`, `yaml.load` without `SafeLoader`, `eval(`, `os.system`, `subprocess(...,  shell=True)`, JS `child_process.exec`, React `dangerouslySetInnerHTML`, raw `.innerHTML =` / `.outerHTML =` / `document.write`, Node `crypto.createCipher`, AES ECB mode, TLS verification disabled, XXE-prone `xml.etree` / `minidom` parsers, `<script src="//..." >` without SRI, `torch.load` without `weights_only=True`, GitHub Actions `${{ github.event.* }}` injection — the plugin appends a `⚠️ Security guidance` block to the tool's result.

The file is still written. The model reads the warning in the next turn's tool message and can either fix the code or document why the construct is safe in this context. Pattern matching has a non-trivial false-positive rate, which is why warn (not block) is the default.

**Coverage:** 25 rules total, covering unsafe deserialization, command injection, XSS sinks, crypto footguns, XXE, supply-chain (SRI), and CI/CD workflow injection. The pattern data is a verbatim Apache-2.0 fork of [Anthropic's `claude-plugins-official`](https://github.com/anthropics/claude-plugins-official/tree/main/plugins/security-guidance/hooks) — see the plugin's `LICENSE` and `NOTICE` files for attribution.

**Modes:**

| Env var | Effect |
|---|---|
| (unset) | **warn mode** (default) — file is written, warning appended to result |
| `SECURITY_GUIDANCE_BLOCK=1` | **block mode** — write refused, warning returned as the block reason |
| `SECURITY_GUIDANCE_DISABLE=1` | kill switch — plugin loads but does nothing |

**Enabling:** `iskra plugins enable security-guidance` (or check the box in `iskra plugins`).

**Disabling again:** `iskra plugins disable security-guidance`.

**What it does not do (yet):** the upstream Anthropic plugin has two more layers — an LLM diff review on each agent turn that touched files, and an agentic commit-time review that traces data flow across files. Neither is ported. The agent can already run those reviews on demand via `delegate_task`.

### Langfuse (moved to the plugin catalog)

Langfuse tracing is no longer bundled with Iskra. It ships as the official
[`langfuse`](https://github.com/Ockentap/hermes-official-plugins/tree/main/langfuse) catalog plugin, with the same hooks, `ISKRA_LANGFUSE_*`
environment variables and capture modes:

```bash
iskra plugins install langfuse
```

Agents that had `observability/langfuse` enabled get the plugin installed and
enabled automatically by `iskra update` (or on the first start after updating),
and keep tracing to the same Langfuse project. Setup, tuning and capture modes
are documented in the [plugin's README](https://github.com/Ockentap/hermes-official-plugins/tree/main/langfuse).

### Google Meet and Teams meeting pipeline (moved to the plugin catalog)

The Google Meet participant and the Microsoft Teams meeting pipeline are no
longer bundled with Iskra. They ship as the official
[`google-meet`](https://github.com/Ockentap/hermes-official-plugins/tree/main/google-meet)
and [`teams-pipeline`](https://github.com/Ockentap/hermes-official-plugins/tree/main/teams-pipeline)
catalog plugins. Both stay opt-in — install only the one you want:

```bash
iskra plugins install google-meet --enable      # meet_join / meet_status / meet_transcript / meet_leave / meet_say
iskra plugins install teams-pipeline --enable   # Graph-backed Teams meeting summaries
```

Agents that had `google_meet` or `teams_pipeline` enabled get the matching
plugin installed and enabled automatically by `iskra update` (or on the next
agent or gateway start). The old names keep working as aliases in
`plugins.enabled` / `plugins.disabled`. Tool names, the `google_meet` toolset,
the `iskra meet` and `iskra teams-pipeline` commands, the `ISKRA_MEET_*` and
`MSGRAPH_*` environment variables, `platforms.teams.extra.meeting_pipeline`
and the stored data (`workspace/meetings/`, `teams_pipeline_store.json`) are
unchanged.

What the `google-meet` plugin sends off the machine: the bot opens the Meet
URL in Playwright's Chromium (Google Meet sees the guest name and the bot's
camera and microphone, which are Chromium's fake devices in transcribe mode);
captions are scraped from the page into a local `transcript.txt` and reach
your model provider only as `meet_transcript` tool output. Realtime mode sends
the `meet_say` text (plus the session instructions and voice) to the OpenAI
Realtime API and plays the returned speech into the call; meeting audio is
never sent to OpenAI. A remote node is reached over a plain WebSocket with a
shared token. The plugin's README has the full list with code references.

Known limitation: Iskra runs `on_session_end` after every agent turn, and the
plugin's hook stops a running bot, so a meeting joined with `meet_join` is left
when that turn ends
([hermes-official-plugins#518](https://github.com/Ockentap/hermes-official-plugins/issues/518)).
Remote nodes run transcribe mode only.

The `iskra-agent[google-meet]` extra is gone: `iskra plugins install
google-meet` installs Playwright and `websockets` itself, and `iskra meet
install` still installs Chromium and the audio tools. The
[Microsoft Graph webhook adapter](../messaging/msgraph-webhook.md) and the
[Teams](../messaging/teams.md) chat platform stay in core; see
[Teams meetings](../messaging/teams-meetings.md) for pipeline setup.

### NeMo Relay native integration (migration note)

NeMo Relay no longer uses a bundled Iskra plugin. Iskra supports it directly, so do not run `iskra plugins enable observability/nemo_relay`.

See the [NeMo Relay guide](../../integrations/nemo-relay.md) for setup, plugin configuration, and trace export.

Configure Relay middleware or exporters through a standard Relay `plugins.toml`. Iskra loads Relay's user configuration (`~/.config/nemo-relay/plugins.toml`) and then its machine-wide system configuration (`/etc/nemo-relay/plugins.toml`, or `%ProgramData%\nemo-relay\plugins.toml` on Windows). Set `ISKRA_NEMO_RELAY_PLUGINS_TOML` before starting Iskra only when you want an explicit file to replace the user configuration; the system configuration still has higher precedence. The policy is process-wide for every profile hosted by that Iskra process. Run `iskra doctor` to see which files apply. See the [NeMo Relay observability configuration](https://docs.nvidia.com/nemo/relay/configure-plugins/observability/about) for ATOF, ATIF, and OpenTelemetry options.

The old `ISKRA_NEMO_RELAY_ATOF_*` and `ISKRA_NEMO_RELAY_ATIF_*` settings no longer configure exporters. When `ISKRA_NEMO_RELAY_PLUGINS_TOML` is unset, the gateway warns about remaining legacy variables and `iskra doctor` reports them. Independently discovered Relay user or system exporters still apply.

**Automatic migration.** `iskra update` (and `iskra migrate relay`, or `iskra migrate relay --all-profiles` for every agent home) converts the legacy variables into `<iskra home>/relay-plugins.toml`, sets `ISKRA_NEMO_RELAY_PLUGINS_TOML` in that agent's `.env`, and comments the legacy lines out (nothing is deleted). Under a multiplexed gateway every agent home gets its own file. The generated file is validated through Relay before it is written; this is the shape it produces (note the `type = "file"` sink discriminator — a sink without it is rejected):

```toml
version = 1

[[components]]
kind = "observability"
enabled = true

[components.config]
version = 4
enable_full_payloads = false

[components.config.atof]
enabled = true

[[components.config.atof.sinks]]
type = "file"
output_directory = "/home/you/.iskra/telemetry/nemo-relay/atof"
filename = "iskra-atof.jsonl"
mode = "append"

[components.config.atif]
enabled = true
agent_name = "Iskra"
model_name = "unknown"
output_directory = "/home/you/.iskra/telemetry/nemo-relay/atif"
filename_template = "trajectory-{session_id}.json"

[components.config.opentelemetry]
enabled = false
endpoints = []

[components.config.policy]
unknown_component = "warn"
unknown_field = "warn"
unsupported_value = "error"
```

Then add `ISKRA_NEMO_RELAY_PLUGINS_TOML=/home/you/.iskra/relay-plugins.toml` to `.env` and restart the gateway.

#### Session-span segmentation (continuous sessions)

Relay exports a span when its scope closes. A continuous gateway session can keep its session span open for days even though each turn span exports normally. Optional segmentation rotates only the session scope at a turn boundary:

```yaml
gateway:
  telemetry:
    session_segments:
      on_compaction: false  # rotate after context compaction
      max_turns: 0          # 0 = unlimited; N = turns per segment
```

| Key | Default | Behavior |
|---|---:|---|
| `on_compaction` | `false` | Rotate after compaction completes, at the next turn boundary. |
| `max_turns` | `0` | Rotate after every N completed turns; `0` disables the cap. |

Both defaults preserve one session scope for the full session. Rotated spans retain the same `session_id` and add `iskra.session.segment` plus `iskra.session.segment_reason` (`compaction` or `max_turns`).

### iskra-achievements

Adds a **Steam-style achievements tab to the dashboard** — 60+ collectible, tiered badges generated from your real Iskra session history. Tool-chain feats, debugging patterns, vibe-coding streaks, skill/memory usage, model/provider variety, lifestyle quirks (weekend and night sessions). Originally authored by [@PCinkusz](https://github.com/PCinkusz) as an external plugin; brought in-tree so it stays in lockstep with Iskra feature changes.

**How it works:**

- Scans your entire `~/.iskra/state.db` session history on the dashboard backend
- Per-session stats are cached by `(started_at, last_active)` fingerprint, so only new or changed sessions re-analyze on subsequent scans
- First-ever scan runs in a background thread — the dashboard never blocks waiting for it, even on databases with thousands of sessions
- Unlock state is persisted to `$ISKRA_HOME/plugins/iskra-achievements/state.json`

**Tier progression:** Copper → Silver → Gold → Diamond → Olympian. Each card exposes a "What counts" section listing the exact metric being tracked.

**Achievement states:**

| State | Meaning |
|---|---|
| Unlocked | At least one tier achieved |
| Discovered | Known achievement, progress visible, not yet earned |
| Secret | Hidden until Iskra detects the first related signal in your history |

**API** — routes mount under `/api/plugins/iskra-achievements/`:

| Endpoint | Purpose |
|---|---|
| `GET /achievements` | Full catalog with per-badge unlock state (returns a pending placeholder while the first cold scan is running) |
| `GET /scan-status` | State of the background scanner: `idle` / `running` / `failed`, last duration, run count |
| `GET /recent-unlocks` | Twenty most recently unlocked badges, newest first |
| `GET /sessions/{id}/badges` | Badges earned primarily in one specific session |
| `POST /rescan` | Manual synchronous rescan (blocks; use when the user clicks the rescan button) |
| `POST /reset-state` | Clear unlock history and cached snapshot |

**State files** — live under `$ISKRA_HOME/plugins/iskra-achievements/`:

| File | Contents |
|---|---|
| `state.json` | Unlock history: which badges you've earned and when. Stable across Iskra updates. |
| `scan_snapshot.json` | Last completed scan payload (served immediately on dashboard load) |
| `scan_checkpoint.json` | Per-session stats cache keyed by fingerprint (makes warm rescans fast) |

**Performance notes:**

- Cold scan on ~8,000 sessions takes a few minutes. It runs in a background thread on first dashboard request; the UI sees a pending placeholder and polls `/scan-status`.
- **Incremental results during a cold scan** — the scanner publishes a partial snapshot every ~250 sessions so each dashboard refresh shows more badges unlocked as the scan progresses. No minute-long stare at zeros.
- Warm rescan reuses per-session stats for every session whose `started_at` + `last_active` fingerprint matches the checkpoint — completes in seconds even on large histories.
- The in-memory snapshot TTL is 120s; stale requests serve the old snapshot immediately and kick a background refresh. You never wait on a spinner just because TTL expired.

**Enabling:** Nothing to enable — `iskra-achievements` is a dashboard-only plugin (no lifecycle hooks, no model-visible tools). It auto-registers as a tab in `iskra dashboard` on first launch. The `plugins.enabled` config only gates lifecycle/tool plugins; dashboard plugins are discovered purely via their `dashboard/manifest.json`.

**Opting out:** Delete or rename `plugins/iskra-achievements/dashboard/manifest.json`, or override it with a user plugin of the same name in `~/.iskra/plugins/iskra-achievements/` that ships no dashboard. The plugin's state files under `$ISKRA_HOME/plugins/iskra-achievements/` survive — reinstalling preserves your unlock history.

## Adding a bundled plugin

Bundled plugins are written exactly like any other Iskra plugin — see [Build a Iskra Plugin](../../developer-guide/plugins/index.md). The only differences are:

- Directory lives at `<repo>/plugins/<name>/` instead of `~/.iskra/plugins/<name>/`
- Manifest source is reported as `bundled` in `iskra plugins list`
- User plugins with the same name override the bundled version

A plugin is a good candidate for bundling when:

- It has no optional dependencies (or they are already in the declared `all` extra)
- The behaviour benefits most users and is opt-out rather than opt-in
- The logic ties into lifecycle hooks that the agent would otherwise have to remember to invoke
- It complements a core capability without expanding the model-visible tool surface

Counter-examples — things that should stay as user-installable plugins, not bundled: third-party integrations with API keys, niche workflows, large dependency trees, anything that would meaningfully change agent behaviour by default.
