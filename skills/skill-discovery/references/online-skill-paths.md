# Online skill registries — quick reference

Path dump for the skill-discovery skill. These are the URLs we check, in priority order, before creating any new SKILL.md from scratch.

## 1. Local (always check first)

```bash
# Active user skills
ls ~/.hermes/skills/

# Hermes-Agent bundled built-ins
ls ~/.hermes/hermes-agent/skills/

# Optional add-ons (disabled by default)
ls ~/.hermes/hermes-agent/optional-skills/
```

```bash
# Find by name
search_files(pattern="KEYWORD", target="files", path="~/.hermes")

# Find by content inside SKILL.md
search_files(pattern="KEYWORD", target="content", path="~/.hermes", file_glob="SKILL.md")
```

## 2. Hermes-Agent upstream (NousResearch)

| Purpose | URL |
|---|---|
| Full repo tree (recursive) | `https://api.github.com/repos/NousResearch/hermes-agent/git/trees/main?recursive=1` |
| Raw SKILL.md | `https://raw.githubusercontent.com/NousResearch/hermes-agent/main/<path>` |
| Web browse | `https://github.com/NousResearch/hermes-agent/tree/main/skills` |
| Optional skills | `https://github.com/NousResearch/hermes-agent/tree/main/optional-skills` |

API note: unauthed tree endpoint returns up to ~100k entries truncated; if `truncated: true`, paginate with `?recursive=1&page=2` (not currently supported — use raw GitHub search as fallback).

Headers required for GitHub API:
```
User-Agent: hermes-agent
Accept: application/vnd.github+json
```

## 3. OpenClaw ClawHub

| Purpose | URL |
|---|---|
| Repo tree | `https://api.github.com/repos/openclaw/clawhub/git/trees/main?recursive=1` |
| Raw file | `https://raw.githubusercontent.com/openclaw/clawhub/main/<path>` |
| Live API (often 404) | `https://clawhub.ai/api/skills?q=<query>` |
| Web browse | `https://github.com/openclaw/clawhub` |

OpenClaw is the "lobster" agent ecosystem (openclaw/openclaw 389k★, clawhub registry).

## 4. Awesome-OpenClaw-Skills (VoltAgent curated index)

| Purpose | URL |
|---|---|
| Full README | `https://raw.githubusercontent.com/VoltAgent/awesome-openclaw-skills/main/README.md` |
| Web browse | `https://github.com/VoltAgent/awesome-openclaw-skills` |

~134k chars, 5,400+ skills indexed. Grep-friendly.

## 5. Anthropic skills

| Purpose | URL |
|---|---|
| Repo tree | `https://api.github.com/repos/anthropics/skills/git/trees/main?recursive=1` |
| Web browse | `https://github.com/anthropics/skills` |

Smaller but high-quality curated library.

## 6. DDG web search (last resort)

```python
ddg = "https://duckduckgo.com/html/?q=%22SKILL.md%22+%22KEYWORD%22+site%3Agithub.com"
req = urllib.request.Request(ddg, headers={"User-Agent": "Mozilla/5.0"})
```

Pattern: `<a class="result__a" href="...">title</a>` — extract with regex.

---

## Auth notes

| Source | Auth required? | Rate limit? |
|---|---|---|
| Hermes-Agent GitHub API | No | 60/hr unauthed |
| Hermes-Agent raw.githubusercontent | No | Generous |
| OpenClaw clawhub repo | No | 60/hr unauthed |
| OpenClaw clawhub.ai API | No | Unclear (often 404) |
| VoltAgent awesome-openclaw-skills | No | Generous |
| Anthropic skills | No | 60/hr unauthed |
| DDG | No | Soft limit; rotate UA if blocked |
| **GitHub code search (`/search/code`)** | **YES (401 without token)** | N/A |

---

## Last verified

2026-09-10 by Hermes Agent for Hermes. All endpoints above confirmed live and returning expected responses for the autobiography search (which returned 0 hits across all 6 layers).
