---
name: skill-discovery
description: "Search online skill registries (Hermes-Agent, OpenClaw ClawHub, GitHub) BEFORE creating a new skill locally. Trigger when the user asks for a new capability that might already exist as a published skill, when you lack a skill for a task, or when about to create a new SKILL.md. Returns existing skills to reuse, merge, or install — only writes a fresh skill if the search confirms none exists."
version: 1.0.0
author: Hermes Agent (for Hermes)
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [meta, skills, discovery, search, clawhub, openclaw, hermes-agent, before-create]
    category: system-administration
    related_skills: [hermes-agent, dynamic-memory]
---

# Skill Discovery: Search Before Creating

**Always run this BEFORE writing a new SKILL.md from scratch.** Existing skills are almost always better than a fresh one — they have battle-tested pitfalls, links, and patterns. This skill tells you exactly where to look, in what order, and how to decide "found something good enough to use" vs "no, I really have to write my own."

---

## The trigger

Any time the user asks for a capability where a skill might already exist — or you catch yourself about to write a brand-new SKILL.md — **pause and run this search first.**

Hard triggers:

- User says "I need a skill for X" / "do you have a skill for X" / "write a skill for X"
- About to call `skill_manage(action='create', ...)`
- User explicitly asks "search online skills before making your own"
- You find yourself writing a SKILL.md from scratch when something similar is plausibly published

Soft triggers (worth a quick scan):

- A new task lands that matches the broad shape of any known skill category
- The user references an unfamiliar third-party tool/library that likely has a community skill

---

## The search ladder (run in order, stop when you find a hit)

### 1. Local first — both skills folders

Before going online, exhaust the local copy. Hermes ships skills from two places and you always have both:

```bash
# Active user skills (may include plugin-provided skills)
ls ~/.hermes/skills/

# Built-in skills bundled with the hermes-agent repo
ls ~/.hermes/hermes-agent/skills/

# Optional add-ons shipped but disabled by default
ls ~/.hermes/hermes-agent/optional-skills/
```

Then grep for the capability keyword:

```bash
# Names match
search_files(pattern="KEYWORD", target="files", path="~/.hermes")

# SKILL.md content mentions it
search_files(pattern="KEYWORD", target="content", path="~/.hermes", file_glob="SKILL.md")
```

Use 2-4 synonyms. For "autobiography" try: `autobiograph`, `memoir`, `lifestory`, `life.story`, `biograph`, `personal.narrative`. For "video encoding" try: `ffmpeg`, `video`, `encode`, `transcode`, `av1`, `hevc`.

**If a local skill exists → stop here. Use it.** Don't go online.

### 2. Hermes-Agent upstream on GitHub

The repo may have skills your local checkout doesn't. Tree-walk the repo with `git/trees?recursive=1` (unauthenticated, ~2k entries typical):

```python
import urllib.request, json
url = "https://api.github.com/repos/NousResearch/hermes-agent/git/trees/main?recursive=1"
req = urllib.request.Request(url, headers={"User-Agent": "hermes-agent",
                                          "Accept": "application/vnd.github+json"})
data = json.loads(urllib.request.urlopen(req, timeout=10).read())
paths = [it["path"] for it in data["tree"]]
hits = [p for p in paths if "KEYWORD" in p.lower() and p.endswith("SKILL.md")]
```

Also check `optional-skills/` — those ship disabled by default.

If found: `curl https://raw.githubusercontent.com/NousResearch/hermes-agent/main/<path>` and compare against what you'd write. **If ≥70% overlap → reuse, don't recreate.**

### 3. OpenClaw ClawHub registry (`openclaw/clawhub`)

This is the public skills registry for the OpenClaw agent ecosystem (389k★). Two endpoints:

```python
# Repo tree — published skill folders
url = "https://api.github.com/repos/openclaw/clawhub/git/trees/main?recursive=1"
# (same call shape as above)

# Live registry API (may be down — try anyway)
for q in ["autobiography", "memoir", "life-story"]:
    try:
        urllib.request.urlopen(f"https://clawhub.ai/api/skills?q={q}", timeout=5)
    except Exception as e:
        print(f"  {q}: {e}")
```

If a hit lands in the tree, fetch the SKILL.md and read it.

### 4. Awesome-OpenClaw-Skills (curated index)

`VoltAgent/awesome-openclaw-skills` is the curated 5,400+ skill index — single README, ~130k chars. Grep it directly:

```python
url = "https://raw.githubusercontent.com/VoltAgent/awesome-openclaw-skills/main/README.md"
body = urllib.request.urlopen(url, timeout=15).read().decode()
for kw in ["KEYWORD", "synonym1", "synonym2"]:
    if kw in body.lower():
        # extract surrounding context for the listing
        ...
```

This is the highest-signal external source — each entry has been hand-vetted.

### 5. GitHub web search (DuckDuckGo fallback, unauthenticated)

GitHub code search requires auth. DDG works without:

```python
import urllib.request, re
ddg = "https://duckduckgo.com/html/?q=%22SKILL.md%22+%22KEYWORD%22+site%3Agithub.com"
req = urllib.request.Request(ddg, headers={"User-Agent": "Mozilla/5.0"})
body = urllib.request.urlopen(req, timeout=10).read().decode()
for m in re.finditer(r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', body, re.S):
    print(m.group(1), "::", re.sub(r"<[^>]+>", "", m.group(2)).strip()[:120])
```

