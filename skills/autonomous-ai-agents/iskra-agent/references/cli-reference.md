# Iskra CLI Reference

Live sources when anything looks stale: `iskra --help`, `iskra <command> --help`,
https://ockentap.github.io/iskra-agent/docs/reference/cli-commands

### Global Flags

```
iskra [flags] [command]        (no subcommand = interactive chat)

  --version, -V             Show version
  -z, --oneshot PROMPT      One-shot: print ONLY the final response (for scripts/pipes)
  -m MODEL  --provider P    Model/provider override for this invocation
  -t, --toolsets LIST       Comma-separated toolsets for this invocation
  --resume, -r SESSION      Resume session by ID or title
  --continue, -c [NAME]     Resume by name, or most recent session
  --worktree, -w            Isolated git worktree mode (parallel agents)
  --skills, -s SKILL        Preload skills (comma-separate or repeat)
  --profile, -p NAME        Use a named profile
  --yolo                    Skip dangerous command approval
  --tui / --cli             Force the Ink TUI / classic REPL
  --ignore-rules            Skip AGENTS.md/SOUL.md/memory/skill injection
  --safe-mode               Disable ALL customizations (troubleshooting)
  --pass-session-id         Include session ID in system prompt
```

### Chat

```
iskra chat [flags]
  -q, --query TEXT          Single query, non-interactive
  --image PATH              Attach a local image to a single query
  -Q, --quiet               Suppress banner, spinner, tool previews
  --checkpoints             Enable filesystem checkpoints (/rollback)
  --max-turns N             Cap tool-calling iterations
  --source TAG              Session source tag (default: cli)
```
(plus the global flags above)

### Configuration

```
iskra setup [section]      Wizard (model|tts|terminal|gateway|tools|agent)
iskra model                Interactive model/provider picker
iskra fallback [add|remove|list]  Fallback provider chain
iskra config [show|edit|get|set|unset|path|env-path|check|migrate]
iskra login / logout       OAuth sign-in / clear stored auth
iskra doctor [--fix]       Check dependencies and config
iskra status [--full]      Component summary (--full: every section)
```

### Tools & Skills

```
iskra tools [list|enable NAME|disable NAME]   Per-platform toolsets (curses UI with no args)

iskra skills list|browse|search QUERY|inspect ID
iskra skills install ID    Hub identifier OR a direct https://…/SKILL.md URL
iskra skills config        Enable/disable skills per platform
iskra skills check|update|uninstall|publish PATH
iskra skills tap add REPO  Add a GitHub repo as a skill source
iskra bundles              Skill bundles (one /<name> alias loads several skills)
```

### MCP Servers

```
iskra mcp add NAME (--url or --command) | remove | list | test NAME
iskra mcp add NAME --url URL --auth oauth   Remote server with OAuth sign-in
iskra mcp configure NAME             Toggle tool selection
iskra mcp-serve                      Run Iskra as an MCP server (mcp-serve plugin)
```
Details (transport, tool discovery): `references/native-mcp.md`.

### Gateway (Messaging Platforms)

```
iskra gateway run|install|start|stop|restart|status|setup
```

20+ platforms: Telegram, Discord, Slack, WhatsApp (Baileys + Business Cloud API), iMessage (Photon — `iskra photon setup`), Signal, Email, SMS, Matrix, Mattermost, Teams, LINE, SimpleX, ntfy, Google Chat, Home Assistant, DingTalk, Feishu, WeCom, Weixin, API Server, Webhooks. Open WebUI connects via the API Server adapter. Most adapters ship under `plugins/platforms/`.
Docs: https://ockentap.github.io/iskra-agent/docs/user-guide/messaging/

### Sessions

```
iskra sessions list|browse|rename ID TITLE|delete ID|export OUT|prune|stats
```

### Cron / Webhooks

```
iskra cron list|create SCHED|edit ID|pause|resume|run ID|remove|status
    Schedules: '30m', 'every 2h', '0 9 * * *', ISO timestamp
iskra webhook subscribe NAME|list|remove NAME|test NAME
```
Webhook payloads/routes: `references/webhooks.md`.

### Profiles

```
iskra profile list|create NAME (--clone|--clone-all|--clone-from)|use|show|delete
iskra profile rename A B | alias NAME | export NAME | import FILE
iskra profile migrate-identity A B   Retry a completed rename's session/routing identity migration
```

### Credentials & Pools

```
iskra auth                 Interactive credential manager
iskra auth add [PROVIDER]  Add OAuth or API-key credential (nous, openai-codex, qwen-oauth, …)
iskra auth list|remove P IDX|reset PROVIDER|status
```
Multiple credentials per provider form a pool that rotates automatically and skips exhausted keys.

### Other

```
iskra desktop / gui        Native desktop app
iskra dashboard            Web admin panel + embedded chat (--stop / --status)
iskra proxy                OpenAI-compatible local proxy backed by an OAuth provider
iskra portal               Quick setup / sign in via Nous Portal
iskra kanban <verb>        Multi-agent work-queue board
iskra project              Named multi-folder workspaces (see references/projects-and-folders.md)
iskra skin list|use|set    Switch/tweak skins (see references/themes.md)
iskra pets <verb>          Pet mascots (see references/petdex.md)
iskra memory setup|status|off|reset   Memory provider
iskra secrets bitwarden|onepassword   External secret stores
iskra moa                  Mixture-of-Agents slots
iskra hooks / security / backup / import / checkpoints / console
iskra logs [-f] [errors]   View agent/error logs
iskra send                 One-off message through a gateway platform
iskra pairing / plugins / insights / journey / computer-use
iskra acp                  ACP server (IDE integration)
iskra completion bash|zsh|fish
iskra update / uninstall
```

Plugin- and provider-supplied subcommands (e.g. `iskra photon setup`) only appear once their plugin is installed/active. Importing from OpenClaw, Claude Code, Codex CLI or Cursor (`iskra import-agent <agent>`, plus the older `iskra claw migrate|cleanup`) comes from the `agent-importers` plugin; a fresh `iskra setup` that finds one of those agents offers to install it.

### Where to Find Things

| Looking for... | Location |
|---|---|
| Config options | `iskra config edit` · [Configuration docs](https://ockentap.github.io/iskra-agent/docs/user-guide/configuration) |
| Tools / toolsets | `iskra tools list` · [Tools reference](https://ockentap.github.io/iskra-agent/docs/reference/tools-reference) |
| Skills catalog | `iskra skills browse` · [Skills catalog](https://ockentap.github.io/iskra-agent/docs/reference/skills-catalog) |
| Provider setup | `iskra model` · [Providers guide](https://ockentap.github.io/iskra-agent/docs/integrations/providers) |
| Env variables | `iskra config env-path` · [Env vars reference](https://ockentap.github.io/iskra-agent/docs/reference/environment-variables) |
| Gateway logs | `~/.iskra/logs/gateway.log` (or `iskra logs`) |
| Sessions | `iskra sessions browse` (reads state.db) |
