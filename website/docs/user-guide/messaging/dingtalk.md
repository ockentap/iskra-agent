---
sidebar_position: 10
title: "DingTalk"
description: "DingTalk moved out of Iskra core into the dingtalk Iskra Labs plugin"
---

# DingTalk

:::warning Iskra Labs plugin
DingTalk is now a Iskra Labs plugin: built by Ockentap, not supported, and likely not maintained going forward. Fixes from the community are welcome.
:::

The [DingTalk](https://www.dingtalk.com/) gateway platform (Stream Mode bot, AI Cards, QR-code setup) is no longer part of Iskra core. It ships as the `dingtalk` plugin in [Ockentap/hermes-labs-plugins](https://github.com/Ockentap/hermes-labs-plugins/tree/main/dingtalk), which carries the full setup guide.

## Install

```bash
iskra plugins install dingtalk
```

Answer yes when it asks to enable the plugin (or add `--enable`). Plugins are installed per profile; use `iskra -p <profile> plugins install dingtalk` for another profile. Restart the gateway afterwards so it serves the platform.

Every name stays the same: the `DINGTALK_*` environment variables (`DINGTALK_CLIENT_ID`, `DINGTALK_CLIENT_SECRET`, `DINGTALK_ALLOWED_USERS`, `DINGTALK_HOME_CHANNEL`, ...), the `platforms.dingtalk` block in `config.yaml`, the `dingtalk` platform name for cron and webhook delivery, and the `hermes-dingtalk` toolset.

:::info Upgrading from a release that bundled DingTalk
Nothing to do for a profile whose `config.yaml` is from before the move. Every such profile that was already using DingTalk (`DINGTALK_CLIENT_ID` plus `DINGTALK_CLIENT_SECRET` in its `.env`, or `platforms.dingtalk` enabled in `config.yaml`) gets the plugin installed automatically from the catalog by `iskra update`, or the first time the profile starts (agent or gateway start; this honours `security.allow_lazy_installs`). A failed attempt is retried with a backoff; `iskra update` always retries. This happens once per profile: if you later remove the plugin (`iskra plugins remove dingtalk`), it stays removed. A webhook-only profile (`DINGTALK_WEBHOOK_URL` for cron delivery) counts as using DingTalk too.

A profile that sets DingTalk up after upgrading gets nothing installed: Iskra Labs code is installed only when you ask, so the agent and gateway print one line naming `iskra plugins install dingtalk`. Run it, and answer yes when it asks to enable the plugin (the default is no; `iskra plugins enable dingtalk` turns it on later). The dashboard and Desktop Channels pages do not offer Iskra Labs platforms in their list of platforms to add, but once the plugin is enabled and loaded DingTalk appears there and is configured like any other channel.

"From before the move" means the profile's `config.yaml` carries a schema stamp below 55 (`_config_version`), or recorded DingTalk use when it reached 55. A profile with DingTalk settings only in `.env` and no stamped `config.yaml` looks exactly like a new setup, so it is told the command instead: if you ran DingTalk that way before upgrading, run `iskra plugins install dingtalk` once.
:::
