"""Telegram adapter tracks the newest message id per (chat, thread).

A plugin bubble (live-message) whose message id is below the thread's newest id is no longer the
bottom-most message of the chat: the live-message plugin re-posts it below the newer message
(and deletes the old bubble) instead of editing a bubble stuck in the scrollback.
"""

from __future__ import annotations

from types import SimpleNamespace

from plugins.platforms.telegram.adapter import TelegramAdapter


def _adapter():
    return object.__new__(TelegramAdapter)


def test_sent_message_marks_the_thread_newest():
    a = _adapter()
    assert a.newer_message_below("-100", "77", "500") is False
    a._note_sent_messages("-100", {"thread_id": "77"}, SimpleNamespace(success=True, message_id="501", raw_response=None))
    assert a.newer_message_below("-100", "77", "500") is True
    assert a.newer_message_below("-100", "77", "501") is False
    # another thread in the same chat is untouched
    assert a.newer_message_below("-100", "78", "500") is False


def test_split_send_uses_the_highest_chunk_id():
    a = _adapter()
    result = SimpleNamespace(success=True, message_id="502", raw_response={"message_ids": ["502", "503"]})
    a._note_sent_messages("-100", {"thread_id": "77"}, result)
    assert a.newer_message_below("-100", "77", "502") is True
    assert a.newer_message_below("-100", "77", "503") is False


def test_inbound_message_also_moves_the_watermark():
    a = _adapter()
    a._note_thread_message("-100", "78", "700")
    assert a.newer_message_below("-100", "78", "699") is True
    assert a.newer_message_below("-100", "78", "700") is False


def test_failed_sends_and_junk_ids_are_ignored():
    a = _adapter()
    a._note_sent_messages("-100", {"thread_id": "77"}, SimpleNamespace(success=False, message_id="999", raw_response=None))
    a._note_thread_message("-100", "77", "not-a-number")
    assert a.newer_message_below("-100", "77", "500") is False
    assert a.newer_message_below("-100", "77", "abc") is False
