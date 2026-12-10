# Iskra — fork notes

Iskra is an independently maintained agent platform by Ockentap. It is source-available under the
PolyForm Noncommercial License 1.0.0 (`LICENSE`): free for individuals and noncommercial use,
commercial use requires a license. Upstream MIT copyright is retained verbatim in `LICENSE-MIT`;
the project lives at `ockentap/iskra-agent`.

## What this fork changes

Two layers, both reversible through `scripts/iskra_shape.py` so upstream merges
stay cheap (`scripts/iskra_rebrand.py` is the source of truth for the wording
changes):

- **Surface + identifiers** — the product name, CLI (`iskra`, `iskra-agent`,
  `iskra-acp`), data directory `~/.iskra`, modules (`iskra_cli/`,
  `iskra_constants.py`, `iskra_state_*`) and public classes (`IskraCLI`,
  `IskraPlugin`, …), and `ISKRA_*` environment variables. Every renamed
  identifier keeps a compatibility alias (`HermesCLI = IskraCLI`, `HERMES_*` →
  `ISKRA_*` fallback) so existing skills,
  plugins and scripts keep working.
- **Wire-compatible, Iskra-first** — the gateway emits both `X-Iskra-*` and the
  pre-rename `X-Hermes-*` headers, reads either (Iskra wins on conflict), opens
  `iskra_state.db` after migrating a legacy `hermes_state.db`, installs under
  `/opt/iskra` while keeping `/opt/hermes` as an image symlink, and installs
  `iskra-gateway*` units with `hermes-gateway*` aliases. The
  `hermes-gateway-v1` WebSocket protocol and third-party plugin ids are untouched
  because they are peer-version contracts.
- **Untouched on purpose** — anything with a wire contract that a peer must
  speak verbatim: the `hermes-gateway-v1` protocol (and ticket subprotocol),
  third-party plugin ids, and the upstream MIT notices.

| Area | Change |
|------|--------|
| Distribution | `pyproject.toml`: `name = "iskra-agent"`, extras self-references updated |
| CLI entry points | `iskra`, `iskra-agent`, `iskra-acp` (was `hermes`, `hermes-agent`, `hermes-acp`) |
| Launcher | `./iskra` at repo root |
| Agent identity | `agent/prompt_builder.py`: "You are Iskra." |
| Version banner | `iskra_cli/banner.py`, `agent/legacy_cli.py`, `iskra_cli/status.py` |
| Data directory | default `~/.iskra` (was `~/.hermes`), `iskra_constants.py` |
| Gateway header | WhatsApp default reply prefix → `☤ *Iskra*` |
| HTTP headers | `X-Iskra-*` canonical, `X-Hermes-*` dual-sent; readers prefer Iskra |
| State database | `iskra_state.db` compatibility name; legacy `hermes_state.db` migrated atomically at startup |
| Container root | `/opt/iskra`, with `/opt/hermes` kept as an image symlink |
| Service units | `iskra-gateway*`, with `hermes-gateway*` alias units installed |
| Copy | Backticked and bare `hermes <cmd>` hints → `iskra`, across code, root modules and tests (~3,900) |
| Locales | `locales/*.yaml`: product name → Iskra, `~/.hermes` → `~/.iskra`, 33 files / ~6,200 strings |
| Updater | `OFFICIAL_REPOSITORY` / `OFFICIAL_REPO_URL(S)` → `ockentap/iskra-agent`; no-release 404 stays quiet |
| Installer | `scripts/install.sh`: repo URL and install dir defaults |
| Docs links | every upstream documentation URL → `ockentap.github.io/iskra-agent` |
| Website | Docusaurus rebrand + spark art + animated landing, published to GitHub Pages |

Upstream hostnames are never token-swapped. The fork's own site and release origin is
`https://ockentap.github.io/iskra-agent/` (the object-store public base unless
`CLOUDFLARE_R2_PUBLIC_URL` overrides it); `hermes-assets.nousresearch.com/upstream/sha256/`
stays on upstream because it is a content-addressed mirror of third-party downloads, not
fork content. `scripts/iskra_rebrand.py --check` fails if a mangled `iskra*` hostname under
`nousresearch.com`, or the bare-domain lookalike, ever appears again.

`_UPSTREAM_ADD_CMD` is intentionally left pointing at the original upstream repository:
`origin` is this project, `upstream` stays the original for merges.

## Compatibility notes

- `ISKRA_HOME` still overrides the data directory. Set `ISKRA_HOME=~/.hermes`
  to share an existing Hermes installation's config, sessions and skills.
- A pre-rename profile's `hermes_state.db` (with its `-wal`/`-shm`/`-journal`
  sidecars) is renamed to `iskra_state.db` on first open; a live holder defers
  the move, and an interrupted migration finishes from its journal. The neutral
  `state.db` store wins whenever it already exists.
