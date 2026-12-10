#!/usr/bin/env python3
"""Reapply the Iskra rebrand on top of a freshly merged upstream Hermes tree.

The fork's identifier rename is merge-safe through ``iskra_shape.py``: this
script is the record of every wording change, and the shape pass reverses it
before a merge.  The four compatibility surfaces (``X-Iskra-*``/``X-Hermes-*``
headers, the ``iskra_state.db``/``hermes_state.db`` filenames, the
``/opt/iskra``/``/opt/hermes`` container roots, and the
``iskra-gateway*``/``hermes-gateway*`` unit prefixes) are renamed Iskra-first
with dual-send, migration or alias shims; the legacy spellings live in a small,
known set of lines tagged ``shape:keep-legacy``.  This script is the single
source of truth for the new-name half of each surface.

    python scripts/iskra_rebrand.py --check    # report only, exit 1 on drift
    python scripts/iskra_rebrand.py --apply    # rewrite what needs rewriting

Each rule is one of two shapes:

* literal  -- ``old`` must appear (then it is rewritten) or ``new`` must
              already be there (nothing to do).
* regex    -- searched across a glob; same idempotency contract.

When neither the upstream text nor the rebranded text is present, the rule is
reported as DRIFT: upstream changed that line and a human has to decide what
the rebranded version should say.  ``--apply`` never guesses.

Hostnames sit outside that model: the fork owns one public origin
(``https://ockentap.github.io/iskra-agent/``), and the old token swap's
spellings of real upstream hosts — ``iskraagent.com``,
``iskra-*.nousresearch.com`` — resolve nowhere.  ``FORBIDDEN_PATTERNS`` fails
the run when one of them appears anywhere in the tree; the matching freeze
entries in ``iskra_shape.py`` stop the token pass from minting them again.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

OK = "ok"
APPLIED = "applied"
DRIFT = "drift"


@dataclass
class Rule:
    path: str
    old: str
    new: str
    count: int = 1                 # literal: expected occurrences; 0 = any
    name: str = ""

    def label(self) -> str:
        return self.name or f"{self.path}: {self.old[:48]!r}"


@dataclass
class RegexRule:
    glob: str
    pattern: str
    replacement: str
    name: str = ""
    found: int = 0

    def label(self) -> str:
        return self.name or f"{self.glob}: /{self.pattern}/"


LITERAL_RULES: list[Rule] = [
    # --- packaging -------------------------------------------------------
    Rule("pyproject.toml", 'name = "hermes-agent"', 'name = "iskra-agent"',
         name="pyproject: distribution name"),
    Rule("pyproject.toml",
         'description = "The self-improving AI agent — creates skills from experience, '
         'improves them during use, and runs anywhere"',
         'description = "Iskra — a self-improving AI agent that creates skills from '
         'experience, improves them during use, and runs anywhere"',
         name="pyproject: description"),
    Rule("pyproject.toml",
         'hermes = "iskra_cli.main:main"\nhermes-agent = "agent.legacy_cli:main"\n'
         'hermes-acp = "acp_adapter.entry:main"',
         'iskra = "iskra_cli.main:main"\niskra-agent = "agent.legacy_cli:main"\n'
         'iskra-acp = "acp_adapter.entry:main"',
         name="pyproject: console scripts"),
    Rule("pyproject.toml", '"hermes-agent[', '"iskra-agent[', count=0,
         name="pyproject: extras self-references"),

    # --- agent identity --------------------------------------------------
    Rule("agent/prompt_builder.py",
         '"You are Hermes Agent, built by Nous Research. Be direct:',
         '"You are Iskra. Be direct:',
         name="prompt: agent identity"),

    # --- data directory --------------------------------------------------
    Rule("iskra_constants.py", 'base / ("hermes" + suffix)', 'base / ("iskra" + suffix)',
         name="constants: windows data dir"),
    Rule("iskra_constants.py", 'user_home() / (".hermes" + suffix)',
         'user_home() / (".iskra" + suffix)',
         name="constants: posix data dir"),
    Rule("iskra_constants.py", 'pw_dir) / ".hermes"', 'pw_dir) / ".iskra"',
         name="constants: sudo fallback"),

    # --- banners / version ----------------------------------------------
    Rule("iskra_cli/banner.py", "Hermes Agent v{get_version_info().derived_version}",
         "Iskra v{get_version_info().derived_version}", count=0,
         name="banner: version label"),
    Rule("agent/legacy_cli.py", 'version=f"Hermes Agent v{__version__}',
         'version=f"Iskra v{__version__}',
         name="legacy_cli: --version"),
    Rule("agent/legacy_cli.py", 'prog="hermes-agent"', 'prog="iskra-agent"',
         name="legacy_cli: prog name"),
    Rule("agent/legacy_cli.py", 'description="Legacy single-query Hermes Agent runner.',
         'description="Legacy single-query Iskra runner.',
         name="legacy_cli: description"),
    Rule("iskra_cli/_parser.py",
         'description="Hermes Agent - AI assistant with tool-calling capabilities"',
         'description="Iskra - AI assistant with tool-calling capabilities"',
         name="parser: description"),

    # --- first-run consent offer ----------------------------------------
    # Prose, not commands: no quote precedes `iskra` inside these strings, so
    # the `(["'])hermes(?=\s)` regex rules below never see them.
    Rule("iskra_cli/observability/shared_metrics_consent.py",
         '"Help improve Hermes?"', '"Help improve Iskra?"',
         name="consent: offer title"),
    Rule("iskra_cli/observability/shared_metrics_consent.py",
         '"Change it any time: Hermes setup telemetry"',
         '"Change it any time: iskra setup telemetry"',
         name="consent: change hint"),
    Rule("iskra_cli/observability/shared_metrics_consent.py",
         '"Not answered; Hermes will ask again.',
         '"Not answered; Iskra will ask again.',
         name="consent: unanswered notice"),
    Rule("iskra_cli/cli_agent_setup_mixin.py",
         "label_assistant', agent_name='Hermes'",
         "label_assistant', agent_name='Iskra'",
         name="cli: resume assistant label"),
    Rule("iskra_cli/config.py",
         'f"Hermes stopped because your settings file',
         'f"Iskra stopped because your settings file',
         name="cli: corrupt config notice"),

    # --- TUI brand surface ----------------------------------------------
    Rule("ui-tui/src/theme.ts", "name: 'Hermes Agent',", "name: 'Iskra',",
         name="tui: brand name (banner title + header)"),
    Rule("ui-tui/src/app/slash/commands/core.ts",
         "'update Hermes Agent to the latest version (exits TUI)'",
         "'update Iskra to the latest version (exits TUI)'",
         name="tui: /update help"),
    Rule("gateway/session_local_inventory.py",
         "info.update(version=get_version_info().base_version, release_date=__release_date__)",
         "info.update(version=get_version_info().display_version, release_date=__release_date__)",
         name="tui: banner version (inventory)"),
    Rule("tui_gateway/server.py",
         "info.update(version=get_version_info().base_version, release_date=__release_date__)",
         "info.update(version=get_version_info().display_version, release_date=__release_date__)",
         name="tui: banner version (server)"),

    # --- default agent name (skins, banners, session labels) --------------
    Rule("iskra_cli/skin_engine.py",
         '"Hermes", "☤", "Goodbye! ☤", prompt="❯"',
         '"Iskra", "☤", "Goodbye! ☤", prompt="❯"',
         name="skin: default branding"),
    Rule("iskra_cli/cli_render.py",
         '_skin.get_branding("agent_name", "Hermes Agent") if _skin else "Hermes Agent"',
         '_skin.get_branding("agent_name", "Iskra") if _skin else "Iskra"',
         name="render: tiny banner name"),
    Rule("iskra_cli/cli_render.py", 'tiny_line = "☤ NOUS HERMES"',
         'tiny_line = "☤ ISKRA"', name="render: tiny banner literal"),
    Rule("iskra_cli/cli_tui_mixin.py", 'get_branding("agent_name", "Hermes")',
         'get_branding("agent_name", "Iskra")', name="tui_cli: agent name"),
    Rule("iskra_cli/cli_tui_mixin.py", 'return "Hermes"', 'return "Iskra"',
         name="tui_cli: agent name fallback"),
    Rule("iskra_cli/cli_tui_mixin.py", 'get_branding("agent_name", "Hermes Agent")',
         'get_branding("agent_name", "Iskra")', name="tui_cli: agent name default"),
    Rule("iskra_cli/cli_session_mixin.py", "agent_name='Hermes'", "agent_name='Iskra'",
         name="session: history header name"),
    Rule("iskra_cli/telegram_managed_bot.py", 'DEFAULT_BOT_NAME = "Hermes Agent"',
         'DEFAULT_BOT_NAME = "Iskra"', name="telegram: managed bot name"),
    Rule("iskra_cli/web_routers/messaging.py",
         'bot_name = (body.bot_name or "Hermes Agent").strip() or "Hermes Agent"',
         'bot_name = (body.bot_name or "Iskra").strip() or "Iskra"',
         name="web: telegram onboarding bot name"),
    Rule("iskra_cli/web_server.py", 'FastAPI(title="Hermes Agent"',
         'FastAPI(title="Iskra"', name="web: dashboard title"),
    Rule("tui_gateway/methods_slash.py", '"assistant": "Hermes"',
         '"assistant": "Iskra"', name="tui gateway: assistant label"),

    # --- gateway startup banner ------------------------------------------
    Rule("iskra_cli/gateway.py",
         '│           ☤ Hermes Gateway Starting...                 │',
         '│           ☤ Iskra Gateway Starting...                  │',
         name="gateway: startup box title"),
    Rule("gateway/run.py", 'description="Hermes Gateway - Multi-platform messaging"',
         'description="Iskra Gateway - Multi-platform messaging"',
         name="gateway: argparse description"),
    Rule("gateway/run_startup.py", 'logger.info("Starting Hermes Gateway...")',
         'logger.info("Starting Iskra Gateway...")',
         name="gateway: startup log line"),
    Rule("gateway/run_shutdown.py", 'watchdog.ready("Hermes Gateway running")',
         'watchdog.ready("Iskra Gateway running")',
         name="gateway: watchdog readiness"),

    # --- vendor / attribution strings ------------------------------------
    Rule("iskra_cli/banner.py", 'nous_str = _dim_sep("Nous Research")',
         'nous_str = _dim_sep("Ockentap")', name="banner: model-line vendor"),
    Rule("ui-tui/src/components/branding.tsx", "const TAG_TINY = 'Nous Research'",
         "const TAG_TINY = 'Ockentap'", name="tui: tiny tagline"),
    Rule("ui-tui/src/components/branding.tsx", " · Nous Research</Text>",
         " · Ockentap</Text>", count=2, name="tui: model line vendor"),
    Rule("agent/anthropic_adapter.py", '"X-Title": "Hermes Agent",',
         '"X-Title": "Iskra",', name="http: anthropic-attribution title"),
    Rule("agent/auxiliary_client.py", '    "X-Title": "Hermes Agent",',
         '    "X-Title": "Iskra",', name="http: openrouter title"),
    Rule("agent/auxiliary_client.py",
         '"HTTP-Referer": "https://hermes-agent.nousresearch.com", "X-Title": "Hermes Agent",',
         '"HTTP-Referer": "https://ockentap.github.io/iskra-agent", "X-Title": "Iskra",',
         name="http: vercel gateway title"),
    Rule("tools/mcp/auth/flows.py", '"client_name": cfg.get("client_name", "Hermes Agent"),',
         '"client_name": cfg.get("client_name", "Iskra"),', name="mcp: oauth client name"),
    Rule("agent/acp_client.py",
         '"clientInfo": {"name": "hermes-agent", "title": "Hermes Agent", "version": "0.0.0"},',
         '"clientInfo": {"name": "iskra-agent", "title": "Iskra", "version": "0.0.0"},',
         name="acp: client info"),
    Rule("agent/transports/codex_app_server.py",
         'client_name: str = "hermes", client_title: str = "Hermes Agent",',
         'client_name: str = "iskra", client_title: str = "Iskra",',
         name="codex: client defaults"),
    Rule("agent/transports/codex_app_server_session.py",
         'client_name="hermes", client_title="Hermes Agent"',
         'client_name="iskra", client_title="Iskra"',
         name="codex: session client"),
    Rule("iskra_cli/relay_plugin_migrate.py", '"HERMES_NEMO_RELAY_ATIF_AGENT_NAME", "Hermes Agent"',
         '"ISKRA_NEMO_RELAY_ATIF_AGENT_NAME", "Iskra"',
         name="relay: plugin agent name"),

    # --- gateway ---------------------------------------------------------
    Rule("gateway/platforms/whatsapp_common.py", '☤ *Hermes Agent*', '☤ *Iskra*',
         name="gateway: whatsapp reply prefix"),

    # --- updater ---------------------------------------------------------
    Rule("iskra_cli/source_releases.py", 'OFFICIAL_REPOSITORY = "NousResearch/hermes-agent"',
         'OFFICIAL_REPOSITORY = "ockentap/iskra-agent"',
         name="updater: official repository"),
    Rule("iskra_cli/source_releases.py",
         '    except (OSError, ValueError, subprocess.SubprocessError) as exc:\n'
         '        logger.warning("Could not resolve the stable source release: %s", exc)\n'
         '        raise ValueError(_describe_release_failure(exc)) from exc',
         '    except (OSError, ValueError, subprocess.SubprocessError) as exc:\n'
         '        # A fork with no published releases is not a warning-level event.\n'
         '        if "404" not in str(exc):\n'
         '            logger.warning("Could not resolve the stable source release: %s", exc)\n'
         '        raise ValueError(_describe_release_failure(exc)) from exc',
         name="updater: quiet 404 for fork without releases"),
    Rule("iskra_cli/update_cmd_git.py",
         'OFFICIAL_REPO_URLS = {\n'
         '    "https://github.com/NousResearch/hermes-agent.git",\n'
         '    "git@github.com:NousResearch/hermes-agent.git",\n'
         '    "https://github.com/NousResearch/hermes-agent",\n'
         '    "git@github.com:NousResearch/hermes-agent",\n'
         '}\n'
         'OFFICIAL_REPO_URL = "https://github.com/NousResearch/hermes-agent.git"',
         'OFFICIAL_REPO_URLS = {\n'
         '    "https://github.com/ockentap/iskra-agent.git",\n'
         '    "git@github.com:ockentap/iskra-agent.git",\n'
         '    "https://github.com/ockentap/iskra-agent",\n'
         '    "git@github.com:ockentap/iskra-agent",\n'
         '}\n'
         'OFFICIAL_REPO_URL = "https://github.com/ockentap/iskra-agent.git"',
         name="updater: official repo urls"),

    # --- installer -------------------------------------------------------
    Rule("scripts/install.sh",
         'https://github.com/NousResearch/hermes-agent.git',
         'https://github.com/ockentap/iskra-agent.git',
         name="installer: repo url"),
    Rule("scripts/install.sh", 'ISKRA_HOME="${ISKRA_HOME:-$HOME/.hermes}"',
         'ISKRA_HOME="${ISKRA_HOME:-$HOME/.iskra}"',
         name="installer: home dir"),
    Rule("scripts/install.sh", 'INSTALL_DIR="${INSTALL_DIR:-$ISKRA_HOME/hermes-agent}"',
         'INSTALL_DIR="${INSTALL_DIR:-$ISKRA_HOME/iskra-agent}"',
         name="installer: install dir"),

    # --- public hosts ----------------------------------------------------
    # Dead hosts the token swap used to mint do not exist: Iskra owns no
    # `nousresearch.com` subdomain and no `.com` lookalike.  Every user-facing
    # link points at the fork's GitHub Pages site.  The one upstream host that
    # stays is the content-addressed mirror of third-party downloads
    # (`hermes-assets.nousresearch.com/upstream/sha256/`), which serves the
    # same bytes to either project and is pinned by its own digest.
    Rule("iskra_cli/update_cmd_git.py",
         "https://hermes-agent.nousresearch.com/install.ps1",
         "https://ockentap.github.io/iskra-agent/install.ps1", count=0,
         name="repair: install.ps1 url"),
    Rule("iskra_cli/update_cmd_git.py",
         "https://hermes-agent.nousresearch.com/install.sh",
         "https://ockentap.github.io/iskra-agent/install.sh", count=0,
         name="repair: install.sh url"),
    Rule("iskra_cli/update_channel.py",
         '_DESKTOP_CANARY_DOWNLOADS_URL = "https://hermes-assets.nousresearch.com/releases/canary/index.html"',
         '_DESKTOP_CANARY_DOWNLOADS_URL = "https://ockentap.github.io/iskra-agent/releases/canary/index.html"',
         name="channel: canary downloads url"),
    Rule("iskra_cli/update_channel.py",
         '_DESKTOP_STORE_CANARY_DOCS_URL = "https://hermesagent.com/docs/getting-started/updating#canary-nightly-builds"',
         '_DESKTOP_STORE_CANARY_DOCS_URL = "https://ockentap.github.io/iskra-agent/docs/getting-started/updating#canary-nightly-builds"',
         name="channel: canary docs url"),
    Rule("iskra_cli/update_channel.py",
         '_DESKTOP_STABLE_DOWNLOADS_URL = "https://hermesagent.com/"',
         '_DESKTOP_STABLE_DOWNLOADS_URL = "https://ockentap.github.io/iskra-agent/"',
         name="channel: stable downloads url"),
    Rule("iskra_cli/source_releases.py",
         '_PUBLIC_BASE = "https://hermes-assets.nousresearch.com"',
         '_PUBLIC_BASE = "https://ockentap.github.io/iskra-agent"',
         name="releases: public base"),
    Rule("scripts/releases/r2.py",
         'DEFAULT_PUBLIC_URL = "https://hermes-assets.nousresearch.com"',
         'DEFAULT_PUBLIC_URL = "https://ockentap.github.io/iskra-agent"',
         name="releases: object store public origin"),
    Rule("iskra_cli/dashboard_auth/single_owner.py",
         'DOCS_URL = "https://hermes-agent.nousresearch.com/docs/user-guide/features/web-dashboard#one-owner-per-iskra"',
         'DOCS_URL = "https://ockentap.github.io/iskra-agent/docs/user-guide/features/web-dashboard#one-owner-per-iskra"',
         name="dashboard auth: single-owner docs url"),
    Rule("tools/mcp/auth/flows.py",
         '  See: https://hermes-agent.nousresearch.com/docs/guides/oauth-over-ssh\\n',
         '  See: https://ockentap.github.io/iskra-agent/docs/guides/oauth-over-ssh\\n',
         name="mcp: oauth-over-ssh docs url"),
    Rule("apps/docs/src/lib/urls.ts",
         "export const SITE_URL = 'https://hermesagent.com';",
         "export const SITE_URL = 'https://ockentap.github.io/iskra-agent';",
         name="docs site: canonical origin"),
    Rule("iskra_cli/plugin_catalog.py",
         '_LIVE_CATALOG_HOSTS = frozenset({"ockentap.github.io", "hermes-agent.nousresearch.com", "nousresearch.github.io"})',
         '_LIVE_CATALOG_HOSTS = frozenset({"ockentap.github.io", "nousresearch.github.io"})',
         name="catalog: live-catalog redirect hosts"),

    # --- container layer -------------------------------------------------
    # The image still names its UNIX user `iskra`; only the *binary* it
    # drops to changes, because the fork installs `iskra` entry points.
    Rule("docker/main-wrapper.sh", '    drop hermes\nfi', '    drop iskra\nfi',
         name="docker: default command"),
    Rule("docker/main-wrapper.sh", 'drop hermes "$@"', 'drop iskra "$@"',
         name="docker: passthrough command"),
    Rule("docker/iskra-exec-shim.sh", "REAL=/opt/hermes/.venv/bin/hermes",
         "REAL=/opt/iskra/.venv/bin/iskra",
         name="docker: exec shim binary"),

    # --- Iskra-first wire/data surfaces with Hermes compatibility ----------
    # The rename is observable on these four surfaces; each keeps its old
    # spelling as a dual-send/alias/migration so peers and existing installs
    # keep working.  The rules record the new-name half for an upstream merge.
    Rule("iskra_cli/gateway.py", '_SERVICE_BASE = "hermes-gateway"',
         '_SERVICE_BASE = "iskra-gateway"',
         name="unit: systemd gateway prefix"),
    Rule("gateway/platforms/api_server.py",
         '    "session_continuity_header": "X-Hermes-Session-Id",\n'
         '    "session_key_header": "X-Hermes-Session-Key"}',
         '    "session_continuity_header": "X-Iskra-Session-Id",\n'
         '    "session_key_header": "X-Iskra-Session-Key",\n'
         '    "legacy_session_continuity_header": "X-Hermes-Session-Id",  # shape:keep-legacy\n'
         '    "legacy_session_key_header": "X-Hermes-Session-Key"}  # shape:keep-legacy',
         name="headers: capability advertisement"),
    Rule("iskra_cli/web_server.py", '_SESSION_HEADER_NAME = "X-Hermes-Session-Token"',
         '_SESSION_HEADER_NAME = "X-Iskra-Session-Token"',
         name="headers: dashboard session token"),
    Rule("iskra_cli/gateway_connections_reach.py",
         'SESSION_TOKEN_HEADER = "X-Hermes-Session-Token"',
         'SESSION_TOKEN_HEADER = "X-Iskra-Session-Token"',
         name="headers: saved-connection token"),
    Rule("iskra_cli/gateway_command_errors.py",
         '_JOURNAL_HINT = \'journalctl --user -u hermes-gateway --since "5 min ago"\'',
         '_JOURNAL_HINT = \'journalctl --user -u iskra-gateway -u hermes-gateway --since "5 min ago"\'  # shape:keep-legacy',
         name="journal: hint names both unit prefixes"),
    Rule("iskra_cli/gateway.py",
         '    return str(PROJECT_ROOT) == "/opt/hermes" and (PROJECT_ROOT / "docker" / "entrypoint.sh").is_file()',
         '    root = str(PROJECT_ROOT)\n'
         '    return root in ("/opt/iskra", "/opt/hermes") and (PROJECT_ROOT / "docker" / "entrypoint.sh").is_file()  # shape:keep-legacy',
         name="docker: official checkout detection"),
    Rule("docker/entrypoint-dispatch.sh", "exec /init /opt/hermes/docker/main-wrapper.sh",
         "exec /init /opt/iskra/docker/main-wrapper.sh",
         name="docker: dispatcher init path"),
    Rule("docker/entrypoint.sh", "exec /opt/hermes/docker/stage2-hook.sh",
         "exec /opt/iskra/docker/stage2-hook.sh",
         name="docker: entrypoint stage2 path"),
    Rule("docker/main-wrapper.sh", "# /opt/hermes/docker/main-wrapper.sh",
         "# /opt/iskra/docker/main-wrapper.sh",
         name="docker: wrapper path comment"),
    Rule("docker/build_agent.py", 'assemble_image(Path("/opt/hermes"))',
         'assemble_image(Path("/opt/iskra"))',
         name="docker: image assembler root"),
    Rule("docker-compose.yml", "/opt/hermes/docker/main-wrapper.sh",
         "/opt/iskra/docker/main-wrapper.sh",
         name="compose: entrypoint comment"),
    Rule(".github/workflows/docker.yml", 'json.load(open("/opt/hermes/install-stamp.json"))',
         'json.load(open("/opt/iskra/install-stamp.json"))',
         name="ci: docker install-stamp read"),
    Rule("iskra_constants.py", '_ISKRA_HOME_MARKERS = ("config.yaml", ".env", "state.db")',
         '_ISKRA_HOME_MARKERS = ("config.yaml", ".env", "state.db", "iskra_state.db")',
         name="state db: home marker"),
    Rule("iskra_constants.py",
         '_PROFILE_IDENTITY_MARKERS = ("config.yaml", ".env", "SOUL.md", "profile.yaml", "auth.json", "state.db")',
         '_PROFILE_IDENTITY_MARKERS = ("config.yaml", ".env", "SOUL.md", "profile.yaml", "auth.json", "state.db", "iskra_state.db")',
         name="state db: profile marker"),
    Rule("persistence_assembly.py",
         'def _state_db(scope: ProfileScope) -> Path:\n    return Path(scope.iskra_home_key) / "state.db"',
         'def _state_db(scope: ProfileScope) -> Path:\n'
         '    from iskra_state_db_migration import resolve_state_db_path\n\n'
         '    home = Path(scope.iskra_home_key)\n'
         '    return resolve_state_db_path(home) if home.is_dir() else home / "state.db"',
         name="state db: resolver migrates the legacy filename"),

    # --- tests -----------------------------------------------------------
    Rule("tests/test_iskra_constants.py", '"""When HERMES_HOME is not set, returns ~/.hermes."""',
         '"""When ISKRA_HOME is not set, returns ~/.iskra."""',
         name="tests: constants docstring"),
    Rule("tests/test_iskra_constants.py",
         'assert get_default_hermes_root() == tmp_path / ".hermes"',
         'assert get_default_iskra_root() == tmp_path / ".iskra"',
         name="tests: posix default root"),
    Rule("tests/test_iskra_constants.py",
         '"""Native Windows falls back to %LOCALAPPDATA%\\\\hermes, not ~/.hermes."""',
         '"""Native Windows falls back to %LOCALAPPDATA%\\\\iskra, not ~/.iskra."""',
         name="tests: windows docstring"),
    Rule("tests/test_iskra_constants.py",
         'assert get_default_hermes_root() == local_appdata / "hermes"',
         'assert get_default_iskra_root() == local_appdata / "iskra"',
         name="tests: windows default root"),
    Rule("tests/agent/test_legacy_cli.py", '"usage: hermes-agent"', '"usage: iskra-agent"',
         name="tests: legacy cli usage"),
    Rule("tests/agent/test_legacy_cli.py", '"Hermes Agent v"', '"Iskra v"',
         name="tests: legacy cli version"),
    Rule("tests/agent/test_legacy_cli.py", '"hermes-agent"', '"iskra-agent"', count=0,
         name="tests: legacy cli script name"),

    # --- distribution / display surface (base-pass deferred items) ------
    Rule("flake.nix",
         'description = "Hermes Agent - AI agent framework by Nous Research";',
         'description = "Iskra - a self-improving AI agent framework";',
         name="flake: description"),
    Rule("docker-compose.yml", "image: hermes-agent", "image: iskra-agent", count=0,
         name="compose: image name"),
    Rule("docker-compose.yml", "container_name: hermes", "container_name: iskra", count=0,
         name="compose: container names"),
    Rule("ui-tui/package.json", '"name": "hermes-tui"', '"name": "iskra-tui"',
         name="ui-tui: package name"),
    Rule("package.json", "--filter hermes-tui", "--filter iskra-tui", count=0,
         name="root: pnpm tui filters"),
    Rule("ui-tui/src/i18n/en/chatBits.ts", "hermes-tui", "iskra-tui", count=0,
         name="ui-tui: error prefix"),
]

REGEX_RULES: list[RegexRule] = [
    RegexRule("Dockerfile", r"/opt/hermes", "/opt/iskra",
              name="docker: install root paths"),
    RegexRule("iskra_cli/**/*.py", r'prog="hermes(?=[ "]?)', 'prog="iskra',
              name="cli: argparse prog names"),
    # Command strings that are not wrapped in backticks, e.g. f"hermes -p {p} auth add …".
    # A quote, the bare name and a space: module names contain an underscore and
    # never match, and prose keeps reading naturally after the rename.
    RegexRule("agent/**/*.py", r"""(["'])hermes(?=\s)""", r"\1iskra",
              name="copy: agent bare commands"),
    RegexRule("iskra_cli/**/*.py", r"""(["'])hermes(?=\s)""", r"\1iskra",
              name="copy: cli bare commands"),
    RegexRule("gateway/**/*.py", r"""(["'])hermes(?=\s)""", r"\1iskra",
              name="copy: gateway bare commands"),
    RegexRule("tools/**/*.py", r"""(["'])hermes(?=\s)""", r"\1iskra",
              name="copy: tools bare commands"),
    RegexRule("cron/**/*.py", r"""(["'])hermes(?=\s)""", r"\1iskra",
              name="copy: cron bare commands"),
    RegexRule("tui_gateway/**/*.py", r"""(["'])hermes(?=\s)""", r"\1iskra",
              name="copy: tui bare commands"),
    RegexRule("acp_adapter/**/*.py", r"""(["'])hermes(?=\s)""", r"\1iskra",
              name="copy: acp bare commands"),
    RegexRule("plugins/**/*.py", r"""(["'])hermes(?=\s)""", r"\1iskra",
              name="copy: plugin bare commands"),
    RegexRule("tests/**/*.py", r"""(["'])hermes(?=\s)""", r"\1iskra",
              name="tests: bare commands"),
    # Root-level modules (hermes_state_*.py, run_agent.py, …) carry copy too.
    RegexRule("*.py", r"(?<!`)`hermes(?=[ `\-])", "`iskra",
              name="root: command hints"),
    RegexRule("*.py", r"""(["'])hermes(?=\s)""", r"\1iskra",
              name="root: bare commands"),
    # Copy that tells the user which command to run. Only backticked command
    # forms are touched: `hermes <sub>`, `iskra`, `hermes-agent`. Module
    # references such as `iskra_cli` keep their underscore and never match.
    RegexRule("agent/**/*.py", r"(?<!`)`hermes(?=[ `\-])", "`iskra",
              name="copy: agent command hints"),
    RegexRule("iskra_cli/**/*.py", r"(?<!`)`hermes(?=[ `\-])", "`iskra",
              name="copy: cli command hints"),
    RegexRule("gateway/**/*.py", r"(?<!`)`hermes(?=[ `\-])", "`iskra",
              name="copy: gateway command hints"),
    RegexRule("tools/**/*.py", r"(?<!`)`hermes(?=[ `\-])", "`iskra",
              name="copy: tools command hints"),
    RegexRule("cron/**/*.py", r"(?<!`)`hermes(?=[ `\-])", "`iskra",
              name="copy: cron command hints"),
    RegexRule("tui_gateway/**/*.py", r"(?<!`)`hermes(?=[ `\-])", "`iskra",
              name="copy: tui command hints"),
    RegexRule("acp_adapter/**/*.py", r"(?<!`)`hermes(?=[ `\-])", "`iskra",
              name="copy: acp command hints"),
    RegexRule("plugins/**/*.py", r"(?<!`)`hermes(?=[ `\-])", "`iskra",
              name="copy: plugin command hints"),
    # Tests assert on the copy the code emits, so they follow the same rename.
    RegexRule("tests/**/*.py", r"(?<!`)`hermes(?=[ `\-])", "`iskra",
              name="tests: command hints"),
    # Localised copy: user-visible strings live in YAML values, never in keys.
    # Only the product name, backticked commands and the data-directory path
    # are rewritten; `iskra_cli/...` module references and YAML keys keep
    # their names because code looks them up verbatim.
    RegexRule("locales/*.yaml", r"`hermes(?=[ `{])", "`iskra",
              name="locales: command hints"),
    RegexRule("locales/*.yaml", r"/\.hermes/", "/.iskra/",
              name="locales: data dir paths"),
    RegexRule("locales/*.yaml", r"\.hermes/", ".iskra/",
              name="locales: relative data dir paths"),
    RegexRule("locales/*.yaml", r"\bhermes(?=\s)", "iskra",
              name="locales: bare commands"),
    RegexRule("locales/*.yaml", r"\bHermes\b", "Iskra",
              name="locales: product name"),
    RegexRule("locales/*.yaml", r"from hermes_tools import", "from iskra_tools import",
              name="locales: execute_code helper module"),
    # Runtime prose that reaches the model or the user verbatim: system-prompt
    # copy, error strings, tool docs, gateway notices. Scoped to files that
    # carry no wire identifiers, so a file-wide brand swap is safe; `(?!-)`
    # keeps `X-Hermes-*` header names and their comments untouched.
    RegexRule("agent/prompt_builder.py", r"\bHermes\b(?!-)", "Iskra",
              name="prose: system prompt"),
    RegexRule("agent/onboarding_text.py", r"\bHermes\b(?!-)", "Iskra",
              name="prose: onboarding"),
    RegexRule("agent/api_error_summary.py", r"\bHermes\b(?!-)", "Iskra",
              name="prose: api errors"),
    RegexRule("agent/compression_marker.py", r"\bHermes\b(?!-)", "Iskra",
              name="prose: compression marker"),
    RegexRule("agent/runtime_self_protection.py", r"\bHermes\b(?!-)", "Iskra",
              name="prose: self-protection errors"),
    RegexRule("tools/code_execution_tool.py", r"\bHermes\b(?!-)", "Iskra",
              name="prose: execute_code"),
    RegexRule("tools/file_tools.py", r"\bHermes\b(?!-)", "Iskra",
              name="prose: file tool hints"),
    RegexRule("gateway/local_desktop_ui.py", r"\bHermes\b(?!-)", "Iskra",
              name="prose: desktop ui bridge"),
    RegexRule("gateway/status_lock_dir.py", r"\bHermes\b(?!-)", "Iskra",
              name="prose: lock notice"),
    RegexRule("gateway/session.py", r"\bHermes\b(?!-)", "Iskra",
              name="prose: session note"),
    RegexRule("gateway/run_notifications.py", r"\bHermes\b(?!-)", "Iskra",
              name="prose: internal notification"),
    RegexRule("gateway/webapp_listener.py", r"\bHermes\b(?!-)", "Iskra",
              name="prose: webapp listener"),
    RegexRule("ui-tui/src/i18n/en/**/*.ts", r"\bHermes\b(?!-)(?! Agent page)", "Iskra",
              name="tui: english copy"),
    RegexRule("ui-tui/src/**/*.ts", r"(?<!`)`hermes(?=[ `\-])", "`iskra",
              name="tui: command hints"),
    RegexRule("ui-tui/src/**/*.ts", r"""(["'`])hermes(?=\s)""", r"\1iskra",
              name="tui: bare commands"),
    RegexRule("ui-tui/src/**/*.tsx", r"(?<!`)`hermes(?=[ `\-])", "`iskra",
              name="tui: command hints (tsx)"),
]


