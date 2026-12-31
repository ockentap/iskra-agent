"""Unit tests for gateway.runtime_footer — the opt-in runtime-metadata footer
appended to final gateway replies."""

from __future__ import annotations


import pytest

from gateway.runtime_footer import (
    _home_relative_cwd,
    _model_short,
    build_footer_line,
    format_runtime_footer,
    resolve_footer_config,
)


# ---------------------------------------------------------------------------
# _model_short + _home_relative_cwd
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "model,expected",
    [
        ("openai/gpt-5.4", "gpt-5.4"),
        ("anthropic/claude-sonnet-4.6", "claude-sonnet-4.6"),
        ("gpt-5.4", "gpt-5.4"),
        ("", ""),
        (None, ""),
    ],
)
def test_model_short_drops_vendor_prefix(model, expected):
    assert _model_short(model) == expected


def test_home_relative_cwd_collapses_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    sub = tmp_path / "projects" / "iskra"
    sub.mkdir(parents=True)
    result = _home_relative_cwd(str(sub))
    assert result == "~/projects/iskra"


# ---------------------------------------------------------------------------
# format_runtime_footer
# ---------------------------------------------------------------------------

def test_format_footer_all_fields(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TERMINAL_CWD", str(tmp_path / "projects" / "iskra"))
    (tmp_path / "projects" / "iskra").mkdir(parents=True)
    out = format_runtime_footer(
        model="openrouter/openai/gpt-5.4",
        context_tokens=68000,
        context_length=100000,
        cwd=None,  # falls back to TERMINAL_CWD env var
        fields=("model", "context_pct", "cwd"),
    )
    assert out == "gpt-5.4 · 68% · ~/projects/iskra"


def test_format_footer_skips_missing_context_length():
    out = format_runtime_footer(
        model="openai/gpt-5.4",
        context_tokens=500,
        context_length=None,
        cwd="/tmp/wd",
        fields=("model", "context_pct", "cwd"),
    )
    # context_pct dropped silently; no "?%" artifact
    assert "%" not in out
    assert "gpt-5.4" in out
    assert "/tmp/wd" in out


# ---------------------------------------------------------------------------
# resolve_footer_config
# ---------------------------------------------------------------------------


def test_resolve_platform_override_wins():
    user = {
        "display": {
            "runtime_footer": {"enabled": True, "fields": ["model"]},
            "platforms": {
                "slack": {"runtime_footer": {"enabled": False}},
            },
        },
    }
    # Telegram picks up the global enable
    assert resolve_footer_config(user, "telegram")["enabled"] is True
    # Slack overrides to off
    assert resolve_footer_config(user, "slack")["enabled"] is False


def test_resolve_platform_can_add_fields_only():
    user = {
        "display": {
            "runtime_footer": {"enabled": True},
            "platforms": {
                "discord": {"runtime_footer": {"fields": ["context_pct"]}},
            },
        },
    }
    tg = resolve_footer_config(user, "telegram")
    assert tg["enabled"] is True
    assert tg["fields"] == ["model", "context_pct", "cwd"]
    dc = resolve_footer_config(user, "discord")
    assert dc["enabled"] is True
    assert dc["fields"] == ["context_pct"]


# ---------------------------------------------------------------------------
# build_footer_line — top-level entry point used by gateway/run.py
# ---------------------------------------------------------------------------


def test_build_footer_per_platform_off_suppresses():
    user = {
        "display": {
            "runtime_footer": {"enabled": True},
            "platforms": {"slack": {"runtime_footer": {"enabled": False}}},
        },
    }
    out = build_footer_line(
        user_config=user,
        platform_key="slack",
        model="openai/gpt-5.4",
        context_tokens=10, context_length=100,
        cwd="/tmp",
    )
    assert out == ""


# ---------------------------------------------------------------------------
# latency — opt-in wall-clock turn duration
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "seconds,expected",
    [
        (0.0, "<1s"),
        (0.4, "<1s"),
        (0.999, "<1s"),
        (1.0, "1s"),
        (22.0, "22s"),
        (22.4, "22s"),
        (59.4, "59s"),
        (59.6, "1m00s"),
        (60.0, "1m00s"),
        (65.0, "1m05s"),
        (125.0, "2m05s"),
        (3600.0, "60m00s"),
    ],
)
def test_format_latency(seconds, expected):
    from gateway.runtime_footer import _format_latency

    assert _format_latency(seconds) == expected