### 6. Other ecosystems (worth knowing about)

- **Claude skills** — `https://github.com/anthropics/skills` (Anthropic's published SKILL.md library, also browsable)
- **pi-mono / OpenHands / Aider / Continue** — each has its own skill/agent registry, search via GitHub

Only check these if the first five were empty.

---

## The decision matrix

After the ladder:

| Situation | Action |
|---|---|
| Local skill exists | Use it. Link to it. Done. |
| Upstream Hermes skill matches ≥70% | Copy/symlink it locally, adapt voice + examples |
| OpenClaw / awesome-openclaw match | Fetch, evaluate, port to Hermes format (frontmatter + tool names) |
| Partial match in any source | Cite it as inspiration in your new skill's "Related skills" section, but still create yours if the gap is real |
| Zero matches across all 6 layers | Now (and only now) is creating your own justified. Document the search in your new SKILL.md "Why this skill exists" section |

---

## Provenance you must record

Whenever you create a skill after a search, **append a comment block at the top of the new SKILL.md** (right after the YAML frontmatter) recording the search:

```markdown
<!--
Search provenance (YYYY-MM-DD):
- ~/.hermes/skills/ — no hit
- ~/.hermes/hermes-agent/skills/ — no hit
- ~/.hermes/hermes-agent/optional-skills/ — no hit
- github.com/NousResearch/hermes-agent — no hit (tree API)
- github.com/openclaw/clawhub — no hit (tree API)
- github.com/VoltAgent/awesome-openclaw-skills — no hit (README grep)
- github.com/anthropics/skills — no hit
- DDG web search — no hit
Decision: created locally because no published skill covers this capability.
-->
```

This makes "did we check?" auditable later.

---

## Reference paths — live as of 2026-09-10

Keep these handy in this skill so you don't re-discover them:

| Source | URL | Auth? | Notes |
|---|---|---|---|
| Hermes-Agent repo tree | `https://api.github.com/repos/NousResearch/hermes-agent/git/trees/main?recursive=1` | No | Bundled skills + optional-skills/ |
| Hermes-Agent raw file | `https://raw.githubusercontent.com/NousResearch/hermes-agent/main/<path>` | No | Fetch a specific SKILL.md |
| OpenClaw ClawHub repo tree | `https://api.github.com/repos/openclaw/clawhub/git/trees/main?recursive=1` | No | Internal + published skills |
| OpenClaw ClawHub live API | `https://clawhub.ai/api/skills?q=<query>` | No | Best-effort, often 404 |
| Awesome-OpenClaw-Skills | `https://raw.githubusercontent.com/VoltAgent/awesome-openclaw-skills/main/README.md` | No | 134k curated README |
| Anthropic skills | `https://github.com/anthropics/skills` (browse) / `https://api.github.com/repos/anthropics/skills/git/trees/main?recursive=1` | No | Smaller, but high quality |
| DDG web search | `https://duckduckgo.com/html/?q=<query>+site%3Agithub.com` | No | Use User-Agent: Mozilla/5.0 |

Local paths:

| Path | What lives there |
|---|---|
| `~/.hermes/skills/` | Active user skills (loaded every session) |
| `~/.hermes/hermes-agent/skills/` | Hermes-Agent bundled built-ins |
| `~/.hermes/hermes-agent/optional-skills/` | Hermes-Agent optional add-ons (disabled by default) |
| `~/.hermes/skills/autobiography/` | The autobiography skill (created 2026-09-10, see provenance) |

---

## Worked example (autobiography skill, 2026-09-10)

User: *"I want to write an autobiography so you have a skill for that"*

I wrote the skill first, then the user asked me to verify it wasn't already published. Search ladder:

1. `~/.hermes/skills/` — no hit (autobiograph/memoir/life.story/biograph all 0)
2. `~/.hermes/hermes-agent/skills/` — no hit
3. `~/.hermes/hermes-agent/optional-skills/` — no hit
4. NousResearch/hermes-agent GitHub tree — not queried (only local). **Gap: should have been checked before create.**
5. openclaw/clawhub tree — 62 SKILL.md files, no match
6. VoltAgent/awesome-openclaw-skills README (134k chars) — 0 keyword hits
7. clawhub.ai live API — 404s
8. DDG web search — 0 hits

**Verdict:** No published skill exists. The local skill is justified — but the next time the user asks, **start with the local check, then the GitHub tree, then the rest of the ladder, and only then create.** The "Provenance" block is the paper trail.

---

## What "no" looks like — when you should NOT search

Don't run this ladder for trivial capability that any LLM has natively:

- "Write me a poem"
- "Translate this to Swedish"
- "Summarize this article"

Do run it when the task involves a specific tool, file format, workflow, or ecosystem where community patterns matter:

- Anything that wraps a CLI tool (ffmpeg, gh, kubectl, etc.)
- Anything that integrates with a SaaS API (Notion, Linear, Airtable, FK web portal)
- Anything that's a workflow not a one-shot (autobiography, code review, daily digest)
- Anything the user has previously asked about twice

---

## Maintenance

When you find a new useful skill source, **patch this skill** with the new path. When a source goes 404 (like clawhub.ai often does), note it. When a source requires auth, mark it.