def _copy_rules(*trees: str) -> list[RegexRule]:
    """Command-hint copy for a package tree (upstream keeps adding top-level dirs)."""
    out: list[RegexRule] = []
    for tree in trees:
        out.append(RegexRule(f"{tree}/**/*.py", r"(?<!`)`hermes(?=[ `\-])", "`iskra",
                             name=f"{tree}: command hints"))
        out.append(RegexRule(f"{tree}/**/*.py", r"""(["'])hermes(?=\s)""", r"\1iskra",
                             name=f"{tree}: bare commands"))
    return out


# Upstream has moved modules out of agent/tools/ into new top-level packages
# (browser/, speech/, persistence/, pm/, providers/ …). Any tree that carries
# user-facing `hermes <cmd>` copy must be listed here or the rebrand silently
# leaves it Hermes-branded after a merge.
REGEX_RULES += _copy_rules(
    "browser", "speech", "persistence", "pm", "providers",
    "session_rules", "evals", "utils",
)

# Never rewrite vendored or generated trees.
SKIP_PARTS = {".git", ".venv", "node_modules", "site-packages", "__pycache__",
              "build", "dist", ".pytest_cache", ".ruff_cache", ".mypy_cache"}

# The old token swap rewrote real upstream hosts into Iskra spellings
# (`hermesagent.com` -> `iskraagent.com`, `hermes-agent.nousresearch.com` ->
# `iskra-agent.nousresearch.com`, `hermes-assets.nousresearch.com` ->
# `iskra-assets.nousresearch.com`).  Iskra owns no `nousresearch.com` subdomain
# and no `.com` lookalike, so every one of those names is a dead link.  The
# shape pass now freezes the upstream spellings; this check is the backstop for
# text a merge or a hand-edit brings in already mangled.  `--apply` cannot fix
# them: the correct target is a judgement call (fork site, GitHub release, or
# the upstream mirror), so the run fails and names the place instead.
FORBIDDEN_PATTERNS: list[tuple[str, str]] = [
    (r"(?<![\w-])iskra[-_.]?agent\.com(?![\w.-])",
     "dead host — point it at https://ockentap.github.io/iskra-agent"),
    (r"(?<![\w-])iskra[-_.a-z0-9]*\.nousresearch\.com(?![\w.-])",
     "Iskra owns no nousresearch.com subdomain — point it at the fork site"),
]

