---
sidebar_position: 7
---

# Agent Commands Reference {#profile-commands-reference}

This page covers all commands related to [Iskra agents](../user-guide/profiles.md). For general CLI commands, see [CLI Commands Reference](./cli-commands.md).

## `iskra profile`

```bash
iskra profile <subcommand>
```

Top-level command for managing agents. Running `iskra profile` without a subcommand shows help.

| Subcommand | Description |
|------------|-------------|
| `list` | List all agents. |
| `use` | Set the active (default) agent. |
| `create` | Create a new agent. |
| `describe` | Read or set an agent's description (used by the kanban orchestrator for routing). |
| `delete` | Delete an agent. |
| `show` | Show details about an agent. |
| `alias` | Regenerate the shell alias for an agent. |
| `rename` | Rename an agent. |
| `export` | Export an agent to a tar.gz archive. |
| `import` | Import an agent from a tar.gz archive. |
| `install` | Install an agent distribution from a git URL or local directory. See [Agent Distributions](../user-guide/profile-distributions.md). |
| `update` | Re-pull a distribution-managed agent and re-apply its bundle. |
| `info` | Show distribution metadata for an agent (origin URL, commit, last update). |

## `iskra profile list`

```bash
iskra profile list
```

Lists all agents. The currently active agent is marked with `*`.

**Example:**

```bash
$ iskra profile list
  default
* work
  dev
  personal
```

No options.

## `iskra profile use`

```bash
iskra profile use <name>
```

Sets `<name>` as the active agent. All subsequent `iskra` commands (without `-p`) will use this agent.

| Argument | Description |
|----------|-------------|
| `<name>` | Agent name to activate. Use `default` to return to the base agent. |

**Example:**

```bash
iskra profile use work
iskra profile use default
```

## `iskra profile create`

```bash
iskra profile create <name> [options]
```

Creates a new agent.

| Argument / Option | Description |
|-------------------|-------------|
| `<name>` | Name for the new agent. Must be a valid directory name (alphanumeric, hyphens, underscores). |
| `--clone` | Copy `config.yaml`, `.env`, `SOUL.md`, skills, the curated `memories/MEMORY.md` / `memories/USER.md`, and the active `memory.provider`'s own config (`<provider>/` or `<provider>.json`, e.g. `hindsight/config.json`) from the current agent. Sessions, `state.db` and cron jobs are not copied. |
| `--clone-all` | Copy everything (config, memories, skills, plugins) from the current agent. Excludes per-agent history: sessions, `state.db`, backups, state-snapshots, checkpoints — and cron jobs, which stay bound to the source agent (a clone that inherited them would fire every job twice). When the source is the default agent, the machine-scoped local-model trees (`models/`, `runtimes/`, `node/`) are also skipped — the same trees `iskra backup` excludes — and so are the host's own `portal-recovery/` and `lost+found/` at the root of `~/.iskra` (Iskra Cloud's recovery snapshots and the volume's `lost+found/`, often unreadable by the agent). |
| `--clone-from <profile>` | Clone config/skills/SOUL from a specific agent instead of the current one. Implies `--clone` unless paired with `--clone-all`. |
| `--no-alias` | Skip wrapper script creation. |
| `--description "<text>"` | One- or two-sentence description of what this agent is good at. Used by the kanban orchestrator to route tasks based on role instead of agent name alone. Skip and add later via `iskra profile describe`. Persisted in `<profile_dir>/profile.yaml`. |
| `--no-skills` | Create an **empty** agent with zero bundled skills enabled. Writes a `.no-bundled-skills` marker into the agent so future `iskra update` runs won't re-seed the bundled set, and refuses to combine with `--clone`, `--clone-from`, or `--clone-all` (which would copy skills in anyway). Useful for narrow orchestrator agents or sandbox agents that should not inherit the full skill catalog. To toggle this on an already-created agent (including the default `~/.iskra`), use `iskra skills opt-out` / `iskra skills opt-in`. |

Creating an agent does **not** make that agent directory the default project/workspace directory for terminal commands. If you want an agent to start in a specific project, set `terminal.cwd` in that agent's `config.yaml`.

**Examples:**

```bash
# Blank profile — needs full setup
iskra profile create mybot

# Clone config only from current profile
iskra profile create work --clone

# Clone everything from current profile
iskra profile create backup --clone-all

# Clone config from a specific profile
iskra profile create work2 --clone-from work

# Clone everything from a specific profile
iskra profile create work2-backup --clone-from work --clone-all
```

