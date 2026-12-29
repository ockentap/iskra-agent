"""The work-loop bundled plugin: turn-end guard + person-like self-wake."""

from __future__ import annotations

import importlib.util
import json
import sys
import time
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[2] / "plugins" / "work-loop"


def _load_package():
    name = "work_loop_template_test"
    spec = importlib.util.spec_from_file_location(
        name, PLUGIN_DIR / "__init__.py", submodule_search_locations=[str(PLUGIN_DIR)]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    sys.modules.pop(name + ".plugin", None)
    sys.modules.pop(name + ".store", None)
    spec.loader.exec_module(module)
    return module


class FakeCtx:
    def __init__(self, **config):
        self.injected = []
        self.config = {"auto": True, "rule": True, "snag": True, "max_auto": 2}
        self.config.update(config)

    def inject_message(self, content, *, session_key=None, origin=None):
        self.injected.append(
            {"content": content, "session_key": session_key, "origin": origin}
        )
        return True

    def session_cwd(self):
        return "/tmp"

    def get_config(self, key, default=None):
        return self.config.get(key, default)


class FakeSessionEnv:
    def __init__(self, monkeypatch, **values):
        for name, value in values.items():
            monkeypatch.setenv("ISKRA_SESSION_" + name, value)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("WORK_LOOP_PROFILE_DIR", str(tmp_path))
    monkeypatch.setenv("WORK_LOOP_STORE", str(tmp_path / "work-loop" / "loops.json"))
    for name in (
        "ISKRA_SESSION_KEY",
        "ISKRA_SESSION_PLATFORM",
        "ISKRA_SESSION_CHAT_ID",
        "ISKRA_SESSION_THREAD_ID",
        "ISKRA_SESSION_CHAT_TYPE",
        "ISKRA_CRON_SESSION",
    ):
        monkeypatch.delenv(name, raising=False)
    _load_package()
    plugin = sys.modules["work_loop_template_test.plugin"]
    plugin._ensure_ticker = lambda ctx, home: None
    return types.SimpleNamespace(plugin=plugin, store=plugin.store, tmp=tmp_path)


def _session(monkeypatch, prof="main"):
    FakeSessionEnv(
        monkeypatch,
        KEY=f"agent:{prof}:telegram:group:-100:111",
        PLATFORM="telegram",
        CHAT_ID="-100",
        THREAD_ID="111",
        CHAT_TYPE="group",
    )


def _history(with_tools=True, user="apply for jobs"):
    rows = [{"role": "user", "content": user}]
    if with_tools:
        rows.append({"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]})
        rows.append({"role": "tool", "content": "ok"})
    rows.append({"role": "assistant", "content": ""})
    return rows


def _post(plugin, ctx, response, *, user="apply for jobs", with_tools=True):
    plugin.handle_post_llm_call(
        ctx,
        {
            "user_message": user,
            "assistant_response": response,
            "conversation_history": _history(with_tools, user),
            "platform": "telegram",
        },
    )


def test_arms_on_next_queue_promise_with_45s_delay(env, monkeypatch):
    _session(monkeypatch)
    ctx = FakeCtx()
    before = time.time()
    _post(
        env.plugin,
        ctx,
        "Submitted 3. **Next in the queue:** Mirantis + Svitla external forms, then the rest.",
    )
    recs = env.store.active()
    assert len(recs) == 1
    rec = recs[0]
    assert rec["source"] == "promise" and rec["state"] == "armed"
    assert rec["wakes"] == 0 and rec["max_auto"] == 2
    assert 43 <= rec["next_run_at"] - before <= 47
    assert rec["session_key"].endswith(":111")
    assert "Next in the queue" in rec["task"]


def test_quoted_or_asked_phrases_do_not_arm(env, monkeypatch):
    _session(monkeypatch)
    ctx = FakeCtx()
    _post(env.plugin, ctx, 'Earlier it said "Next in the queue…" and then moved on.')
    assert env.store.active() == []
    _post(env.plugin, ctx, "Next in the queue: Mirantis — want me to continue?")
    assert env.store.active() == []
    _post(env.plugin, ctx, "Say the word and I'll run the remaining applications.")
    assert env.store.active() == []


def test_live_message_or_watch_for_armed_skips(env, monkeypatch):
    _session(monkeypatch)
    ctx = FakeCtx()
    base = env.tmp
    (base / "live-messages").mkdir(parents=True, exist_ok=True)
    (base / "live-messages" / "messages.json").write_text(
        json.dumps(
            {
                "messages": {
                    "lv_test": {
                        "id": "lv_test",
                        "state": "active",
                        "created_at": time.time(),
                        "session_key": "agent:main:telegram:group:-100:111",
                        "platform": "telegram",
                        "chat_id": "-100",
                        "thread_id": "111",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    _post(env.plugin, ctx, "Next in the queue: Mirantis.")
    assert env.store.active() == []
    (base / "live-messages" / "messages.json").write_text(
        json.dumps({"messages": {}}), encoding="utf-8"
    )
    (base / "watch-for").mkdir(parents=True, exist_ok=True)
    (base / "watch-for" / "waiters.json").write_text(
        json.dumps(
            {
                "waiters": {
                    "wf_test": {
                        "id": "wf_test",
                        "state": "armed",
                        "created_at": time.time(),
                        "session_key": "agent:main:telegram:group:-100:111",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    _post(env.plugin, ctx, "Next in the queue: Mirantis.")
    assert env.store.active() == []


def test_stale_armed_watch_for_does_not_silence_the_guard(env, monkeypatch):
    """A battery-discharge waiter armed days ago must not suppress a new promise."""
    _session(monkeypatch)
    ctx = FakeCtx()
    base = env.tmp
    (base / "watch-for").mkdir(parents=True, exist_ok=True)
    (base / "watch-for" / "waiters.json").write_text(
        json.dumps(
            {
                "waiters": {
                    "wf_old": {
                        "id": "wf_old",
                        "state": "armed",
                        "created_at": time.time() - 25 * 3600,
                        "session_key": "agent:main:telegram:group:-100:111",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    _post(env.plugin, ctx, "Next in the queue: Mirantis.")
    recs = env.store.active()
    assert len(recs) == 1 and recs[0]["source"] == "promise"


def test_stale_active_live_message_does_not_silence_the_guard(env, monkeypatch):
    _session(monkeypatch)
    ctx = FakeCtx()
    base = env.tmp
    (base / "live-messages").mkdir(parents=True, exist_ok=True)
    (base / "live-messages" / "messages.json").write_text(
        json.dumps(
            {
                "messages": {
                    "lv_old": {
                        "id": "lv_old",
                        "state": "active",
                        "created_at": time.time() - 2 * 3600,
                        "session_key": "agent:main:telegram:group:-100:111",
                        "platform": "telegram",
                        "chat_id": "-100",
                        "thread_id": "111",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    _post(env.plugin, ctx, "I'll keep working these two.")
    recs = env.store.active()
    assert len(recs) == 1 and recs[0]["source"] == "promise"


@pytest.mark.parametrize(
    "reply",
    [
        "Next: find why the GPU renderer rejects those nodes.",
        "Next: profile only the paint phase on the render thread.",
        "I'll keep digging with those two measurements.",
        "I'll locate the macros used in the hot paths, patch, rebuild, re-measure.",
        "The live progress message will update as files land.",
        "The 7050 benchmark (http live message) is still running.",
        "The live message (lv_682236) tracks the build + bench from ~/job.log.",
        "GNOME Software stays on the cairo fallback until that lands.",
        "Still not fixed — I'll keep digging with those two measurements.",
    ],
)
def test_progress_report_endings_arm_the_guard(env, monkeypatch, reply):
    _session(monkeypatch)
    ctx = FakeCtx()
    _post(env.plugin, ctx, reply)
    recs = env.store.active()
    assert len(recs) == 1 and recs[0]["source"] == "promise"


def test_empty_response_after_tools_arms_a_snag_loop(env, monkeypatch):
    """An interrupted turn (hidden assistant row, tool timeout) must still wake."""
    _session(monkeypatch)
    ctx = FakeCtx()
    _post(env.plugin, ctx, "")
    recs = env.store.active()
    assert len(recs) == 1 and recs[0]["source"] == "snag"
    assert "interrupted" in recs[0]["task"] or "tool timeout" in recs[0]["task"]
    # a plain empty reply that used no tools is not work
    env.store.close(recs[0]["id"], "done")
    _post(env.plugin, ctx, "", with_tools=False)
    assert env.store.active() == []


def test_soon_cron_in_same_topic_skips(env, monkeypatch):
    _session(monkeypatch)
    ctx = FakeCtx()
    base = env.tmp
    (base / "cron").mkdir(parents=True, exist_ok=True)
    soon = (datetime.now(UTC) + timedelta(seconds=120)).isoformat()
    (base / "cron" / "jobs.json").write_text(
        json.dumps(
            {
                "jobs": [
                    {
                        "id": "job1",
                        "enabled": True,
                        "origin": {
                            "platform": "telegram",
                            "chat_id": "-100",
                            "thread_id": "111",
                        },
                        "next_run_at": soon,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    _post(env.plugin, ctx, "Next in the queue: Mirantis.")
    assert env.store.active() == []


def test_in_progress_todo_arms_without_a_promise(env, monkeypatch):
    _session(monkeypatch)
    ctx = FakeCtx()
    base = env.tmp
    (base / "todos").mkdir(parents=True, exist_ok=True)
    (base / "todos" / "todos.json").write_text(
        json.dumps(
            {
                "items": [
                    {
                        "id": 7,
                        "text": "Apply to the remaining 12 jobs",
                        "status": "in_progress",
                        "scope": "telegram:-100:111",
                        "updated": "2026-12-24T13:00:00+01:00",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    _post(env.plugin, ctx, "Batch one done, three submitted.")
    recs = env.store.active()
    assert len(recs) == 1 and recs[0]["source"] == "todo"
    assert "Apply to the remaining 12 jobs" in recs[0]["task"]


def test_snag_arms_unless_fixed(env, monkeypatch):
    _session(monkeypatch)
    ctx = FakeCtx()
    _post(env.plugin, ctx, "I couldn't reach the device — permission denied.")
    recs = env.store.active()
    assert len(recs) == 1 and recs[0]["source"] == "snag"
    env.store.close(recs[0]["id"], "done")
    _post(env.plugin, ctx, "I couldn't reach the device, but I fixed the permission denied issue.")
    assert env.store.active() == []


def test_wake_cycle_progresses_then_caps(env, monkeypatch):
    _session(monkeypatch)
    ctx = FakeCtx()
    _post(env.plugin, ctx, "Next in the queue: Mirantis + Svitla.")
    rec = env.store.active()[0]
    assert env.plugin._fire_record(ctx, rec) == "woke"
    assert ctx.injected and "[work-loop] AUTO-WAKE" in ctx.injected[-1]["content"]
    rec = env.store.get(rec["id"])
    assert rec["state"] == "woke" and rec["wakes"] == 1
    # the wake turn did real work and still promises more -> re-arm quickly
    env.plugin.handle_post_llm_call(
        ctx,
        {
            "user_message": "[work-loop] AUTO-WAKE — your previous turn ended",
            "assistant_response": "Next in the queue: the remaining forms.",
            "conversation_history": _history(True, user="[work-loop] AUTO-WAKE"),
        },
    )
    rec = env.store.get(rec["id"])
    assert rec["state"] == "armed" and rec["wakes"] == 1
    assert env.plugin._fire_record(ctx, rec) == "woke"
    env.plugin.handle_post_llm_call(
        ctx,
        {
            "user_message": "[work-loop] AUTO-WAKE — your previous turn ended",
            "assistant_response": "Next in the queue: still more forms.",
            "conversation_history": _history(True, user="[work-loop] AUTO-WAKE"),
        },
    )
    rec = env.store.get(rec["id"])
    assert rec["state"] == "closed" and rec["finish_reason"] == "capped"
    assert env.store.active() == []


def test_wake_turn_question_closes_as_handoff(env, monkeypatch):
    _session(monkeypatch)
    ctx = FakeCtx()
    _post(env.plugin, ctx, "Next in the queue: Mirantis.")
    rec = env.store.active()[0]
    env.plugin._fire_record(ctx, rec)
    env.plugin.handle_post_llm_call(
        ctx,
        {
            "user_message": "[work-loop] AUTO-WAKE — test",
            "assistant_response": "I need the CV variant: which one should I use?",
            "conversation_history": _history(True, user="[work-loop] AUTO-WAKE"),
        },
    )
    rec = env.store.get(rec["id"])
    assert rec["state"] == "closed" and rec["finish_reason"] == "handoff"


def test_wake_turn_quiet_close(env, monkeypatch):
    _session(monkeypatch)
    ctx = FakeCtx()
    _post(env.plugin, ctx, "Next in the queue: Mirantis.")
    rec = env.store.active()[0]
    env.plugin._fire_record(ctx, rec)
    env.plugin.handle_post_llm_call(
        ctx,
        {
            "user_message": "[work-loop] AUTO-WAKE — test",
            "assistant_response": "All done — the remaining forms are submitted.",
            "conversation_history": _history(True, user="[work-loop] AUTO-WAKE"),
        },
    )
    rec = env.store.get(rec["id"])
    assert rec["state"] == "closed" and rec["finish_reason"] == "done"


def test_user_turn_cancels_pending_record(env, monkeypatch):
    _session(monkeypatch)
    ctx = FakeCtx()
    _post(env.plugin, ctx, "Next in the queue: Mirantis.")
    assert len(env.store.active()) == 1
    _post(env.plugin, ctx, "Sure — here is the answer you asked for.", user="stop, do this instead")
    assert env.store.active() == []
    rec = env.store.list_all()[0]
    assert rec["finish_reason"] == "cancelled"


def test_rule_hook_and_toggles(env, monkeypatch):
    _session(monkeypatch)
    ctx = FakeCtx()
    hook = env.plugin.make_rule_hook(ctx)
    out = hook()
    assert out and "WORK RULE" in out["context"] and "open here" not in out["context"]
    _post(env.plugin, ctx, "Next in the queue: Mirantis.")
    out = hook()
    assert "open here" in out["context"] and "Mirantis" in out["context"]
    ctx.config["rule"] = False
    out = hook()
    assert "open here" in out["context"] and "WORK RULE" not in out["context"]
    monkeypatch.setenv("ISKRA_CRON_SESSION", "1")
    assert hook() is None


def test_cron_session_never_arms(env, monkeypatch):
    _session(monkeypatch)
    monkeypatch.setenv("ISKRA_CRON_SESSION", "1")
    _post(env.plugin, FakeCtx(), "Next in the queue: Mirantis.")
    assert env.store.active() == []


def _write_live_message(base, *, state, finished_at=None, wake_ok=True, wake_attempts=1):
    (base / "live-messages").mkdir(parents=True, exist_ok=True)
    (base / "live-messages" / "messages.json").write_text(
        json.dumps(
            {
                "messages": {
                    "lv_test": {
                        "id": "lv_test",
                        "state": state,
                        "session_key": "agent:main:telegram:group:-100:111",
                        "platform": "telegram",
                        "chat_id": "-100",
                        "thread_id": "111",
                        "finished_at": finished_at,
                        "wake_ok": wake_ok,
                        "wake_attempts": wake_attempts,
                    }
                }
            }
        ),
        encoding="utf-8",
    )


def test_recent_live_message_wake_covers_a_promise(env, monkeypatch):
    """A live message that just woke the session (its wake turn may still be queued behind a
    busy turn) must not be doubled by a work-loop wake armed from the same state."""
    _session(monkeypatch)
    ctx = FakeCtx()
    now = time.time()
    _write_live_message(env.tmp, state="done", finished_at=now - 5)
    _post(env.plugin, ctx, "The extraction live message will wake me the moment it lands. Next in the queue: Mirantis.")
    assert env.store.active() == []

    # the same reply long after that wake is a real open loop again
    _write_live_message(env.tmp, state="done", finished_at=now - (env.plugin.RECENT_WAKE_WINDOW + 60))
    _post(env.plugin, ctx, "Next in the queue: Mirantis.")
    assert len(env.store.active()) == 1


def test_fired_watch_for_wake_also_covers(env, monkeypatch):
    _session(monkeypatch)
    ctx = FakeCtx()
    base = env.tmp
    (base / "watch-for").mkdir(parents=True, exist_ok=True)
    (base / "watch-for" / "waiters.json").write_text(
        json.dumps(
            {
                "waiters": {
                    "wf_test": {
                        "id": "wf_test",
                        "state": "fired",
                        "session_key": "agent:main:telegram:group:-100:111",
                        "platform": "telegram",
                        "chat_id": "-100",
                        "thread_id": "111",
                        "fired_at": time.time() - 10,
                        "wake_ok": True,
                        "wake_attempts": 1,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    _post(env.plugin, ctx, "Next in the queue: Mirantis.")
    assert env.store.active() == []


def test_firing_a_work_loop_record_ignores_a_recent_other_wake(env, monkeypatch):
    """An explicit wake-turn re-arm still fires even if a live message woke recently."""
    _session(monkeypatch)
    ctx = FakeCtx()
    _post(env.plugin, ctx, "Next in the queue: Mirantis.")
    rec = env.store.active()[0]
    _write_live_message(env.tmp, state="done", finished_at=time.time() - 5)
    assert env.plugin._fire_record(ctx, rec) == "woke"


def test_wake_prefers_session_key_then_origin(env, monkeypatch):
    _session(monkeypatch)
    ctx = FakeCtx()
    _post(env.plugin, ctx, "Next in the queue: Mirantis.")
    rec = env.store.active()[0]
    ok, _ = env.plugin._wake(ctx, rec, "hello")
    assert ok is True and ctx.injected[-1]["session_key"] == rec["session_key"]
    ctx.injected.clear()
    ctx.inject_message = lambda content, *, session_key=None, origin=None: (
        ctx.injected.append(
            {"content": content, "session_key": session_key, "origin": origin}
        )
        or origin is not None
    )
    ok, _ = env.plugin._wake(ctx, rec, "hello")
    assert ok is True and ctx.injected[-1]["origin"] == {
        "platform": "telegram",
        "chat_id": "-100",
        "chat_type": "group",
        "thread_id": "111",
    }


def test_wake_text_is_person_like_and_not_a_poll(env):
    text = env.plugin.build_wake_text(
        {"id": "wl_x", "task": "Next in the queue: Mirantis", "source": "promise",
         "wakes": 1, "max_auto": 2}
    )
    assert "AUTO-WAKE" in text and "not a message from the user" in text
    assert "Open loop:" in text and "Mirantis" in text
    assert "Do not ask the user to say" in text
    assert "Auto-continue 2/2" in text
    snag = env.plugin.build_wake_text(
        {"id": "wl_y", "task": "permission denied", "source": "snag", "wakes": 0, "max_auto": 2}
    )
    assert "A snag is not a stop" in snag and "genuinely different route" in snag


def test_workloop_command_list_and_close(env, monkeypatch):
    _session(monkeypatch)
    ctx = FakeCtx()
    _post(env.plugin, ctx, "Next in the queue: Mirantis.")
    rec = env.store.active()[0]
    listed = env.plugin.workloop_command("list")
    assert rec["id"] in listed and "Mirantis" in listed
    closed = env.plugin.workloop_command("close " + rec["id"][:5])
    assert "closed" in closed
    assert env.store.get(rec["id"])["state"] == "cancelled"


def test_fallback_when_wake_never_gets_a_reply(env, monkeypatch):
    _session(monkeypatch)
    ctx = FakeCtx()
    _post(env.plugin, ctx, "Next in the queue: Mirantis.")
    rec = env.store.active()[0]
    assert env.plugin._fire_record(ctx, rec) == "woke"
    rec = env.store.get(rec["id"])
    rec["next_run_at"] = time.time() - 1
    assert env.plugin._fire_record(ctx, rec) == "woke"
    rec = env.store.get(rec["id"])
    assert rec["wakes"] == 2
    rec["next_run_at"] = time.time() - 1
    assert env.plugin._fire_record(ctx, rec) == "capped"
    assert env.store.get(rec["id"])["finish_reason"] == "capped"


def test_delivery_retry_then_give_up(env, monkeypatch):
    _session(monkeypatch)
    ctx = FakeCtx()
    ctx.inject_message = lambda content, *, session_key=None, origin=None: False
    _post(env.plugin, ctx, "Next in the queue: Mirantis.")
    rec = env.store.active()[0]
    assert env.plugin._fire_record(ctx, rec) == "retry"
    rec = env.store.get(rec["id"])
    assert rec["state"] == "armed" and rec["wake_attempts"] == 1
    for _ in range(4):
        rec = env.store.get(rec["id"])
        rec["next_run_at"] = 0
        result = env.plugin._fire_record(ctx, rec)
    assert result == "closed"
    assert env.store.get(rec["id"])["finish_reason"] == "max_delivery"


def test_any_auto_wake_counts_as_wake_turn(env):
    assert env.plugin._is_wake_message(
        "[Ockentap] [live-message] AUTO-WAKE — your own live message finished; this is not a message from the user."
    )
    assert env.plugin._is_wake_message(
        "[Ockentap] [watch_for] AUTO-WAKE — your own watcher fired; this is not a message from the user."
    )
    assert env.plugin._is_wake_message(
        "[work-loop] AUTO-WAKE — your previous turn ended with work still open; this is not a message from the user."
    )
    assert not env.plugin._is_wake_message("[Ockentap] What does AUTO-WAKE mean in the config?")


def test_live_message_wake_turn_without_a_record_still_arms_a_promise(env, monkeypatch):
    """A live-message wake turn with no work-loop record must arm when its reply promises more.

    The live message that woke this turn is NOT another queued wake — it just ran.
    """
    _session(monkeypatch)
    ctx = FakeCtx()
    _write_live_message(env.tmp, state="done", finished_at=time.time() - 5)
    plugin = env.plugin
    plugin.handle_post_llm_call(
        ctx,
        {
            "user_message": "[Ockentap] [live-message] AUTO-WAKE — your own live message finished; this is not a message from the user.",
            "assistant_response": "The build finished. Next I'll check whether GSK has reusable-object pools.",
            "conversation_history": _history(True, user="[Ockentap] [live-message] AUTO-WAKE — your own live message finished; this is not a message from the user."),
            "platform": "telegram",
        },
    )
    recs = env.store.active()
    assert len(recs) == 1 and recs[0]["source"] == "promise"


@pytest.mark.parametrize(
    "reply",
    [
        "Next I'll check whether GSK has reusable-object/pool behaviour.",
        "Next on the list is the cfree 21.5 % finding — GSK's per-frame allocation churn.",
        "Looking at libhybris wayland_window.cpp now to see exactly what queueBuffer waits on.",
        "Checking the fence path now to see which sync fd arrives first.",
        "Next concrete step: attack the work-per-frame itself.",
        "The state is restored; with the next open lead being the GPU/fence picture.",
        "I'll use a gdb breakpoint on malloc during a scroll to capture the backtrace.",
    ],
)
def test_next_step_report_endings_arm_the_guard(env, monkeypatch, reply):
    _session(monkeypatch)
    ctx = FakeCtx()
    _post(env.plugin, ctx, reply)
    recs = env.store.active()
    assert len(recs) == 1 and recs[0]["source"] == "promise"


def test_rhetorical_question_mark_mid_reply_is_not_a_handoff(env, monkeypatch):
    """A `?` inside a parenthetical must not turn a 'Next step' reply into a handoff."""
    _session(monkeypatch)
    ctx = FakeCtx()
    reply = (
        "Next step: find out why Mesa/LLVM is loaded in the process "
        "(who dlopen`s it — GNOME Software's gs-plugin-* or webkit? GTK's GL probe? "
        "— check lsof at runtime) — if there's a software-GL fallback in the path, "
        "that's a real bug to fix."
    )
    _post(env.plugin, ctx, reply)
    recs = env.store.active()
    assert len(recs) == 1 and recs[0]["source"] == "promise"


def test_closing_question_is_still_a_handoff(env, monkeypatch):
    _session(monkeypatch)
    ctx = FakeCtx()
    _post(env.plugin, ctx, "I checked the logs. Is the phone connected?")
    assert env.store.active() == []


@pytest.mark.parametrize(
    "reply",
    [
        "Next after it succeeds: install the fresh flatpak debs and measure.",
        "When the build finishes: relaunch Software and swipe.",
        "when it wakes I'll unlock, compile the harness into ~/bin, launch and measure.",
        "lv_f621fb waits for phosh to be active, then I check Wi-Fi, unlock, relaunch, measure.",
        "Everything else is in place for the test as soon as it unlocks.",
        "the chain will do Wi-Fi fix then launch then swipe.",
        "next I'd instrument that growth to see whether it costs frames.",
        "Let me see what's left in the profile with the patch in.",
        "when done: relaunch with shim + release lib, measure intervals.",
    ],
)
def test_more_next_step_endings_arm_the_guard(env, monkeypatch, reply):
    _session(monkeypatch)
    ctx = FakeCtx()
    _post(env.plugin, ctx, reply)
    recs = env.store.active()
    assert len(recs) == 1 and recs[0]["source"] == "promise"