# The guard walks the whole tree, so it reads the tracked plugin bundles that
# SKIP_PARTS keeps the rewrite rules out of; only build output and caches are
# skipped.
_GUARD_SKIP_PARTS = {".git", ".venv", "node_modules", "site-packages", "__pycache__",
                     ".build", ".pytest_cache", ".ruff_cache", ".mypy_cache"}
# The guard's own patterns are the only place the old spellings are allowed.
# The guard's own patterns and its regression test are the only places the old
# spellings are allowed: the test has to name them to prove they are caught.
_GUARD_SELF = {"scripts/iskra_rebrand.py", "scripts/iskra_shape.py",
               "tests/scripts/test_rebrand_hosts.py"}
# Cheap byte probe: every forbidden name contains one of these.
_GUARD_MARKERS = (b"agent.com", b"nousresearch.com")


def _forbidden_hits() -> list[tuple[str, int, str]]:
    """Every dead-host reference in the tree, as (path, line, hint)."""
    patterns = [(re.compile(p), hint) for p, hint in FORBIDDEN_PATTERNS]
    hits: list[tuple[str, int, str]] = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = sorted(d for d in dirnames if d not in _GUARD_SKIP_PARTS)
        for name in sorted(filenames):
            path = Path(dirpath) / name
            rel = path.relative_to(ROOT)
            if str(rel) in _GUARD_SELF:
                continue
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            # Both shapes end in one of these, so a byte probe skips the decode
            # and the regex for the 97% of the tree (sources, locales, docs)
            # that cannot carry one.
            if not any(marker in raw for marker in _GUARD_MARKERS):
                continue
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                continue      # binary
            for pattern, hint in patterns:
                for match in pattern.finditer(text):
                    hits.append((str(rel), text.count("\n", 0, match.start()) + 1, hint))
    return hits


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def _rebrand_status_header(text: str) -> tuple[str, str]:
    """Centre '☤ Iskra Status' in the /status box, preserving its width."""
    lines = text.split("\n")
    border_inner = 0
    for line in lines:
        if "┌" in line and "┐" in line:
            border = line[line.index("┌"):line.rindex("┐") + 1]
            border_inner = len(border) - 2
            break
    out, changed, seen_iskra = [], False, False
    for line in lines:
        if "Hermes Agent Status" in line and "│" in line:
            start, end = line.index("│"), line.rindex("│")
            segment = line[start:end + 1]
            inner = border_inner or len(segment) - 2
            label = "☤ Iskra Status"
            left = (inner - len(label)) // 2
            rebuilt = "│" + " " * left + label + " " * (inner - len(label) - left) + "│"
            line = line[:start] + rebuilt + line[end + 1:]
            changed = True
        elif "Iskra Status" in line:
            seen_iskra = True
        out.append(line)
    if changed:
        return "\n".join(out), APPLIED
    return text, (OK if seen_iskra else DRIFT)


