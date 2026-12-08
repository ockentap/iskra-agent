# Hermes — fork notes

Hermes is an independently maintained agent platform by Ockentap. It is source-available under the
PolyForm Noncommercial License 1.0.0 (`LICENSE`): free for individuals and noncommercial use,
commercial use requires a license. Upstream MIT copyright is retained verbatim in `LICENSE-MIT`;
the project lives at `ockentap/hermes-agent`.

## What this fork changes

Two layers, both reversible through `scripts/hermes_shape.py` so upstream merges
stay cheap (`scripts/hermes_rebrand.py` is the source of truth for the wording
changes):

- **Surface + identifiers** — the product name, CLI (`hermes`, `hermes-agent`,
  `hermes-acp`), data directory `~/.hermes`, modules (`hermes_cli/`,
  `hermes_constants.py`, `hermes_state_*`) and public classes (`HermesCLI`,
  `HermesPlugin`, …), and `HERMES_*` environment variables. Every renamed
  identifier keeps a compatibility alias (`HermesCLI = HermesCLI`, `HERMES_*` →
  `HERMES_*` fallback) so existing skills,
  plugins and scripts keep working.
- **Untouched on purpose** — anything with a wire or data contract: `X-Hermes-*`
  headers, the `hermes_state.db` filename, the container OS user `hermes` and
  `/opt/hermes`, the systemd/Windows task prefix `hermes-gateway*`, third-party
  plugin ids, and the upstream MIT notices.

| Area | Change |
|------|--------|
| Distribution | `pyproject.toml`: `name = "hermes-agent"`, extras self-references updated |
| CLI entry points | `hermes`, `hermes-agent`, `hermes-acp` (was `hermes`, `hermes-agent`, `hermes-acp`) |
| Launcher | `./hermes` at repo root |
| Agent identity | `agent/prompt_builder.py`: "You are Hermes." |
| Version banner | `hermes_cli/banner.py`, `agent/legacy_cli.py`, `hermes_cli/status.py` |
| Data directory | default `~/.hermes` (was `~/.hermes`), `hermes_constants.py` |
| Gateway header | WhatsApp default reply prefix → `☤ *Hermes*` |
| Copy | Backticked and bare `hermes <cmd>` hints → `hermes`, across code, root modules and tests (~3,900) |
| Locales | `locales/*.yaml`: product name → Hermes, `~/.hermes` → `~/.hermes`, 33 files / ~6,200 strings |
| Updater | `OFFICIAL_REPOSITORY` / `OFFICIAL_REPO_URL(S)` → `ockentap/hermes-agent`; no-release 404 stays quiet |
| Installer | `scripts/install.sh`: repo URL and install dir defaults |
| Docs links | every upstream documentation URL → `ockentap.github.io/hermes-agent` |
| Website | Docusaurus rebrand + spark art + animated landing, published to GitHub Pages |

`_UPSTREAM_ADD_CMD` is intentionally left pointing at the original upstream repository:
`origin` is this project, `upstream` stays the original for merges.

## Compatibility notes

- `HERMES_HOME` still overrides the data directory. Set `HERMES_HOME=~/.hermes`
  to share an existing installation's config, sessions and skills.
- The systemd unit and Windows task names remain `hermes-gateway*`. Renaming them
  means touching the update-pause, journal and health-check paths that match on
  that prefix; deferred on purpose so an Hermes gateway can coexist with an upstream
  one during migration.
- `HERMES_*` environment variables are still honoured as a fallback for `HERMES_*`.

## Website / GitHub Pages

The docs site is rebranded and published to GitHub Pages at
**https://ockentap.github.io/hermes-agent/** (project Pages, source = GitHub Actions,
deployed by `.github/workflows/pages.yml` on pushes to `hermes-agent`).

- `website/docusaurus.config.ts`: title/tagline → Hermes, `url`/`baseUrl` →
  `ockentap.github.io/hermes-agent/`, org/project → `ockentap/hermes-agent`, docs under
  `/docs/`, English-only, local search (`@easyops-cn/docusaurus-search-local`) in place
  of the upstream Algolia index.
- New spark brand art in `website/static/img/` (logo, favicon, OG banner, apple icon)
  and an animated landing page at `website/src/pages/index.tsx`.
- Installers are hosted on Pages: `/install.sh` and `/install.ps1`.
- Every `hermes-agent.nousresearch.com` documentation link across the repo now points
  at the Hermes site (docs, installers, model catalog, llms.txt).

## Divergence carried over from the upstream install

These are not rebrand — they are local upstream features this project must keep. They
live as ordinary commits on top of the upstream merge (exported in the upstream
install as `patches/0001–0004`), so `hermes_update.py` replays them like any
other local commit:

| Feature | Files |
|---|---|
| `skills.index_file` / `index_file_by_platform` routing table in the `## Skills` slot | `agent/prompt_builder.py`, `agent/system_prompt.py`, `hermes_cli/config_defaults.py` |
| Runtime footer `plan_usage` (provider subscription window) | `gateway/runtime_footer.py`, `gateway/provider_usage.py`, `gateway/run_turn_persistence.py`, `tests/gateway/test_runtime_footer.py` |
| `gateway.message_timestamps` format/position options (epoch, suffix, bracket) | `gateway/message_timestamps.py`, `gateway/run.py`, `gateway/run_turn_prepare.py`, `gateway/run_turn_runner.py`, `hermes_cli/config_defaults.py` |
| Low-token timestamp styles (`short`/`date`/`iso`/`epoch_bracket`) | `gateway/message_timestamps.py`, `hermes_cli/config_defaults.py` |

Behavioural proof after a merge: `python scripts/verify_hermes_divergences.py`
(reads a temp `HERMES_HOME`, does not touch the live profile).

## Not done yet (deliberately out of scope for the base pass)

- The community **plugin catalog** pages (`website/plugins/plugin-catalog-pages`,
  ~2,100 upstream plugins → ~3,700 static pages) are disabled: they OOM the build and
  are upstream, not Hermes, content. The Skills hub (Hermes's bundled skills) is kept.
- `ui-tui` npm package name (`hermes-tui`), `apps/desktop` bundle identifiers,
  Windows/macOS code signing.
- 56 GitHub Actions workflows — most need Nous infrastructure, release channels,
  notarization and signing secrets that do not transfer to a fork.
- Bundled `skills/`, `optional-skills/`, `plugin-catalog/` still describe the upstream
  commands in their prose. Cosmetic; the commands themselves are aliased by the
  entry points only if you also install the `hermes` shim.
- `.github/`, `Dockerfile`, `docker-compose.yml`, `flake.nix` image/tag names.

## Install (from this repo)

```bash
git clone https://github.com/ockentap/hermes-agent.git ~/.hermes/hermes-agent
cd ~/.hermes/hermes-agent
uv sync --python 3.14
uv run hermes --version        # or: .venv/bin/hermes
```

## Updating from upstream

```bash
python scripts/hermes_update.py --dry-run   # how far behind
python scripts/hermes_update.py             # fetch, merge, reapply rebrand, commit
uv lock && uv sync --python 3.14
```

`scripts/hermes_rebrand.py` is the source of truth for the rename: every change
is a rule, `--check` reports drift and exits non-zero, `--apply` rewrites only
what upstream put back. The update script resolves conflicts inside the
rebrand-owned trees in favour of upstream and then re-applies, because nothing
hand-written lives there. Conflicts anywhere else abort the merge for a human.

The first merge from upstream (6,935 commits, v0.23.0 → 2026-11) needed zero
conflict resolution: 24/24 rules survived untouched.

Conflicts should be limited to the table above; that is the cost of keeping the
internal names untouched.
