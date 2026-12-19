"""A rate-limit retry names the provider's reset window on the status line (#26889).

"Rate limited. Waiting 60s" hides the one fact that decides whether to wait or
switch models: a per-minute throttle and a 13-minute plan window look identical
without it. The hint is derived from the same ``reset_at`` the credential pool
uses, so the relative ``resets_in_seconds`` a Codex/ChatGPT usage-limit body
carries must land there too.
"""

import time
from unittest.mock import MagicMock

import pytest

from agent.agent_runtime_helpers import extract_api_error_context
from agent.turn_recovery import compute_error_backoff, reset_hint
from datetime import UTC


def _codex_429(**fields):
    err = Exception("HTTP 429: The usage limit has been reached")
    err.body = {"error": {"type": "usage_limit_reached", "message": "The usage limit has been reached", **fields}}
    return err


def test_relative_resets_in_seconds_becomes_reset_at_when_no_epoch_is_given():
    ctx = extract_api_error_context(_codex_429(resets_in_seconds=756))
    assert abs(ctx["reset_at"] - (time.time() + 756)) < 5
    # An explicit epoch wins over the relative field (same precedence as the credential pool).
    ctx = extract_api_error_context(_codex_429(resets_at=1_900_000_000, resets_in_seconds=756))
    assert ctx["reset_at"] == 1_900_000_000
    # No signal at all → no hint, not a crash.
    assert reset_hint(Exception("HTTP 429")) == "" and reset_hint(_codex_429(resets_in_seconds=-5)) == ""


def test_rate_limit_retry_status_names_the_reset_window():
    agent = MagicMock()
    from agent.status_output import StatusOutputMixin
    for name in ("_emit_diagnostic_wait", "_buffer_diagnostic_status"):
        setattr(agent, name, getattr(StatusOutputMixin, name).__get__(agent))
    agent._client_log_context.return_value = ""

    compute_error_backoff(
        agent, _codex_429(resets_in_seconds=756), retry_count=1, max_retries=3,
        is_rate_limited=True, is_zai_coding_overload=False,
        base_url="https://example.test/v1", model="test/model",
    )

    text = agent._buffer_status.call_args.args[0]
    assert "~13m" in text


def test_live_wait_line_names_the_reset_window_too():
    """The buffered line replays only if every retry fails; the line rendered during the wait is
    ``_emit_diagnostic_wait`` → ``_emit_wait_notice``, and it must carry the same hint."""
    agent = MagicMock()
    from agent.status_output import StatusOutputMixin
    for name in ("_emit_diagnostic_wait", "_buffer_diagnostic_status"):
        setattr(agent, name, getattr(StatusOutputMixin, name).__get__(agent))
    agent._client_log_context.return_value = ""

    def run(err):
        compute_error_backoff(
            agent, err, retry_count=1, max_retries=3, is_rate_limited=True, is_zai_coding_overload=False,
            base_url="https://example.test/v1", model="test/model",
        )
        return agent._emit_wait_notice.call_args.args[0]

    live = run(_codex_429(resets_in_seconds=756))
    assert "~13m" in live
    # No reset known → no reset window is claimed.
    assert "resets in" not in run(Exception("HTTP 429")).lower()


@pytest.mark.parametrize("headers, expected_seconds", [
    ({"x-ratelimit-reset-requests": "6m0s"}, 360),
    ({"x-ratelimit-reset-tokens": "1.5s"}, 1.5),
    ({"x-ratelimit-reset-requests": "20ms"}, 0.02),
    ({"anthropic-ratelimit-requests-reset": None}, 900),  # filled below with now+900 ISO-8601 'Z'
    ({"retry-after": "30", "x-ratelimit-reset-requests": "6m0s"}, 30),  # Retry-After still wins
])
def test_vendor_reset_headers_feed_reset_at(headers, expected_seconds):
    from datetime import datetime, timedelta, timezone
    if "anthropic-ratelimit-requests-reset" in headers:
        when = datetime.now(UTC) + timedelta(seconds=900)
        headers["anthropic-ratelimit-requests-reset"] = when.strftime("%Y-%m-%dT%H:%M:%SZ")
    err = Exception("HTTP 429: rate limit")
    err.response = MagicMock(headers=headers)
    assert abs(extract_api_error_context(err)["reset_at"] - (time.time() + expected_seconds)) < 5
    # A reset already in the past is ignored rather than reported as "resets in ~0s".
    past = Exception("HTTP 429")
    past.response = MagicMock(headers={"anthropic-ratelimit-tokens-reset": "2020-01-01T00:00:00Z"})
    assert "reset_at" not in extract_api_error_context(past)