- `X-Iskra-*` is the canonical header spelling; every response also carries the
  pre-rename `X-Hermes-*` spelling, and requests may use either.
- The image installs under `/opt/iskra` and creates `/opt/hermes -> /opt/iskra`
  so old volume declarations and operator scripts keep resolving. A bind mount
  that owns `/opt/hermes` shadows the alias.
- `iskra-gateway*` is the installed unit name; a `hermes-gateway*` symlink
  alias is installed beside it, and update-pause, journal hints, health checks
  and fleet restarts match either prefix.
- `HERMES_*` environment variables are still honoured as a fallback for `ISKRA_*`.

## Website / GitHub Pages

The docs site is rebranded and published to GitHub Pages at
**https://ockentap.github.io/iskra-agent/** (project Pages, source = GitHub Actions,
deployed by `.github/workflows/pages.yml` on pushes to `iskra-agent`).

- `website/docusaurus.config.ts`: title/tagline → Iskra, `url`/`baseUrl` →
  `ockentap.github.io/iskra-agent/`, org/project → `ockentap/iskra-agent`, docs under
  `/docs/`, English-only, local search (`@easyops-cn/docusaurus-search-local`) in place
  of the upstream Algolia index.
- New spark brand art in `website/static/img/` (logo, favicon, OG banner, apple icon)
  and an animated landing page at `website/src/pages/index.tsx`.
- Installers are hosted on Pages: `/install.sh` and `/install.ps1`.
- Every `hermes-agent.nousresearch.com` documentation link across the repo now points
  at the Iskra site (docs, installers, model catalog, llms.txt).

## Divergence carried over from the upstream install

These are not rebrand — they are local upstream features this project must keep. They
live as ordinary commits on top of the upstream merge (exported in the upstream
install as `patches/0001–0004`), so `iskra_update.py` replays them like any
other local commit:

| Feature | Files |
|---|---|
| `skills.index_file` / `index_file_by_platform` routing table in the `## Skills` slot | `agent/prompt_builder.py`, `agent/system_prompt.py`, `iskra_cli/config_defaults.py` |
| Runtime footer `plan_usage` (provider subscription window) | `gateway/runtime_footer.py`, `gateway/provider_usage.py`, `gateway/run_turn_persistence.py`, `tests/gateway/test_runtime_footer.py` |
| `gateway.message_timestamps` format/position options (epoch, suffix, bracket) | `gateway/message_timestamps.py`, `gateway/run.py`, `gateway/run_turn_prepare.py`, `gateway/run_turn_runner.py`, `iskra_cli/config_defaults.py` |
| Low-token timestamp styles (`short`/`date`/`iso`/`epoch_bracket`) | `gateway/message_timestamps.py`, `iskra_cli/config_defaults.py` |

Behavioural proof after a merge: `python scripts/verify_iskra_divergences.py`
(reads a temp `ISKRA_HOME`, does not touch the live profile).

## Not done yet (deliberately out of scope for the base pass)

- The community **plugin catalog** pages (`website/plugins/plugin-catalog-pages`,
  ~2,100 upstream plugins → ~3,700 static pages) are disabled: they OOM the build and
  are upstream, not Iskra, content. The Skills hub (Iskra's bundled skills) is kept.
- `ui-tui` npm package name (`iskra-tui`), `apps/desktop` bundle identifiers,
  Windows/macOS code signing.
- 56 GitHub Actions workflows — most need Nous infrastructure, release channels,
  notarization and signing secrets that do not transfer to a fork.
- Bundled `skills/`, `optional-skills/`, `plugin-catalog/` still describe the upstream
  commands in their prose. Cosmetic; the commands themselves are aliased by the
  entry points only if you also install the `iskra` shim.
- `.github/`, `Dockerfile`, `docker-compose.yml`, `flake.nix` image/tag names.

## Install (from this repo)

```bash
git clone https://github.com/ockentap/iskra-agent.git ~/.iskra/iskra-agent
cd ~/.iskra/iskra-agent
uv sync --python 3.14
uv run iskra --version        # or: .venv/bin/iskra
```

## Updating from upstream

```bash
python scripts/iskra_update.py --dry-run   # how far behind
python scripts/iskra_update.py             # fetch, merge, reapply rebrand, commit
uv lock && uv sync --python 3.14
```

`scripts/iskra_rebrand.py` is the source of truth for the rename: every change
is a rule, `--check` reports drift and exits non-zero, `--apply` rewrites only
what upstream put back. The update script resolves conflicts inside the
rebrand-owned trees in favour of upstream and then re-applies, because nothing
hand-written lives there. Conflicts anywhere else abort the merge for a human.

The first merge from upstream (6,935 commits, v0.23.0 → 2026-11) needed zero
conflict resolution: 24/24 rules survived untouched.

Conflicts should be limited to the table above; that is the cost of keeping the
internal names untouched.
