---
title: Official Domains & Phishing Safety
description: How to verify you are using genuine Iskra resources, and how to spot impersonation scams.
---

# Official Domains & Phishing Safety

Iskra's popularity has attracted impersonation campaigns: fake "Iskra" websites, GitHub accounts that mass-mention contributors with shortlinks, and cold emails offering "credits" on lookalike products. This page lists the official sources so you can check anything that claims to be Iskra.

## Official sources

Ockentap publishes Iskra from the [`ockentap/iskra-agent`](https://github.com/ockentap/iskra-agent) repository and the GitHub Pages site built from it:

| Address | What it is |
|---|---|
| [ockentap.github.io/iskra-agent](https://ockentap.github.io/iskra-agent/) | Documentation, Desktop downloads, the Termux APT repository, and the `install.sh` / `install.ps1` installers |
| [github.com/ockentap/iskra-agent](https://github.com/ockentap/iskra-agent) | Source, releases and the Nix flake |
| [portal.nousresearch.com](https://portal.nousresearch.com/) | Nous Portal: account sign-in, subscriptions, billing (operated by Nous Research) |
| `inference-api.nousresearch.com` | The Nous inference API Iskra calls when you use the Nous provider (operated by Nous Research; no web page) |
| [nousresearch.com](https://nousresearch.com/) | Nous Research's website |

Outside `ockentap.github.io` and `github.com`:

- **GitHub:** the [Ockentap organization](https://github.com/Ockentap) and its [iskra-agent repository](https://github.com/ockentap/iskra-agent) (source, releases, the Nix flake). Raw files from that repository are served from `raw.githubusercontent.com/ockentap/iskra-agent/...`; that is the same repository, not a separate source. Any other account or repository is not ours.
- **Docker:** no prebuilt image is published; build one from the repository's `Dockerfile` (see [Docker](../user-guide/docker.md)). Images under any other name or registry are not ours.
- **X (Twitter):** [@Ockentap](https://x.com/Ockentap)
- **Discord:** [discord.gg/Ockentap](https://discord.gg/Ockentap)

## Installing from an official source

The script installers are served from `ockentap.github.io/iskra-agent`:

```bash
# Linux / macOS / WSL2
curl -fsSL https://ockentap.github.io/iskra-agent/install.sh | bash
```

```powershell
# Windows (native)
iex (irm https://ockentap.github.io/iskra-agent/install.ps1)
```

The other supported routes also stay on official sources: Desktop packages download from the [Iskra website](https://ockentap.github.io/iskra-agent/), Termux uses the signed APT repository under `ockentap.github.io/iskra-agent/releases/termux/` (see the [Termux guide](./termux.md), not the script above), Nix builds from the GitHub repository (see [Nix & NixOS](./nix-setup.md)), and Docker builds from the repository's `Dockerfile`. Some guides fetch `install.ps1` straight from the repository at `raw.githubusercontent.com/Ockentap/iskra-agent/main/scripts/install.ps1`; it is the same script.

If an installer, download, image, or "portal" is hosted anywhere other than the sources listed on this page, treat it as untrusted.

## Not official

- **Any domain other than `ockentap.github.io` and `github.com`** (and the Nous Research services listed above), even when it contains "iskra" or "iskra-agent" (`.icu`, `.org`, `.ai` and other variants), copies the branding, or says it "points to official docs". Read the whole host name: `ockentap.github.io.example.net` is not `ockentap.github.io`.
- **Cryptocurrency tokens.** There is **no Iskra or Ockentap token**. Any account or site promoting one is a scam.
- **GitHub accounts that mass-mention users** in discussions or issues with "community notice" posts and URL-shortener links (`goo.su`, `bit.ly`, etc.). Genuine project announcements never arrive as mass @-mentions with shortlinks.
- **Unsolicited emails** offering credits, hosted "multiplayer Iskra" products, or partnership deals that name-drop the project to build trust.

## If you receive a suspicious message

1. **Don't click** shortened or off-domain links; don't enter credentials or connect wallets.
2. **Report the account** to GitHub (`Report abuse` on the profile) or the relevant platform.
3. **Check the host name** against the rule above: if it is not `ockentap.github.io`, `github.com` or one of the Nous Research services listed here, it isn't ours.
4. Optionally flag it in the [Ockentap Discord](https://discord.gg/Ockentap) or an issue so others see it, but note that impersonation campaigns are external abuse: they're handled by platform reports, not code changes.

Iskra is free for individuals and noncommercial use and free to self-host; commercial use requires a license, arranged only through the project's issue tracker. Nobody legitimate will ever DM you asking for payment, claim "your account has credits waiting", or send an alternate download link.
