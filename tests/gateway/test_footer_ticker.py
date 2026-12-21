"""Tests for gateway.footer_ticker — the in-place demand countdown on a footer message."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

from gateway import footer_ticker


def _utc(*args):
    return datetime(*args, tzinfo=UTC)


class FakeAdapter:
    def __init__(self):
        self.edits = []

    async def edit_message(self, chat_id, message_id, content, *, finalize=False, metadata=None):
        self.edits.append((chat_id, message_id, content, finalize))
        return SimpleNamespace(success=True)


RENDER_ARGS = {
    "model": "deepseek-v4.1-flash",
    "context_tokens": 30000,
    "context_length": 1000000,
    "provider": "opencode-go",
    "base_url": None,
    "fields": ("model", "plan_usage", "demand"),
}


def _patch_render(monkeypatch, demand_values):
    monkeypatch.setattr("gateway.provider_usage.plan_usage_text", lambda provider, **kw: "1%")
    values = iter(demand_values)
    monkeypatch.setattr("gateway.provider_demand.demand_text",
                        lambda provider, model=None, base_url=None: next(values))


def test_ticker_edits_each_changed_minute_and_stops_at_boundary(monkeypatch):
    monkeypatch.setattr(footer_ticker, "TICK_SECONDS", 0)
    _patch_render(monkeypatch, ["LD(1H 02M)", "LD(1H 01M)", "LD(1H)", "HD(2H)"])
    boundary = _utc(2026, 12, 21, 4, 0)
    nows = iter([_utc(2026, 12, 21, 2, 58), _utc(2026, 12, 21, 2, 59),
                 _utc(2026, 12, 21, 3, 0), _utc(2026, 12, 21, 4, 0)])
    monkeypatch.setattr(footer_ticker, "_now", lambda: next(nows))
    monkeypatch.setattr(footer_ticker, "_demand_boundary", lambda args: boundary)

    adapter = FakeAdapter()

    async def scenario():
        task = footer_ticker.start(adapter, "chat-1", "77", RENDER_ARGS, None)
        assert task is not None
        await task

    asyncio.run(scenario())
    texts = [edit[2] for edit in adapter.edits]
    assert texts == [
        "opencode-go|deepseek-v4.1-flash · 1% · LD(1H 02M)",
        "opencode-go|deepseek-v4.1-flash · 1% · LD(1H 01M)",
        "opencode-go|deepseek-v4.1-flash · 1% · LD(1H)",
        "opencode-go|deepseek-v4.1-flash · 1% · HD(2H)",
    ]
    assert all(edit[1] == "77" and edit[3] is True for edit in adapter.edits)
    assert footer_ticker._TASKS == {}


def test_ticker_skips_unchanged_text(monkeypatch):
    monkeypatch.setattr(footer_ticker, "TICK_SECONDS", 0)
    _patch_render(monkeypatch, ["LD(1H)", "LD(1H)", "HD(2H)"])
    boundary = _utc(2026, 12, 21, 4, 0)
    nows = iter([_utc(2026, 12, 21, 3, 59), _utc(2026, 12, 21, 3, 59, 30),
                 _utc(2026, 12, 21, 4, 0)])
    monkeypatch.setattr(footer_ticker, "_now", lambda: next(nows))
    monkeypatch.setattr(footer_ticker, "_demand_boundary", lambda args: boundary)

    adapter = FakeAdapter()

    async def scenario():
        task = footer_ticker.start(adapter, "chat-1", "77", RENDER_ARGS, None)
        assert task is not None
        await task

    asyncio.run(scenario())
    assert [edit[2] for edit in adapter.edits] == [
        "opencode-go|deepseek-v4.1-flash · 1% · LD(1H)",
        "opencode-go|deepseek-v4.1-flash · 1% · HD(2H)",
    ]


def test_new_footer_in_same_chat_supersedes_previous(monkeypatch):
    monkeypatch.setattr(footer_ticker, "TICK_SECONDS", 0)
    _patch_render(monkeypatch, ["LD(1H)", "HD(2H)"])
    boundary = _utc(2099, 1, 1, 0, 0)
    monkeypatch.setattr(footer_ticker, "_now", lambda: _utc(2026, 12, 21, 3, 0))
    monkeypatch.setattr(footer_ticker, "_demand_boundary", lambda args: boundary)

    async def scenario():
        adapter = FakeAdapter()
        first = footer_ticker.start(adapter, "chat-1", "1", RENDER_ARGS, None)
        second = footer_ticker.start(adapter, "chat-1", "2", RENDER_ARGS, None)
        assert first is not None and second is not None
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert first.cancelled() or first.done()
        second.cancel()
        await asyncio.sleep(0)

    asyncio.run(scenario())
    assert footer_ticker._TASKS == {}


def test_start_is_noop_without_edit_support_or_boundary(monkeypatch):
    class NoEdit:
        pass

    assert footer_ticker.start(NoEdit(), "c", "1", RENDER_ARGS) is None
    monkeypatch.setattr(footer_ticker, "_demand_boundary", lambda args: None)
    assert footer_ticker.start(FakeAdapter(), "c", "1", RENDER_ARGS) is None
    assert footer_ticker.start(FakeAdapter(), "c", None, RENDER_ARGS) is None
