<p align="center">
  <img src="assets/hermes-banner.png" alt="Hermes" width="100%">
</p>

# Hermes ✦

<p align="center">
  <a href="https://ockentap.github.io/hermes-agent/docs/"><img src="https://img.shields.io/badge/Docs-Hermes-FF9E2C?style=for-the-badge" alt="Documentation"></a>
  <a href="https://github.com/ockentap/hermes-agent/blob/hermes-agent/LICENSE"><img src="https://img.shields.io/badge/License-PolyForm%20NC%201.0.0-orange?style=for-the-badge" alt="License: PolyForm Noncommercial 1.0.0"></a>
  <a href="https://github.com/ockentap/hermes-agent"><img src="https://img.shields.io/badge/Repo-ockentap%2Fhermes--agent-E8452A?style=for-the-badge" alt="Repository"></a>
</p>

**A self-improving AI agent that lives on your own infrastructure.** Hermes creates skills from
experience, improves them during use, nudges itself to persist knowledge, searches its own past
conversations, and builds a deepening model of who you are across sessions. Run it on a $5 VPS, a
GPU cluster, or serverless infrastructure that costs nearly nothing when idle. It is not tied to
your laptop — talk to it from Telegram while it works away on its own.

Use any model you want — OpenRouter, OpenAI, Anthropic, a local endpoint, and
[many others](https://ockentap.github.io/hermes-agent/docs/integrations/providers). Switch with
`hermes model` — no code changes, no lock-in.

> Hermes is an independent agent platform by Ockentap. It is free for individuals and noncommercial
> use under the PolyForm Noncommercial license; commercial use requires a license. It keeps a full
> agent engine, a learning loop that turns experience into skills, and memory that survives
> sessions. See [FORK.md](FORK.md) for exactly what this distribution changes.

<table>
<tr><td><b>A real terminal interface</b></td><td>Full TUI with multiline editing, slash-command autocomplete, conversation history, interrupt-and-redirect, and streaming tool output.</td></tr>
<tr><td><b>Lives where you do</b></td><td>Telegram, Discord, Slack, WhatsApp, Signal, and CLI — all from a single gateway process. Voice memo transcription, cross-platform conversation continuity.</td></tr>
<tr><td><b>A closed learning loop</b></td><td>Agent-curated memory with periodic nudges. Autonomous skill creation after complex tasks. Skills self-improve during use. FTS5 session search with LLM summarization for cross-session recall. Compatible with the <a href="https://agentskills.io">agentskills.io</a> open standard.</td></tr>
<tr><td><b>Scheduled automations</b></td><td>Built-in cron scheduler with delivery to any platform, plus self-healing: a failed job is triaged and rectified automatically. Daily reports, nightly backups, weekly audits — in natural language, running unattended.</td></tr>
<tr><td><b>Delegates and parallelizes</b></td><td>Spawn isolated subagents for parallel workstreams. Write Python scripts that call tools via RPC, collapsing multi-step pipelines into zero-context-cost turns.</td></tr>
<tr><td><b>Runs anywhere, not just your laptop</b></td><td>Six built-in terminal backends — local, Docker, SSH, Modal, Daytona, and Vercel Sandbox — plus plugin backends such as Singularity/Apptainer. Daytona and Modal offer serverless persistence: the environment hibernates when idle and wakes on demand.</td></tr>
<tr><td><b>Proactive assistant state</b></td><td>A curated, character-limited goals / todos / reminders list kept in the system prompt and updated autonomously; time-bound reminders become one-off scheduled jobs that message you.</td></tr>
</table>

---

## Quick Install

### Linux, macOS, WSL2

```bash
curl -fsSL https://ockentap.github.io/hermes-agent/install.sh | bash
```

### Windows (native, PowerShell)

```powershell
iex (irm https://ockentap.github.io/hermes-agent/install.ps1)
```

Native Windows runs Hermes without WSL — CLI, gateway, TUI, and tools all work natively. If you'd
rather use WSL2, the Linux/macOS one-liner above works there too.

After installation:

```bash
source ~/.bashrc    # reload shell (or: source ~/.zshrc)
hermes               # start chatting!
```

### From source

```bash
git clone https://github.com/ockentap/hermes-agent.git ~/.hermes/hermes-agent
cd ~/.hermes/hermes-agent
uv sync --python 3.14
uv run hermes --version
```

See [installation methods](https://ockentap.github.io/hermes-agent/docs/getting-started/installation)
for the full set of options.

---

## Getting Started

```bash
hermes              # Interactive CLI — start a conversation
hermes model        # Choose your LLM provider and model
hermes tools        # Configure which tools are enabled
hermes config set   # Set individual config values
hermes config get   # Print individual config values
hermes gateway      # Start the messaging gateway (Telegram, Discord, etc.)
hermes setup        # Run the full setup wizard (configures everything at once)
hermes update       # Update to the latest version
hermes doctor       # Diagnose any issues
```

📖 **[Full documentation →](https://ockentap.github.io/hermes-agent/docs/)**

---

## CLI vs Messaging Quick Reference

Hermes has two entry points: start the terminal UI with `hermes`, or run the gateway and talk to it
from Telegram, Discord, Slack, WhatsApp, Signal, or Email. Once you're in a conversation, many
slash commands are shared across both interfaces.

| Action                         | CLI                          | Messaging platforms                                          |
| ------------------------------ | ---------------------------- | ------------------------------------------------------------ |
| Start chatting                 | `hermes`                      | Run `hermes gateway setup` + `hermes gateway start`, then message the bot |
| Start fresh conversation       | `/new` or `/reset`           | `/new` or `/reset`                                           |
| Change model                   | `/model [provider:model]`    | `/model [provider:model]`                                    |
| Set a personality              | `/personality [name]`        | `/personality [name]`                                        |
| Retry or undo the last turn    | `/retry`, `/undo`            | `/retry`, `/undo`                                            |
| Compress context / check usage | `/compress`, `/usage`        | `/compress`, `/usage`                                        |
| Browse skills                  | `/skills` or `/<skill-name>` | `/<skill-name>`                                              |
| Interrupt current work         | `Ctrl+C` or send a new message | `/stop` or send a new message                              |

For the full command lists, see the [CLI guide](https://ockentap.github.io/hermes-agent/docs/user-guide/cli)
and the [Messaging Gateway guide](https://ockentap.github.io/hermes-agent/docs/user-guide/messaging).

---

## Documentation

All documentation lives at **[ockentap.github.io/hermes-agent/docs](https://ockentap.github.io/hermes-agent/docs/)**:

| Section | What's Covered |
| ------- | -------------- |
| [Quickstart](https://ockentap.github.io/hermes-agent/docs/getting-started/quickstart) | Install → setup → first conversation in 2 minutes |
| [CLI Usage](https://ockentap.github.io/hermes-agent/docs/user-guide/cli) | Commands, keybindings, personalities, sessions |
| [Configuration](https://ockentap.github.io/hermes-agent/docs/user-guide/configuration) | Config file, providers, models, all options |
| [Messaging Gateway](https://ockentap.github.io/hermes-agent/docs/user-guide/messaging) | Telegram, Discord, Slack, WhatsApp, Signal |
| [Security](https://ockentap.github.io/hermes-agent/docs/user-guide/security) | Command approval, DM pairing, container isolation |
| [Tools & Toolsets](https://ockentap.github.io/hermes-agent/docs/user-guide/features/tools) | 40+ tools, toolset system, terminal backends |
| [Skills System](https://ockentap.github.io/hermes-agent/docs/user-guide/features/skills) | Procedural memory, Skills Hub, creating skills |
| [Memory](https://ockentap.github.io/hermes-agent/docs/user-guide/features/memory) | Persistent memory, user profiles, best practices |
| [MCP Integration](https://ockentap.github.io/hermes-agent/docs/user-guide/features/mcp) | Connect any MCP server for extended capabilities |
| [Cron Scheduling](https://ockentap.github.io/hermes-agent/docs/user-guide/features/cron) | Scheduled tasks with platform delivery and self-healing |
| [Architecture](https://ockentap.github.io/hermes-agent/docs/developer-guide/architecture) | Project structure, agent loop, key classes |

---

## The fork

Hermes tracks its upstream engine and re-applies its surface rebrand on every merge. The rename
is rule-driven: `scripts/hermes_rebrand.py --check` reports drift, `--apply` rewrites only what
upstream put back. To update:

```bash
python scripts/hermes_update.py --dry-run   # how far behind
python scripts/hermes_update.py             # fetch, merge, reapply rebrand, commit
```

Internals (`hermes_*` modules, `HERMES_*` env vars, config keys, DB schema) are deliberately kept
so upstream merges stay cheap. See [FORK.md](FORK.md) for the full surface map.

---

## Contributing

Contributions are welcome. See the
[Contributing Guide](https://ockentap.github.io/hermes-agent/docs/developer-guide/contributing) for
development setup, code style, and the PR process, and [CONTRIBUTING.md](CONTRIBUTING.md) for the
test environment and verification commands.

---

## License

Free for individuals and noncommercial use; commercial use requires a license. The terms are the
PolyForm Noncommercial License 1.0.0 — see [LICENSE](LICENSE) and [LICENSING.md](LICENSING.md).

Hermes is built and maintained by Ockentap. It is derived from the Hermes Agent project, whose MIT
copyright and permission notice is retained verbatim in [LICENSE-MIT](LICENSE-MIT), as the MIT
license requires.