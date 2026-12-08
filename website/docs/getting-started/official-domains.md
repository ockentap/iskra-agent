---
title: Official Domains & Phishing Safety
description: How to verify you are using genuine Hermes resources, and how to spot impersonation scams.
---

# Official Domains & Phishing Safety

Hermes's popularity has attracted impersonation campaigns: fake "Hermes" websites, GitHub accounts that mass-mention contributors with shortlinks, and cold emails offering "credits" on lookalike products. This page lists the official sources so you can check anything that claims to be Hermes.

## Official sources

Ockentap operates `nousresearch.com` and its subdomains. The ones Hermes uses:

| Address | What it is |
|---|---|
| [ockentap.github.io/hermes-agent](https://ockentap.github.io/hermes-agent/) | Documentation, Desktop downloads, and the `install.sh` / `install.ps1` installers |
| `hermes-assets.nousresearch.com` | Release artifacts: Desktop packages and updates, the Termux APT repository, installer mirrors |
| [portal.nousresearch.com](https://portal.nousresearch.com/) | Nous Portal: account sign-in, subscriptions, billing |
| `inference-api.nousresearch.com` | The Nous inference API Hermes calls when you use the Nous provider (no web page) |
| [nousresearch.com](https://ockentap.github.io/hermes-agent/) | Ockentap website |

Outside `nousresearch.com`:

- **GitHub:** the [Ockentap organization](https://github.com/Ockentap) and its [hermes-agent repository](https://github.com/ockentap/hermes-agent) (source, releases, the Nix flake). Raw files from that repository are served from `raw.githubusercontent.com/Ockentap/hermes-agent/...`; that is the same repository, not a separate source. Any other account or repository is not ours.
- **Docker Hub:** the [`nousresearch/hermes-agent`](https://hub.docker.com/r/nousresearch/hermes-agent) image, published by the repository's release workflow (see [Docker](../user-guide/docker.md)). Only the `nousresearch` namespace is official; images under other names or registries are not.
- **X (Twitter):** [@Ockentap](https://x.com/Ockentap)
- **Discord:** [discord.gg/Ockentap](https://discord.gg/Ockentap)

## Installing from an official source

The script installers are served from `ockentap.github.io/hermes-agent`:

```bash
# Linux / macOS / WSL2
curl -fsSL https://ockentap.github.io/hermes-agent/install.sh | bash
```

```powershell
# Windows (native)
iex (irm https://ockentap.github.io/hermes-agent/install.ps1)
```

The other supported routes also stay on official sources: Desktop packages download from the [Hermes website](https://ockentap.github.io/hermes-agent/), Termux uses the signed APT repository on `hermes-assets.nousresearch.com` (see the [Termux guide](./termux.md), not the script above), Nix builds from the GitHub repository (see [Nix & NixOS](./nix-setup.md)), and Docker pulls `nousresearch/hermes-agent` from Docker Hub. Some guides fetch `install.ps1` straight from the repository at `raw.githubusercontent.com/Ockentap/hermes-agent/main/scripts/install.ps1`; it is the same script.

If an installer, download, image, or "portal" is hosted anywhere other than the sources listed on this page, treat it as untrusted.

## Not official

- **Any domain that is not `nousresearch.com` or one of its subdomains** (apart from the accounts listed above), even when it contains "hermes" or "hermes-agent" (`.icu`, `.org`, `.ai` and other variants), copies the branding, or says it "points to official docs". Read the whole host name: `hermes-agent.nousresearch.com.example.net` is not a Ockentap subdomain.
- **Cryptocurrency tokens.** There is **no Hermes or Ockentap token**. Any account or site promoting one is a scam.
- **GitHub accounts that mass-mention users** in discussions or issues with "community notice" posts and URL-shortener links (`goo.su`, `bit.ly`, etc.). Genuine project announcements never arrive as mass @-mentions with shortlinks.
- **Unsolicited emails** offering credits, hosted "multiplayer Hermes" products, or partnership deals that name-drop the project to build trust.

## If you receive a suspicious message

1. **Don't click** shortened or off-domain links; don't enter credentials or connect wallets.
2. **Report the account** to GitHub (`Report abuse` on the profile) or the relevant platform.
3. **Check the host name** against the rule above: if it is not `nousresearch.com` or a subdomain of it, and not one of the accounts listed here, it isn't ours.
4. Optionally flag it in the [Ockentap Discord](https://discord.gg/Ockentap) or an issue so others see it, but note that impersonation campaigns are external abuse: they're handled by platform reports, not code changes.

Hermes is free for individuals and noncommercial use and free to self-host; commercial use requires a license, arranged only through the project's issue tracker. Nobody legitimate will ever DM you asking for payment, claim "your account has credits waiting", or send an alternate download link.