## `iskra profile describe`

```bash
iskra profile describe [<name>] [options]
```

Read or set an agent's description. The description is consumed by the kanban orchestrator to route tasks based on what each agent is good at, rather than guessing from the agent name alone. Persisted in `<profile_dir>/profile.yaml` so it survives reboots and is shared with the gateway.

With no flags, prints the current description (or `(no description set for '<name>')` if empty).

| Argument / Option | Description |
|-------------------|-------------|
| `<name>` | Agent to describe. Required unless `--all --auto` is used. |
| `--text "<text>"` | Set the description to this exact text (user-authored). Overwrites any existing description. |
| `--auto` | Auto-generate a 1-2 sentence description via the auxiliary LLM, based on the agent's installed skills, configured model, and name. Configure the model under `auxiliary.profile_describer` in `config.yaml`. Auto-generated descriptions are marked `description_auto: true` so the dashboard can flag them for review. |
| `--overwrite` | With `--auto`, replace user-authored descriptions too (default: skip agents whose description was set explicitly). |
| `--all` | With `--auto`, sweep every agent missing a description. |

**Examples:**

```bash
# Read the current description
iskra profile describe researcher

# Set it explicitly
iskra profile describe researcher --text "Reads source code and writes findings."

# Let the LLM generate one
iskra profile describe researcher --auto

# Fill in descriptions for every profile that doesn't have one
iskra profile describe --all --auto
```

## `iskra profile delete`

```bash
iskra profile delete <name> [options]
```

Deletes an agent and removes its shell alias.

| Argument / Option | Description |
|-------------------|-------------|
| `<name>` | Agent to delete. |
| `--yes`, `-y` | Skip confirmation prompt. |

**Example:**

```bash
iskra profile delete mybot
iskra profile delete mybot --yes
```

:::warning
This permanently deletes the agent's entire directory including all config, memories, sessions, and skills. The `default` agent (`~/.iskra`) cannot be deleted — use `iskra uninstall` to remove everything.
:::

## `iskra profile show`

```bash
iskra profile show <name>
```

Displays details about an agent including its home directory, configured model, gateway status, skills count, and configuration file status.

The skills count here (and in `iskra profile list`) is counted on the spot. The Desktop and dashboard agent lists are polled every few seconds, so they show the last known count instead and refresh it in the background — a freshly started backend may briefly show `0` skills for an agent until the first background count lands, and a skill you just installed appears in those lists within about a minute.

This shows the agent's Iskra home directory, not the terminal working directory. Terminal commands start from `terminal.cwd` (or the launch directory on the local backend when `cwd: "."`).

| Argument | Description |
|----------|-------------|
| `<name>` | Agent to inspect. |

**Example:**

```bash
$ iskra profile show work
Profile: work
Path:    ~/.iskra/profiles/work
Model:   anthropic/claude-sonnet-4 (anthropic)
Gateway: stopped
Skills:  12
.env:    exists
SOUL.md: exists
Alias:   ~/.local/bin/work
```

## `iskra profile alias`

```bash
iskra profile alias <name> [options]
```

Regenerates the shell alias script at `~/.local/bin/<name>` (`<name>.bat` on Windows). Useful if the alias was accidentally deleted or if you need to update it after moving your Iskra installation.

| Argument / Option | Description |
|-------------------|-------------|
| `<name>` | Agent to create/update the alias for. |
| `--remove` | Remove the wrapper script instead of creating it. Also removes an orphan alias whose agent was deleted: pass the alias name (`iskra doctor` lists them). |
| `--name <alias>` | Custom alias name (default: agent name). |

**Example:**

```bash
iskra profile alias work
# Creates/updates ~/.local/bin/work

iskra profile alias work --name mywork
# Creates ~/.local/bin/mywork

iskra profile alias work --remove
# Removes the wrapper script
```

## `iskra profile rename`

```bash
iskra profile rename <old-name> <new-name>
```

Renames an agent. Updates the directory and shell alias. A gateway service installed under the
old name (`iskra -p <old-name> gateway install`) is removed, whether or not the gateway is
running, because it would start the old name at the next login; reinstall it with
`iskra -p <new-name> gateway install`. Inside the Docker image the s6 gateway slot moves to the
new name.