def _unified_headers(status, five_hours, seven_days=None):
    from datetime import UTC, datetime, timedelta

    def iso(seconds):
        return (datetime.now(UTC) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")

    headers = {"anthropic-ratelimit-unified-status": status}
    headers["anthropic-ratelimit-unified-5h-reset"] = five_hours if isinstance(five_hours, str) else iso(five_hours)
    if seven_days is not None:
        headers["anthropic-ratelimit-unified-7d-reset"] = seven_days if isinstance(seven_days, str) else iso(seven_days)
    return headers


def _account_429(headers):
    """Anthropic's account-level 429 carrying the reporter's exact body (#131360)."""
    err = Exception(
        "Error code: 429 - {\"error\": {\"type\": \"rate_limit_error\", "
        "\"message\": \"This request would exceed your account's rate limit.\"}}"
    )
    err.response = MagicMock(headers=headers)
    return err


def test_unified_reset_headers_feed_reset_at_only_when_the_account_is_blocked():
    """The status gate is the contract: a reporter's watcher probed an account whose
    unified status said ``allowed`` (0.35 five-hour utilisation) and it served requests
    within seconds — so the resets only size a bench when the status says blocked.
    """
    # Both windows carry a reset; the bench follows the earliest one that is still ahead.
    blocked = _account_429(_unified_headers("blocked", 600, 86400))
    assert abs(extract_api_error_context(blocked)["reset_at"] - (time.time() + 600)) < 5

    seven_day_only = _account_429(_unified_headers("blocked", "2020-01-01T00:00:00Z", 86400))
    assert abs(extract_api_error_context(seven_day_only)["reset_at"] - (time.time() + 86400)) < 5

    # Allowed means the 429 was some other limit; the unified windows say nothing about it.
    allowed = _account_429(_unified_headers("allowed", 600))
    assert "reset_at" not in extract_api_error_context(allowed)

    # Retry-After outranks the unified pair, same as it outranks every other header.
    with_retry_after = _account_429({**_unified_headers("blocked", 600), "retry-after": "30"})
    assert abs(extract_api_error_context(with_retry_after)["reset_at"] - (time.time() + 30)) < 5


# ---------------------------------------------------------------------------
# A 429 whose text names its own short reset ("Please retry in 34s") — Gemini's RPM throttle
# travels in the message, not a Retry-After header: the retry waits that out; a long plan
# window (> RESET_HINT_WAIT_CAP_S) still keeps the short jittered probes.
# ---------------------------------------------------------------------------

def _gemini_429(message: str):
    err = Exception(message)
    err.status_code = 429
    return err


def _backoff_agent():
    agent = MagicMock()
    from agent.status_output import StatusOutputMixin
    for name in ("_emit_diagnostic_wait", "_buffer_diagnostic_status"):
        setattr(agent, name, getattr(StatusOutputMixin, name).__get__(agent))
    agent._client_log_context.return_value = ""
    return agent


def test_rate_limit_text_retry_hint_is_waited_out():
    agent = _backoff_agent()
    err = _gemini_429(
        "Gemini HTTP 429 (RESOURCE_EXHAUSTED): You exceeded your current quota, please check your "
        "plan and billing details. * Quota exceeded for metric: "
        "generativelanguage.googleapis.com/generate_content_free_tier_requests, limit: 15, "
        "model: gemini-helium\nPlease retry in 34.095s."
    )
    wait = compute_error_backoff(
        agent, err, retry_count=1, max_retries=3, is_rate_limited=True, is_zai_coding_overload=False,
        base_url="https://generativelanguage.googleapis.com/v1beta", model="gemini-helium",
    )
    assert wait == pytest.approx(34.095)
    assert "34" in agent._emit_wait_notice.call_args.args[0]


def test_long_plan_window_in_text_is_not_waited_out():
    """A daily/monthly cap ("Please retry in 20h") keeps the short probes — never a 20h sleep."""
    agent = _backoff_agent()
    err = _gemini_429("Gemini HTTP 429 (RESOURCE_EXHAUSTED): Quota exceeded. Please retry in 20h.")
    wait = compute_error_backoff(
        agent, err, retry_count=1, max_retries=3, is_rate_limited=True, is_zai_coding_overload=False,
        base_url="https://generativelanguage.googleapis.com/v1beta", model="gemini-helium",
    )
    assert wait == 0.0  # the jittered backoff, zeroed by the tests/agent cheap-backoff fixture


def test_wrapper_retry_after_attribute_feeds_the_wait():
    """A provider wrapper that decoded a structured hint (Google RetryInfo) into ``error.retry_after``
    is read by the retry-wait reader."""
    from agent.retry_utils import provider_retry_after_seconds

    err = _gemini_429("Gemini HTTP 429 (RESOURCE_EXHAUSTED): Quota exceeded.")
    err.retry_after = 35.0
    assert provider_retry_after_seconds(err) == 35.0
    assert provider_retry_after_seconds(_gemini_429("Gemini HTTP 429 (RESOURCE_EXHAUSTED): Quota exceeded.")) is None


def test_gemini_message_retry_hint_feeds_the_classifier_reset():
    """The google plugin appends Google's structured RetryInfo wait in the "Please retry in Ns"
    text grammar; the classifier parses that into reset_at (the deferred-fallback check reads it)."""
    from agent.error_classifier import classify_api_error

    err = _gemini_429(
        "Gemini HTTP 429 (RESOURCE_EXHAUSTED): You exceeded your current quota. Please retry in 35s."
    )
    verdict = classify_api_error(
        err, provider="gemini", model="gemini-helium",
        base_url="https://generativelanguage.googleapis.com/v1beta",
    )
    assert verdict.reason.value == "rate_limit" and verdict.retryable is True
    assert abs(verdict.error_context["reset_at"] - (time.time() + 35)) < 5