def _ensure_launcher(report: list[tuple[str, str, str]]) -> None:
    launcher, source = ROOT / "iskra", ROOT / "hermes"
    if launcher.exists():
        report.append((OK, "launcher: iskra", ""))
        return
    if not source.exists():
        report.append((DRIFT, "launcher: iskra", "neither iskra nor iskra launcher present"))
        return
    body = _read(source).replace("Hermes Agent CLI launcher", "Iskra CLI launcher")
    body = body.replace("the installed `iskra` command", "the installed `iskra` command")
    _write(launcher, body)
    launcher.chmod(0o755)
    report.append((APPLIED, "launcher: iskra", ""))


def run(apply: bool) -> int:
    report: list[tuple[str, str, str]] = []

    for rule in LITERAL_RULES:
        path = ROOT / rule.path
        if not path.exists():
            report.append((DRIFT, rule.label(), f"missing file {rule.path}"))
            continue
        text = _read(path)
        has_old = rule.old in text
        has_new = rule.new in text
        if has_old:
            if apply:
                new_text = text.replace(rule.old, rule.new)
                _write(path, new_text)
                report.append((APPLIED, rule.label(), ""))
            else:
                report.append((APPLIED, rule.label(), "would rewrite"))
        elif has_new:
            report.append((OK, rule.label(), ""))
        else:
            report.append((DRIFT, rule.label(), "neither upstream nor rebranded text found"))

    for rule in REGEX_RULES:
        pattern = re.compile(rule.pattern)
        files = sorted(p for p in ROOT.glob(rule.glob)
                       if not SKIP_PARTS & set(p.relative_to(ROOT).parts))
        hits = 0
        for path in files:
            text = _read(path)
            new_text, n = pattern.subn(rule.replacement, text)
            if n:
                hits += n
                if apply:
                    _write(path, new_text)
        if hits:
            report.append((APPLIED, rule.label(), f"{hits} occurrence(s)"))
        else:
            # Backreferences in the replacement are not literal text; probe the
            # literal part so an already-renamed tree reports OK, not drift.
            probe = re.sub(r"\\[1-9]", "", rule.replacement)
            if probe and any(probe in _read(p) for p in files):
                report.append((OK, rule.label(), ""))
            else:
                report.append((DRIFT, rule.label(), "no upstream text found"))

    status_path = ROOT / "iskra_cli/status.py"
    if status_path.exists():
        text = _read(status_path)
        new_text, verdict = _rebrand_status_header(text)
        if verdict == APPLIED and apply:
            _write(status_path, new_text)
        report.append((verdict, "status: box header", ""))
    else:
        report.append((DRIFT, "status: box header", "missing file"))

    _ensure_launcher(report)

    width = max(len(label) for _, label, _ in report) + 2
    for verdict, label, detail in report:
        print(f"{verdict.upper():8} {label:<{width}} {detail}".rstrip())

    applied = sum(1 for v, _, _ in report if v == APPLIED)
    drift = [label for v, label, _ in report if v == DRIFT]
    print()
    print(f"{applied} rule(s) {'applied' if apply else 'need applying'}, "
          f"{len(report) - applied - len(drift)} already correct, {len(drift)} drift")

    dead = _forbidden_hits()
    if dead:
        print(f"\n{len(dead)} dead-host reference(s) — the token swap used to mint these:")
        for rel, line, hint in dead[:60]:
            print(f"  - {rel}:{line}: {hint}")
        if len(dead) > 60:
            print(f"  … +{len(dead) - 60} more")
    if drift:
        print("\nDRIFT — upstream changed these; rebrand by hand:")
        for label in drift:
            print(f"  - {label}")
        return 1
    if dead:
        return 1
    if not apply and applied:
        print("\nRe-run with --apply to rewrite them.")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Reapply the Iskra rebrand.")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="report only (default)")
    group.add_argument("--apply", action="store_true", help="rewrite what needs rewriting")
    args = ap.parse_args(argv)
    return run(apply=args.apply)


if __name__ == "__main__":
    sys.exit(main())
