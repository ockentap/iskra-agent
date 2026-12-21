"""Fixed peak / off-peak demand windows for the footer's ``demand`` field.

Providers publish the hours when a call costs full price (peak / high demand) and when it
is discounted or drawn at a lower rate (off-peak / low demand).  Those windows are static
clock rules, so the state is computed from UTC at render time — no polling job, no API
call, and the label flips exactly at the published boundary.

Schedules (verified against the provider docs, 2026-12-19):

* DeepSeek — peak 01:00-04:00 and 06:00-10:00 UTC, Mon-Fri, excluding Chinese public
  holidays (https://api-docs.deepseek.com/quick_start/pricing).  Applies to the
  ``deepseek`` provider and to DeepSeek V4.1 Flash served through the MiniMax M Plan lane,
  which mirrors DeepSeek's own off-peak hours (50% off the plan quota):
  https://platform.minimax.io/docs/m-plan/off-peak-offer
* QwenCloud Token Plan (``qwen`` lanes) — peak 09:00-12:00 and 14:00-18:00 UTC+8, Mon-Fri;
  weekends and Chinese public holidays are off-peak all day
  (https://docs.bailian.console.aliyun.com/en/model-studio/token-plan-personal-overview).
* StepFun Step Plan — the same UTC+8 peak window for Step 5 (``step-5`` /
  ``step-5-preview``, 2x credits); other models are not peak-priced
  (https://platform.stepfun.ai/docs/en/step-plan/overview).
* OpenCode Go — the three DeepSeek entries (``deepseek-v4.1-flash``,
  ``deepseek-v4.1-flash-fast``, ``deepseek-v4-pro``) carry a 2x multiplier for weekday
  UTC 01:00-04:00 and 06:00-10:00 (the models endpoint's own conditions, no holiday
  carve-out): https://opencode.ai/zen/go/v1/models

A lane with no published window renders nothing and the footer field disappears.  The
footer message itself ticks: ``gateway/footer_ticker.py`` re-renders it in place until the
window boundary passes.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Optional

_MON_FRI: tuple[int, ...] = (0, 1, 2, 3, 4)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Window:
    """Peak window in the provider's fixed UTC offset: [start, end) minutes of a local day."""

    days: tuple[int, ...]
    start: int
    end: int


@dataclass(frozen=True)
class _Schedule:
    """A provider's peak clock plus the all-day off-peak holidays it observes."""

    offset_minutes: int
    windows: tuple[_Window, ...]
    holidays: frozenset[str] = frozenset()


def _span(first: str, last: str) -> set[str]:
    """ISO dates from *first* through *last*, inclusive."""
    day = date.fromisoformat(first)
    end = date.fromisoformat(last)
    out: set[str] = set()
    while day <= end:
        out.add(day.isoformat())
        day += timedelta(days=1)
    return out


# China's announced public-holiday breaks (State Council notice for 2027, published
# 2026-11-06).  Weekends inside the spans are off-peak anyway; the weekday dates are what
# turn a peak day into an off-peak one on DeepSeek / QwenCloud / StepFun.
_CN_HOLIDAYS: frozenset[str] = frozenset(
    _span("2027-01-01", "2027-01-03")   # New Year's Day
    | _span("2027-02-05", "2027-02-13")  # Spring Festival
    | _span("2027-04-03", "2027-04-05")  # Qingming
    | _span("2027-05-01", "2027-05-05")  # Labour Day
    | _span("2027-06-09", "2027-06-09")  # Dragon Boat
    | _span("2027-09-15", "2027-09-15")  # Mid-Autumn
    | _span("2027-10-01", "2027-10-07")  # National Day
)

_DEEPSEEK_PEAK = _Schedule(
    0,
    (_Window(_MON_FRI, 1 * 60, 4 * 60), _Window(_MON_FRI, 6 * 60, 10 * 60)),
    holidays=_CN_HOLIDAYS,
)

# 09:00-12:00 and 14:00-18:00 Asia/Shanghai == 01:00-04:00 and 06:00-10:00 UTC.
_CN_PEAK = _Schedule(
    8 * 60,
    (_Window(_MON_FRI, 9 * 60, 12 * 60), _Window(_MON_FRI, 14 * 60, 18 * 60)),
    holidays=_CN_HOLIDAYS,
)

# OpenCode Go: the models endpoint (https://opencode.ai/zen/go/v1/models, checked 2026-12-21)
# carries a 2x multiplier during the same weekday UTC 01:00-04:00 and 06:00-10:00 windows on
# DeepSeek entries only; the conditions have no holiday carve-out, so none is applied here.
_OPENCODE_GO_PEAK = _Schedule(
    0,
    (_Window(_MON_FRI, 1 * 60, 4 * 60), _Window(_MON_FRI, 6 * 60, 10 * 60)),
)