| Argument | Description |
|----------|-------------|
| `<old-name>` | Current agent name. |
| `<new-name>` | New agent name. |

**Example:**

```bash
iskra profile rename mybot assistant
# ~/.iskra/profiles/mybot → ~/.iskra/profiles/assistant
# ~/.local/bin/mybot → ~/.local/bin/assistant
```

The rename also migrates the agent's persisted session/routing identity — session keys
(`agent:<old>:*`), `sessions.profile_name`, heartbeats, and routing/delivery rows — to the new
name. A live multiplexed gateway owns that migration (it holds the routing index in memory), so
when it is running the CLI delegates to it. Checkpoint (`/rollback`) history of workspaces that
live inside the agent directory is rekeyed to their new path as well, so it stays reachable
after the rename; `iskra profile migrate-identity` retries that step too if it was reported as
failed.

## `iskra profile migrate-identity`

```bash
iskra profile migrate-identity <old-name> <new-name>
```

Retries the identity migration of a rename that already completed. Run it if `iskra profile
rename` warned that the live gateway could not migrate session identity: restart the gateway
(it reloads the routing index from the database, so the migration lands), or stop it — with no
gateway holding the store the command performs the durable rewrite itself.

The migration is driven by the rows that still name `<old>`, so `profiles/<old>` does not have
to exist; only `<new>` is checked. Idempotent — re-running a completed migration succeeds with
nothing left to rekey. Exits non-zero when a live gateway refuses the migration, when a
database rejects the rewrite (a routing collision, a lock, or one of the two databases failing
while the other succeeds), naming the database and error.

**Example:**

```bash
iskra profile rename mybot assistant
# ⚠ Profile was renamed, but the live gateway could not migrate session identity (…).
#   Restart the gateway, then run:
#     iskra profile migrate-identity mybot assistant

iskra profile migrate-identity mybot assistant
# ✓ Session/routing identity migrated: mybot → assistant
```

## `iskra profile purge-identity`

```bash
iskra profile purge-identity <name>
```

Retries the identity purge of a delete that already completed. Run it if `iskra profile delete`
reported that its session/routing identity settlement is still pending: restart the gateway (it
reloads the routing index from the database, so the purge lands), or stop it — with no gateway
holding the store the command performs the durable delete itself.

The purge keys off `<name>` alone, so the agent directory does not have to exist — but an agent
that is live again under that name is refused: identity is settled by name, so purging it would take
the new agent's routing with it. Routing keys (`agent:<name>:*`), heartbeat rows and the agent's
Telegram topic bindings/mode rows are deleted; `delivery_obligations` rows are marked `abandoned`
rather than dropped, so pending delivery state is not lost silently. Session rows are not deleted by
the purge itself — it settles identity, not history; whether a conversation record outlives a delete
is decided by `iskra profile delete`, which removes the agent's own `profiles/<name>/`, its
`state.db` included. Idempotent — re-running a completed purge succeeds with nothing left to purge.
Exits non-zero when the name is a live agent again, when a live gateway refuses the purge, or when
a database rejects the delete (a lock, or a partial failure).

**Example:**

```bash
iskra profile delete mybot
# ⚠ Profile was deleted, but the live gateway could not purge its session identity (…).
#   Restart the gateway, then run:
#     iskra profile purge-identity mybot

iskra profile purge-identity mybot
# ✓ Session/routing identity purged: mybot
```

## `iskra profile export`

```bash
iskra profile export <name> [options]
```