def test_format_footer_latency_skipped_when_unmeasured():
    """A call site that doesn't measure timing leaves the field out entirely."""
    out = format_runtime_footer(
        model="m",
        context_tokens=0,
        context_length=None,
        cwd="",
        turn_seconds=None,
        fields=("latency",),
    )
    assert out == ""


def test_format_footer_latency_skipped_when_negative():
    """A nonsensical (negative) duration is dropped rather than rendered."""
    out = format_runtime_footer(
        model="m",
        context_tokens=0,
        context_length=None,
        cwd="",
        turn_seconds=-1.0,
        fields=("latency",),
    )
    assert out == ""


def test_format_footer_latency_zero_renders_sub_second():
    """Zero is a real measurement (a very fast turn), not missing data."""
    out = format_runtime_footer(
        model="m",
        context_tokens=0,
        context_length=None,
        cwd="",
        turn_seconds=0.0,
        fields=("latency",),
    )
    assert out == "<1s"


def test_format_footer_latency_in_field_order(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    out = format_runtime_footer(
        model="openai/gpt-5.4",
        context_tokens=68_000,
        context_length=100_000,
        cwd=str(tmp_path),
        turn_seconds=65.0,
        fields=("model", "context_pct", "latency", "cwd"),
    )
    assert out == "gpt-5.4 · 68% · 1m05s · ~"


def test_build_footer_line_threads_turn_seconds(monkeypatch):
    monkeypatch.delenv("TERMINAL_CWD", raising=False)
    out = build_footer_line(
        user_config={
            "display": {
                "runtime_footer": {
                    "enabled": True,
                    "fields": ["model", "latency"],
                }
            }
        },
        platform_key="discord",
        model="gpt-5.4",
        context_tokens=0,
        context_length=None,
        cwd="",
        turn_seconds=22.0,
    )
    assert out == "gpt-5.4 · 22s"


# ---------------------------------------------------------------------------
# Byte-stability: `latency` is opt-in, so the DEFAULT footer is unchanged.
#
# Upstream doctrine: a system prompt / rendered surface must be byte-stable for
# the life of a conversation.  Adding a field to _DEFAULT_FIELDS would silently
# change the footer text of every user who already enabled it.  The test below
# checks default-config output is unaffected by turn timing.
# ---------------------------------------------------------------------------


def test_default_build_footer_line_ignores_turn_seconds(monkeypatch):
    """build_footer_line with default fields is unaffected by turn_seconds."""
    monkeypatch.delenv("TERMINAL_CWD", raising=False)
    common = dict(
        user_config={"display": {"runtime_footer": {"enabled": True}}},
        platform_key="discord",
        model="openai/gpt-5.4",
        context_tokens=50_247,
        context_length=1_000_000,
        cwd="/var/data",
    )
    baseline = build_footer_line(**common)
    with_timing = build_footer_line(**common, turn_seconds=125.0)
    assert baseline == "gpt-5.4 · 5% · /var/data"
    assert with_timing == baseline


def test_format_footer_served_model_is_opt_in_and_skips_same_model():
    """#54864: `served_model` renders `alias → served` only when listed AND the served model
    differs from the requested one; the default field set never shows it."""
    # Default fields: served model is invisible.
    assert "→" not in format_runtime_footer(
        model="iskra-router", context_tokens=0, context_length=None, cwd="/x",
        served_model="gpt-4o-2024-11-20")
    line = format_runtime_footer(
        model="iskra-router", context_tokens=0, context_length=None, cwd="/x",
        served_model="gpt-4o-2024-11-20", fields=["served_model"])
    assert line == "iskra-router → gpt-4o-2024-11-20"
    # Iskra fallback route: requested primary → active model.
    line = format_runtime_footer(
        model="qwen/qwen3.8-max", context_tokens=0, context_length=None, cwd="/x",
        requested_model="gpt-5.6-sol", served_model="qwen/qwen3.8-max", fields=["served_model"])
    assert line == "gpt-5.6-sol → qwen/qwen3.8-max"
    # Served == requested (no header, no fallback): field skipped, nothing empty rendered.
    assert format_runtime_footer(
        model="gpt-5.4", context_tokens=0, context_length=None, cwd="/x",
        served_model=None, fields=["served_model"]) == ""


# ---------------------------------------------------------------------------
# plan_usage — opt-in subscription window, hugging context_pct behind a pipe
# ---------------------------------------------------------------------------

def test_plan_usage_renders_after_context_pct_with_pipe(monkeypatch):
    monkeypatch.setattr("gateway.provider_usage.plan_usage_text", lambda provider: "54%")
    out = format_runtime_footer(
        model="opencode/opencode-go/deepseek-v4.1-flash", context_tokens=68_000,
        context_length=100_000, cwd="/x", provider="opencode-go",
        fields=("model", "context_pct", "plan_usage"))
    assert out == "OC|DS-F · 68% | 54%"


def test_plan_usage_without_context_uses_normal_separator(monkeypatch):
    """No context data must not leave a stranded leading pipe."""
    monkeypatch.setattr("gateway.provider_usage.plan_usage_text", lambda provider: "54%")
    out = format_runtime_footer(
        model="deepseek-v4.1-flash", context_tokens=0, context_length=None,
        provider="opencode-go", fields=("model", "plan_usage"))
    assert out == "OC|DS-F · 54%"


def test_plan_usage_skipped_without_provider():
    """No provider on the call (e.g. the `/footer` preview) hides the field instead of guessing."""
    out = format_runtime_footer(
        model="deepseek-v4.1-flash", context_tokens=10, context_length=100,
        fields=("model", "context_pct", "plan_usage"))
    assert out == "DS-F · 10%"


def test_plan_usage_skipped_when_provider_has_no_window(monkeypatch):
    monkeypatch.setattr("gateway.provider_usage.plan_usage_text", lambda provider: "")
    out = format_runtime_footer(
        model="deepseek-v4.1-flash", context_tokens=10, context_length=100, provider="qwen",
        fields=("model", "context_pct", "plan_usage"))
    assert out == "qwen|DS-F · 10%"


def test_build_footer_line_threads_provider(monkeypatch):
    seen = {}

    def fake(provider):
        seen["provider"] = provider
        return "7%"

    monkeypatch.setattr("gateway.provider_usage.plan_usage_text", fake)
    out = build_footer_line(
        user_config={"display": {"runtime_footer": {"enabled": True,
                                                    "fields": ["context_pct", "plan_usage"]}}},
        platform_key="telegram", model="m", context_tokens=5, context_length=10,
        provider="opencode-go")
    assert out == "50% | 7%"
    assert seen["provider"] == "opencode-go"


# ---------------------------------------------------------------------------
# gateway.provider_usage — cache-first selection of the window to report
# ---------------------------------------------------------------------------

def _snapshot(monthly=None, weekly=None, rolling=None, age_s=0.0):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    def window(label, value):
        return SimpleNamespace(label=label, used_percent=value)

    return SimpleNamespace(
        fetched_at=datetime.now(UTC) - timedelta(seconds=age_s),
        windows=tuple(w for w in (
            window("Rolling window", rolling), window("Weekly", weekly), window("Monthly", monthly),
        ) if w.used_percent is not None),
    )


def test_plan_usage_prefers_monthly(monkeypatch):
    from gateway import provider_usage as pu

    monkeypatch.setattr("agent.account_usage_cache.has_account_usage", lambda p: True)
    monkeypatch.setattr("agent.account_usage_cache.cached_account_usage",
                        lambda p, **kw: _snapshot(monthly=54, weekly=15, rolling=0))
    assert pu.plan_usage_text("opencode-go") == "54%"


def test_plan_usage_falls_back_to_fullest_window(monkeypatch):
    from gateway import provider_usage as pu

    monkeypatch.setattr("agent.account_usage_cache.has_account_usage", lambda p: True)
    monkeypatch.setattr("agent.account_usage_cache.cached_account_usage",
                        lambda p, **kw: _snapshot(weekly=61.4, rolling=2))
    assert pu.plan_usage_text("opencode-go") == "61%"


def test_plan_usage_renders_stale_value_while_refreshing(monkeypatch):
    """An old but present snapshot renders (and a refresh is kicked) instead of blanking the footer."""
    from gateway import provider_usage as pu

    calls = []
    monkeypatch.setattr("agent.account_usage_cache.has_account_usage", lambda p: True)
    monkeypatch.setattr("agent.account_usage_cache.cached_account_usage",
                        lambda p, **kw: _snapshot(monthly=42, age_s=pu._CACHE_TTL_S + 30))
    monkeypatch.setattr("agent.account_usage_cache.refresh_account_usage_async",
                        lambda providers: calls.append(tuple(providers)) or [])
    assert pu.plan_usage_text("opencode-go") == "42%"
    assert calls == [("opencode-go",)]


def test_plan_usage_empty_for_unknown_provider(monkeypatch):
    """No usage API on the serving provider: the field stays blank, nothing else is fetched."""
    from gateway import provider_usage as pu

    calls = []
    monkeypatch.setattr("agent.account_usage_cache.has_account_usage", lambda p: False)
    monkeypatch.setattr("agent.account_usage_cache.cached_account_usage", lambda p, **kw: None)
    monkeypatch.setattr("agent.account_usage_cache.refresh_account_usage_async",
                        lambda providers: calls.append(tuple(providers)) or [])
    assert pu.plan_usage_text("some-random-provider") == ""
    assert pu.plan_usage_text(None) == ""
    assert calls == []


def test_plan_usage_stays_blank_for_provider_without_usage_window(monkeypatch):
    """A turn on a provider with no usage API must not show the OpenCode Go gauge ("go 54%")."""
    from gateway import provider_usage as pu

    calls = []
    monkeypatch.setattr("agent.account_usage_cache.has_account_usage", lambda p: p == "opencode-go")
    monkeypatch.setattr("agent.account_usage_cache.cached_account_usage",
                        lambda p, **kw: _snapshot(monthly=54) if p == "opencode-go" else None)
    monkeypatch.setattr("agent.account_usage_cache.refresh_account_usage_async",
                        lambda providers: calls.append(tuple(providers)) or [])
    assert pu.plan_usage_text("custom:amd-tokenlab") == ""
    assert pu.plan_usage_text("gemini", model="gemini-helium") == ""
    assert calls == []


def test_plan_usage_serving_provider_window_wins_over_go(monkeypatch):
    from gateway import provider_usage as pu

    snaps = {"custom:amd-tokenlab": _snapshot(monthly=12), "opencode-go": _snapshot(monthly=54)}
    monkeypatch.setattr("agent.account_usage_cache.has_account_usage", lambda p: p in snaps)
    monkeypatch.setattr("agent.account_usage_cache.cached_account_usage", lambda p, **kw: snaps.get(p))
    assert pu.plan_usage_text("custom:amd-tokenlab") == "12%"


def test_plan_usage_never_raises_on_cache_error(monkeypatch):
    from gateway import provider_usage as pu

    def boom(*a, **kw):
        raise RuntimeError("cache exploded")

    monkeypatch.setattr("agent.account_usage_cache.has_account_usage", boom)
    assert pu.plan_usage_text("opencode-go") == ""


def _snapshot_with_month_reset(reset_in_s, *, provider_slug="opencode-go", monthly=54):
    """Snapshot whose Monthly window resets *reset_in_s* seconds from now (None = no reset)."""
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    reset_at = None if reset_in_s is None else datetime.now(UTC) + timedelta(seconds=reset_in_s)
    return SimpleNamespace(
        fetched_at=datetime.now(UTC),
        windows=(
            SimpleNamespace(label="Weekly", used_percent=12.0, reset_at=datetime.now(UTC)),
            SimpleNamespace(label="Monthly", used_percent=monthly, reset_at=reset_at),
        ),
    )


def test_plan_usage_opencode_go_appends_days_until_monthly_reset(monkeypatch):
    from gateway import provider_usage as pu

    snap = _snapshot_with_month_reset(21.5 * 86400, monthly=18)
    monkeypatch.setattr("agent.account_usage_cache.has_account_usage", lambda p: True)
    monkeypatch.setattr("agent.account_usage_cache.cached_account_usage", lambda p, **kw: snap)
    assert pu.plan_usage_text("opencode-go") == "18% 21D"


def test_plan_usage_opencode_go_single_digit_day_in_last_day(monkeypatch):
    from gateway import provider_usage as pu

    monkeypatch.setattr("agent.account_usage_cache.has_account_usage", lambda p: True)
    monkeypatch.setattr("agent.account_usage_cache.cached_account_usage",
                        lambda p, **kw: _snapshot_with_month_reset(5 * 3600, monthly=61))
    assert pu.plan_usage_text("opencode-go") == "61% 1D"


def test_plan_usage_opencode_go_drops_days_when_reset_past_or_unknown(monkeypatch):
    from gateway import provider_usage as pu

    monkeypatch.setattr("agent.account_usage_cache.has_account_usage", lambda p: True)
    monkeypatch.setattr("agent.account_usage_cache.cached_account_usage",
                        lambda p, **kw: _snapshot_with_month_reset(-60, monthly=71))
    assert pu.plan_usage_text("opencode-go") == "71%"
    monkeypatch.setattr("agent.account_usage_cache.cached_account_usage",
                        lambda p, **kw: _snapshot_with_month_reset(None, monthly=71))
    assert pu.plan_usage_text("opencode-go") == "71%"


def test_plan_usage_other_providers_keep_bare_percent(monkeypatch):
    from gateway import provider_usage as pu

    snap = _snapshot_with_month_reset(21.5 * 86400, monthly=12)
    monkeypatch.setattr("agent.account_usage_cache.has_account_usage", lambda p: True)
    monkeypatch.setattr("agent.account_usage_cache.cached_account_usage", lambda p, **kw: snap)
    assert pu.plan_usage_text("custom:amd-tokenlab") == "12%"


# ---------------------------------------------------------------------------
# demand — opt-in fixed peak/off-peak clock for the serving lane
# ---------------------------------------------------------------------------


def test_demand_renders_after_plan_usage(monkeypatch):
    monkeypatch.setattr("gateway.provider_usage.plan_usage_text", lambda provider: "1%")
    monkeypatch.setattr("gateway.provider_demand.demand_text",
                        lambda provider, model=None, base_url=None: "LD(39H)")
    out = format_runtime_footer(
        model="DeepSeek-Flash", context_tokens=30000, context_length=1000000,
        provider="custom:minimax-mplan", fields=("model", "context_pct", "plan_usage", "demand"))
    assert out == "minimax-mplan|DS-F | 3% | 1% · LD(39H)"


def test_demand_skipped_without_published_window(monkeypatch):
    monkeypatch.setattr("gateway.provider_demand.demand_text",
                        lambda provider, model=None, base_url=None: "")
    out = format_runtime_footer(model="gpt-5.4", context_tokens=10, context_length=100,
                                fields=("model", "demand"))
    assert out == "gpt-5.4"


def test_demand_never_raises_on_reader_error(monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("clock exploded")

    monkeypatch.setattr("gateway.provider_demand.demand_text", boom)
    out = format_runtime_footer(model="gpt-5.4", context_tokens=10, context_length=100,
                                fields=("model", "demand"))
    assert out == "gpt-5.4"