# provider slug -> {model (lowercase, vendor prefix dropped): schedule}; "*" is the lane's
# default, absent when only one model on the lane carries the published window.
_SCHEDULES: dict[str, dict[str, _Schedule]] = {
    "deepseek": {"*": _DEEPSEEK_PEAK},
    # MiniMax M Plan: DeepSeek V4.1 Flash gets 50% off during DeepSeek's official off-peak
    # hours; the MiniMax language models' own 50% off offer is MiniMax Code only.
    "minimax-mplan": {"deepseek-flash": _DEEPSEEK_PEAK},
    "qwen": {"*": _CN_PEAK},
    # Step Plan peak-hour deduction: Step 5 (Preview included) only.
    "stepfun-step-plan": {"step-5": _CN_PEAK, "step-5-preview": _CN_PEAK},
    # OpenCode Go 2x peak multiplier: the three DeepSeek entries only.
    "opencode-go": {
        "deepseek-v4.1-flash": _OPENCODE_GO_PEAK,
        "deepseek-v4.1-flash-fast": _OPENCODE_GO_PEAK,
        "deepseek-v4-pro": _OPENCODE_GO_PEAK,
    },
}


def _model_key(model: Optional[str]) -> str:
    return str(model or "").rsplit("/", 1)[-1].strip().lower()


def _lane_slug(provider: Optional[str], model: Optional[str], base_url: Optional[str]) -> str:
    """Resolve the lane the same way the footer's ``provider|model`` prefix does."""
    try:
        from gateway.provider_usage import is_minimax_lane
    except Exception:
        logger.debug("provider_usage import failed for lane lookup", exc_info=True)
    else:
        if is_minimax_lane(provider, model, base_url):
            return "minimax-mplan"
    slug = str(provider or "").strip().lower()
    if slug.startswith("custom:"):
        slug = slug.split(":", 1)[1].strip()
    return slug


def schedule_for(provider: Optional[str], model: Optional[str] = None,
                 base_url: Optional[str] = None) -> Optional[_Schedule]:
    """The published schedule for the serving lane/model, or ``None`` when there is none."""
    entry = _SCHEDULES.get(_lane_slug(provider, model, base_url))
    if not entry:
        return None
    return entry.get(_model_key(model)) or entry.get("*")


def _peak_intervals(schedule: _Schedule, now: datetime) -> list[tuple[datetime, datetime]]:
    """Peak intervals (start_utc, end_utc) around *now*."""
    offset = timedelta(minutes=schedule.offset_minutes)
    local_day = (now + offset).date()
    out: list[tuple[datetime, datetime]] = []
    for shift in range(-1, 8):
        day = local_day + timedelta(days=shift)
        if day.isoformat() in schedule.holidays:
            continue
        midnight = datetime(day.year, day.month, day.day, tzinfo=UTC)
        for window in schedule.windows:
            if day.weekday() not in window.days:
                continue
            start = midnight + timedelta(minutes=window.start) - offset
            end = midnight + timedelta(minutes=window.end) - offset
            if end > now:
                out.append((start, end))
    return out


def _time_left_text(now: datetime, when: datetime) -> str:
    """Remaining time to the boundary at minute resolution (minutes round up, never 0 while time
    remains): ``39H``, ``39H 08M``, ``45M``."""
    minutes = max(1, math.ceil((when - now).total_seconds() / 60.0))
    hours, mins = divmod(minutes, 60)
    if hours and mins:
        return f"{hours}H {mins:02d}M"
    if hours:
        return f"{hours}H"
    return f"{mins}M"


def demand_state(provider: Optional[str], model: Optional[str] = None,
                 base_url: Optional[str] = None,
                 now: Optional[datetime] = None) -> Optional[tuple[bool, Optional[datetime]]]:
    """``(is_peak, next_boundary_utc)`` for the lane, or ``None`` without a published window."""
    schedule = schedule_for(provider, model, base_url)
    if schedule is None:
        return None
    if now is None:
        now = datetime.now(UTC)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    now = now.astimezone(UTC)
    intervals = _peak_intervals(schedule, now)
    is_peak = any(start <= now < end for start, end in intervals)
    boundaries = sorted({edge for start, end in intervals for edge in (start, end) if edge > now})
    return is_peak, (boundaries[0] if boundaries else None)


def demand_text(provider: Optional[str], model: Optional[str] = None,
                base_url: Optional[str] = None,
                now: Optional[datetime] = None) -> str:
    """``LD(39H)`` / ``HD(2H 15M)`` — low/high demand and time left in the window, or ``\"\"``."""
    if now is None:
        now = datetime.now(UTC)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    now = now.astimezone(UTC)
    state = demand_state(provider, model, base_url, now=now)
    if state is None:
        return ""
    is_peak, boundary = state
    label = "HD" if is_peak else "LD"
    if boundary is None:
        return label
    return f"{label}({_time_left_text(now, boundary)})"