Exports an agent as a compressed tar.gz archive — a portable snapshot you can back up, move to another machine, or hand to someone else. `auth.json`, `.env` and the other credential stores are always excluded; see [what an export file contains](../user-guide/profile-distributions.md#what-an-export-file-contains).

Also available in chat as [`/export`](./slash-commands.md), and in the desktop app via **⌘K → Export agent…** or an agent square's right-click menu. A desktop export additionally stages `desktop.json` (skin, light/dark mode, custom themes, rail color, window layout) into the archive.

| Argument / Option | Description |
|-------------------|-------------|
| `<name>` | Agent to export. |
| `-o`, `--output <path>` | Output file path (default: `<name>.tar.gz`). |

**Example:**

```bash
iskra profile export work
# Creates work.tar.gz in the current directory

iskra profile export work -o ./work-2026-03-29.tar.gz
```

See [Export and import an agent file](../user-guide/profile-distributions.md#export-and-import-a-profile-file) for exactly what lands in the archive and what to check before sending one to someone else.

## `iskra profile import`

```bash
iskra profile import <archive> [options]
```

Imports an agent from a tar.gz archive, as a new agent. Refuses to overwrite an existing agent, and cannot import as `default` (the built-in root agent) — pass `--name` in either case. A shell wrapper is created when the name doesn't collide with an existing command.

Also available in chat as [`/import`](./slash-commands.md), and in the desktop app via **⌘K → Import agent…** or the import button beside the agent rail's **+**. A desktop import also applies any bundled `desktop.json` overlay (theme, layout) and switches you into the new agent.

| Argument / Option | Description |
|-------------------|-------------|
| `<archive>` | Path to the tar.gz archive to import. |
| `--name <name>` | Name for the imported agent (default: inferred from archive). |

**Example:**

```bash
iskra profile import ./work-2026-03-29.tar.gz
# Infers profile name from the archive

iskra profile import ./work-2026-03-29.tar.gz --name work-restored
```

## Distribution commands

:::tip
**New to distributions?** Start with the [Agent Distributions user guide](../user-guide/profile-distributions.md) — it covers the why, when, and how with full examples. The sections below are a dry CLI reference for when you know what you want.
:::

Distributions turn an agent into a shareable, versioned artifact published
as a **git repository**. A recipient installs the distribution with a single
command and can update it in place later without touching their local
memories, sessions, or credentials.

`auth.json` and `.env` are never part of a distribution — they stay on the
installing user's machine.

The recipient's user data (memories, sessions, auth, their own edits to
`.env`) is always preserved across the initial install and subsequent
updates.

:::info
Two ways to share an agent, and they complement each other. `iskra profile export` / `import` (also `/export` and `/import` in chat) produce a **single file** — no repo, no manifest, and a desktop export carries your theme and layout too. Distribution (`install` / `update` / `info`) publishes an agent as a **git repo** so recipients can pull versioned updates later. Backup and restore is the export file's other job. See [Two ways to share an agent](../user-guide/profile-distributions.md#two-ways-to-share-a-profile).
:::

### `iskra profile install`

```bash
iskra profile install <source> [--name <name>] [--alias] [--force] [--yes]
```

Installs an agent distribution from a git URL or a local directory.

| Option | Description |
|--------|-------------|
| `<source>` | Git URL (`github.com/user/repo`, `https://...`, `git@...`, `ssh://`, `git://`) or a local directory containing `distribution.yaml` at its root. |
| `--name NAME` | Override the agent name from the manifest. |
| `--alias` | Also create a shell wrapper (e.g. `telemetry` → `iskra -p telemetry`). |
| `--force` | Overwrite an existing agent of the same name. User data is still preserved. |
| `-y`, `--yes` | Skip the manifest-preview confirmation prompt. |

The installer shows the manifest, lists required env vars, and warns about
cron jobs before asking for confirmation. Required env vars go into a
`.env.EXAMPLE` file you copy to `.env` and fill in.

**Examples:**

```bash
# Install from a GitHub repo (shorthand)
iskra profile install github.com/kyle/telemetry-distribution --alias

# Install from a full HTTPS git URL
iskra profile install https://github.com/kyle/telemetry-distribution.git

# Install from SSH
iskra profile install git@github.com:kyle/telemetry-distribution.git

# Install from a local directory during development
iskra profile install ./telemetry/
```

### `iskra profile update`

```bash
iskra profile update <name> [--force-config] [--yes]
```

Re-clones the distribution from its recorded source and applies updates.
Distribution-owned files (SOUL.md, mcp.json) are overwritten and the
skills and cron jobs the distribution ships are replaced; skills or cron
jobs you added under `skills/` or `cron/` yourself stay in place. User data
(memories, sessions, auth, .env) is never touched. A symlinked `skills/`,
`cron/` or skill category directory is refused before anything is written — replace the link with a real
directory and re-run.

`config.yaml` is preserved by default to keep your local overrides.
Pass `--force-config` to reset it to the distribution's shipped config.

### `iskra profile info`

```bash
iskra profile info <name>
```

Prints the agent's distribution manifest — name, version, required
Iskra version, author, env var requirements, the source URL/path, and
the `Installed:` timestamp recorded when the distribution was last
`install`-ed or `update`-d. Useful for checking what a shared agent
needs before installing it, and for spotting "this agent was installed
6 months ago and hasn't been updated."

`iskra profile list` also shows the distribution name and version in a
`Distribution` column, and `iskra profile show <name>` / `delete <name>`
surface the source URL so you can tell at a glance which agents came
from a git repo vs. were created locally.

### Private distributions

A private git repository works as a distribution source with no extra
configuration — the install shells out to your normal `git` binary, so
whatever authentication your shell is already set up for (SSH key,
`git credential` helper, GitHub CLI's stored HTTPS credentials) applies
transparently.

```bash
# Uses your SSH key, the same as any other `git clone`
iskra profile install git@github.com:your-org/internal-assistant.git

# Uses your git credential helper
iskra profile install https://github.com/your-org/internal-assistant.git
```

If a clone prompts for credentials interactively in your terminal during
install, that prompt flows through. Set up your auth the way you'd
normally use `git clone` against the same repo first, then install.

### Distribution manifest (`distribution.yaml`)

Every distribution has a `distribution.yaml` at the root of its repository:

```yaml
name: telemetry
version: 0.1.0
description: "Compliance monitoring harness"
iskra_requires: ">=0.12.0"
author: "Your Name"
license: "MIT"
env_requires:
  - name: OPENAI_API_KEY
    description: "OpenAI API key"
    required: true
  - name: GRAPHITI_MCP_URL
    description: "Memory graph URL"
    required: false
    default: "http://127.0.0.1:8000/sse"
distribution_owned:   # optional; defaults to SOUL.md, config.yaml,
                      #   mcp.json, skills/, cron/, distribution.yaml
  - SOUL.md
  - skills/compliance/
  - cron/
```

`iskra_requires` supports `>=`, `<=`, `==`, `!=`, `>`, `<`, or a bare
version (treated as `>=`). Install fails with a clear error if the current
Iskra version doesn't satisfy the spec.

`distribution_owned` is optional. If set, only those paths are updated;
anything else in the agent stays user-owned. A directory of skills, such as
`skills/` or a category like `skills/research/`, is merged per skill: the skills
the distribution ships are replaced, and skills you added there stay. A skill
the author later drops from the distribution is left in place on update, as
with top-level `skills/`. If omitted, the defaults above apply.

### Publishing a distribution

Authoring a distribution is just a git push:

1. In your agent directory, create `distribution.yaml` with at least `name`
   and `version`.
2. Initialize a git repo (or use an existing one) and push to GitHub /
   GitLab / any host Iskra can clone from.
3. Tell recipients to run `iskra profile install <your-repo-url>`.

Use git tags for versioned releases — recipients who clone `HEAD` get your
latest state, and you can always bump `version:` in the manifest.

## `iskra -p` / `iskra --profile`

```bash
iskra -p <name> <command> [options]
iskra --profile <name> <command> [options]
```

Global flag to run any Iskra command under a specific agent without changing the sticky default. This overrides the active agent for the duration of the command.

| Option | Description |
|--------|-------------|
| `-p <name>`, `--profile <name>` | Agent to use for this command. |

**Examples:**

```bash
iskra -p work chat -q "Check the server status"
iskra --profile dev gateway start
iskra -p personal skills list
iskra -p work config edit
```

## `iskra completion`

```bash
iskra completion <shell>
```

Generates shell completion scripts. Includes completions for agent names and agent subcommands.

| Argument | Description |
|----------|-------------|
| `<shell>` | Shell to generate completions for: `bash`, `zsh`, or `fish`. |

**Examples:**

```bash
# Install completions
iskra completion bash >> ~/.bashrc
iskra completion zsh >> ~/.zshrc
iskra completion fish > ~/.config/fish/completions/iskra.fish

# Reload shell
source ~/.bashrc
```

After installation, tab completion works for:
- `iskra profile <TAB>` — subcommands (list, use, create, etc.)
- `iskra profile use <TAB>` — agent names
- `iskra -p <TAB>` — agent names

## See also

- [Agents User Guide](../user-guide/profiles.md)
- [CLI Commands Reference](./cli-commands.md)
- [FAQ — Agents section](./faq.md#profiles)
