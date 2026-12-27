"""The "⏳ Working — N min" heartbeat carries its progress bar at the bottom.

The heartbeat bubble is what the chat shows while a turn runs long. Like a live_message it
now ends with a bar line for the one progress figure the turn has: iteration N/M.
"""

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace

import gateway.run as gateway_run
from gateway.config import Platform
from gateway.platforms.base import SendResult
from gateway.run_turn_progress import heartbeat_progress_bar
from gateway.session import SessionSource
from gateway.turn_context import TurnContext

SESSION = "agent:main:telegram:dm:111"


def test_heartbeat_progress_bar_formats_iterations():
    line = heartbeat_progress_bar({"api_call_count": 28, "max_iterations": 500})
    assert line == "█" + "░" * 15 + " 6% · iteration 28/500"
    assert heartbeat_progress_bar({"api_call_count": 250, "max_iterations": 500}) == (
        "█" * 8 + "░" * 8 + " 50% · iteration 250/500"
    )
    # the unlimited cap (sys.maxsize sentinel) and empty summaries draw no bar
    assert heartbeat_progress_bar({"api_call_count": 28, "max_iterations": sys.maxsize}) == ""
    assert heartbeat_progress_bar({"api_call_count": 0, "max_iterations": 60}) == ""
    assert heartbeat_progress_bar({}) == ""
    assert heartbeat_progress_bar(None) == ""


def test_heartbeat_text_has_bar_at_bottom(monkeypatch):
    monkeypatch.setenv("ISKRA_AGENT_NOTIFY_INTERVAL", "0.01")
    sent = []

    class Adapter:
        connected = True

        async def send(self, chat_id, text, **_kw):
            sent.append(text)
            runner._restart_requested = True  # one heartbeat is enough
            return SendResult(success=True, message_id="hb-1")

        async def edit_message(self, chat_id, message_id, text):
            return SendResult(success=True, message_id=message_id)

    adapter = Adapter()
    runner = object.__new__(gateway_run.GatewayRunner)
    runner._running_agents = {}
    runner._draining = runner._restart_requested = False
    runner._delivery_adapter_for = lambda source: adapter
    activity = {
        "api_call_count": 28, "max_iterations": 500, "current_tool": None,
        "last_activity_desc": "receiving stream response",
    }
    agent = SimpleNamespace(get_activity_summary=lambda: dict(activity))
    runner._running_agents[SESSION] = agent
    source = SessionSource(platform=Platform.TELEGRAM, chat_id="111", chat_type="dm", user_id="111")
    ctx = TurnContext(source=source, session_key=SESSION, user_config={})
    ctx.agent_holder[0] = agent
    disp = SimpleNamespace(
        _display_surface_mode=lambda *a, **k: "on",
        resolve_display_setting=lambda *a, **k: True,
        user_config={}, platform_key="telegram",
    )

    async def scenario():
        await asyncio.wait_for(runner._run_agent_notify_long_running(disp, ctx, [None]), 5)

    asyncio.run(scenario())
    assert sent, "the heartbeat went out"
    lines = sent[0].splitlines()
    assert lines[-1] == "█" + "░" * 15 + " 6% · iteration 28/500"
    assert "Working" in lines[0] and "receiving stream response" in lines[0]
    assert "iteration 28/500" not in lines[0]  # the bar line carries the iteration now
