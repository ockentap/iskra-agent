"""Unit tests for gateway.provider_demand — the footer's fixed peak/off-peak clock."""

from __future__ import annotations

from datetime import UTC, datetime

from gateway.provider_demand import demand_state, demand_text, schedule_for


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=UTC)


# 2026-12-19 is a Saturday; 2026-12-21 is a Monday; 2027-01-01 is a Friday (CN holiday).
def test_deepseek_weekday_peak_and_boundaries():
    assert demand_text("deepseek", model="deepseek-flash", now=utc(2026, 12, 21, 2, 0)) == "HD(2H)"
    assert demand_text("deepseek", model="deepseek-flash", now=utc(2026, 12, 21, 5, 0)) == "LD(1H)"
    assert demand_text("deepseek", model="deepseek-flash", now=utc(2026, 12, 21, 7, 0)) == "HD(3H)"


def test_deepseek_weekend_until_monday_peak():
    # Sat 09:52 UTC -> Monday 01:00 UTC is 39h08m away.
    assert demand_text("deepseek", model="deepseek-flash", now=utc(2026, 12, 19, 9, 52)) == "LD(39H 08M)"


def test_minute_resolution_counts_down():
    # 03:40 -> 04:00 is 20 minutes: minutes round up, so a partial minute still shows 1M.
    assert demand_text("deepseek", model="deepseek-flash", now=utc(2026, 12, 21, 3, 40)) == "HD(20M)"
    assert demand_text("deepseek", model="deepseek-flash", now=utc(2026, 12, 21, 3, 40, 30)) == "HD(20M)"
    assert demand_text("deepseek", model="deepseek-flash", now=utc(2026, 12, 21, 3, 40, 1)) == "HD(20M)"
    assert demand_text("deepseek", model="deepseek-flash", now=utc(2026, 12, 21, 3, 59, 30)) == "HD(1M)"
    # 130 minutes left -> 2H 10M.
    assert demand_text("deepseek", model="deepseek-flash", now=utc(2026, 12, 21, 1, 50)) == "HD(2H 10M)"


def test_cn_holiday_is_off_peak_all_day():
    # Friday 2027-01-01 02:00 UTC would be inside the peak window on a normal Friday.
    assert demand_text("deepseek", model="deepseek-flash", now=utc(2027, 1, 1, 2, 0)) == "LD(71H)"


def test_minimax_mplan_deepseek_flash_follows_deepseek_hours():
    out = demand_text("custom", model="DeepSeek-Flash", base_url="https://api.minimax.io/v1",
                      now=utc(2026, 12, 19, 9, 52))
    assert out == "LD(39H 08M)"
    out = demand_text("custom", model="DeepSeek-Flash", base_url="https://api.minimax.io/v1",
                      now=utc(2026, 12, 21, 7, 0))
    assert out == "HD(3H)"


def test_minimax_mplan_other_models_have_no_window():
    assert demand_text("custom", model="MiniMax-M4", base_url="https://api.minimax.io/v1",
                       now=utc(2026, 12, 21, 2, 0)) == ""


def test_qwen_lane_uses_utc8_clock():
    # Monday 02:00 UTC = 10:00 Asia/Shanghai -> inside 09:00-12:00 peak.
    assert demand_text("custom:qwen", model="qwen3.8-max", now=utc(2026, 12, 21, 2, 0)) == "HD(2H)"
    # 05:00 UTC = 13:00 CST -> the 12:00-14:00 off-peak gap.
    assert demand_text("custom:qwen", model="qwen3.8-max", now=utc(2026, 12, 21, 5, 0)) == "LD(1H)"
    # Sunday is off-peak all day; the next peak is Monday 01:00Z.
    assert demand_text("custom:qwen", model="glm-5.3", now=utc(2026, 12, 20, 1, 0)) == "LD(24H)"


def test_stepfun_peak_applies_to_step5_only():
    assert demand_text("custom:stepfun-step-plan", model="step-5", now=utc(2026, 12, 21, 2, 0)) == "HD(2H)"
    assert demand_text("custom:stepfun-step-plan", model="step-5-preview", now=utc(2026, 12, 21, 2, 0)) == "HD(2H)"
    assert demand_text("custom:stepfun-step-plan", model="step-3.5-flash", now=utc(2026, 12, 21, 2, 0)) == ""


def test_opencode_go_deepseek_models_carry_the_2x_window():
    # Same weekday UTC clock as DeepSeek (01:00-04:00 and 06:00-10:00), for the three DeepSeek ids.
    for model in ("deepseek-v4.1-flash", "deepseek-v4.1-flash-fast", "deepseek-v4-pro"):
        assert demand_text("opencode-go", model=model, now=utc(2026, 12, 21, 2, 0)) == "HD(2H)"
        assert demand_text("opencode-go", model=model, now=utc(2026, 12, 21, 5, 0)) == "LD(1H)"
        assert demand_text("opencode-go", model=model, now=utc(2026, 12, 20, 1, 0)) == "LD(24H)"
    # The endpoint's multiplier conditions list no holiday carve-out -> still peak on a CN holiday.
    assert demand_text("opencode-go", model="deepseek-v4.1-flash", now=utc(2027, 1, 1, 2, 0)) == "HD(2H)"
    # Non-DeepSeek models on the lane have no published window.
    assert demand_text("opencode-go", model="kimi-k3", now=utc(2026, 12, 21, 2, 0)) == ""


def test_lane_without_published_window_is_blank():
    assert demand_text("custom:opencode-free-local", model="big-pickle") == ""
    assert demand_text("nvidia-nim", model="nvidia/nemotron-3-ultra-550b-a55b") == ""
    assert demand_text(None) == ""


def test_schedule_lookup_by_lane_and_model():
    assert schedule_for("deepseek", "deepseek-flash") is not None
    assert schedule_for("custom:qwen", "glm-5.3") is not None
    assert schedule_for("custom", "DeepSeek-Flash", "https://api.minimax.io/v1") is not None
    assert schedule_for("deepseek", "deepseek-v4-pro") is not None
    assert schedule_for("opencode-go", "deepseek-v4.1-flash") is not None
    assert schedule_for("opencode-go", "kimi-k3") is None
    assert schedule_for("minimax-mplan", "MiniMax-M4") is None
    assert schedule_for("nvidia-nim", "nvidia/nemotron-3-ultra-550b-a55b") is None


def test_state_reports_peak_and_next_boundary():
    peak, boundary = demand_state("deepseek", "deepseek-flash", now=utc(2026, 12, 21, 7, 0))
    assert peak is True
    assert boundary == utc(2026, 12, 21, 10, 0)
