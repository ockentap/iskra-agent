"""The watch-for bundled plugin: arm a shell check, wake the conversation when it passes."""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[2] / "plugins" / "watch-for"


def _load_package():
    name = "watch_for_template_test"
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
    def __init__(self, *, rule=True):
        self.injected = []
        self.rule = rule

    def inject_message(self, content, *, session_key=None, origin=None):
        self.injected.append({"content": content, "session_key": session_key, "origin": origin})
        return True

    def session_cwd(self):
        return "/tmp"

    def get_config(self, key, default=None):
        if key == "rule":
            return self.rule
        return default


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("WATCH_FOR_PROFILE_DIR", str(tmp_path))
    monkeypatch.setenv("WATCH_FOR_STORE", str(tmp_path / "watch-for" / "waiters.json"))
    monkeypatch.delenv("ISKRA_SESSION_KEY", raising=False)
    monkeypatch.delenv("ISKRA_SESSION_PLATFORM", raising=False)
    monkeypatch.delenv("ISKRA_SESSION_CHAT_ID", raising=False)
    monkeypatch.delenv("ISKRA_SESSION_THREAD_ID", raising=False)
    monkeypatch.delenv("ISKRA_SESSION_CHAT_TYPE", raising=False)
    monkeypatch.delenv("ISKRA_CRON_SESSION", raising=False)
    _load_package()
    plugin = sys.modules["watch_for_template_test.plugin"]
    plugin._ensure_ticker = lambda ctx, home: None  # no background threads in unit tests
    return types.SimpleNamespace(plugin=plugin, store=plugin.store, tmp=tmp_path)


class FakeSessionEnv:
    """Binds ISKRA_SESSION_* for the test process (the gateway binds ContextVars; the helper
    falls back to os.environ outside a gateway)."""

    def __init__(self, monkeypatch, **values):
        for name, value in values.items():
            monkeypatch.setenv("ISKRA_SESSION_" + name, value)


def test_parse_every_and_timeout(env):
    store = env.store
    assert store.parse_every(None) == 15.0
    assert store.parse_every("15s") == 15.0
    assert store.parse_every(4) == 5.0
    assert store.parse_every("2m") == 120.0
    assert store.parse_every("every 30s") == 30.0
    assert store.parse_every(0.1) == store.MIN_EVERY
    with pytest.raises(ValueError):
        store.parse_every("soon")
    assert store.parse_timeout(None) == 2 * 3600.0
    assert store.parse_timeout("30m") == 1800.0
    assert store.parse_timeout("2h") == 7200.0
    assert store.parse_timeout("1h30m") == 5400.0
    assert store.parse_timeout("90") == 90.0
    assert store.parse_timeout("0") == 0.0
    assert store.parse_timeout("none") == 0.0
    with pytest.raises(ValueError):
        store.parse_timeout("later")


def test_set_arm_and_dedupe(env, monkeypatch):
    plugin, store = env.plugin, env.store
    FakeSessionEnv(monkeypatch, KEY="agent:babymonitor:telegram:group:-100:37455",
                   PLATFORM="telegram", CHAT_ID="-100", THREAD_ID="37455", CHAT_TYPE="group")
    ctx = FakeCtx()
    out = json.loads(plugin.handle_tool(ctx, {
        "what": "User taps Allow on the TV ADB dialog",
        "check": "test -f /tmp/allow",
        "next": "Install BabyCam on the TV",
        "every": "10s", "timeout": "30m",
    }))
    assert out["ok"] is True and out["id"].startswith("wf_")
    rec = store.get(out["id"])
    assert rec["state"] == "armed"
    assert rec["session_key"].endswith(":37455") and rec["platform"] == "telegram"
    assert rec["chat_id"] == "-100" and rec["thread_id"] == "37455" and rec["chat_type"] == "group"
    assert rec["every"] == 10.0 and rec["timeout"] == 1800.0
    assert rec["next"] == "Install BabyCam on the TV"
    # the same check in the same conversation is idempotent
    again = json.loads(plugin.handle_tool(ctx, {"what": "same", "check": "test -f /tmp/allow"}))
    assert again["ok"] is True and again["id"] == out["id"] and again.get("duplicate") is True
    # missing fields
    bad = json.loads(plugin.handle_tool(ctx, {"action": "set", "what": "x"}))
    assert bad["ok"] is False and "check" in bad["error"]
    bad = json.loads(plugin.handle_tool(ctx, {"action": "set", "check": "true"}))
    assert bad["ok"] is False and "what" in bad["error"]


def test_list_and_cancel_scoped_to_conversation(env, monkeypatch):
    plugin, store = env.plugin, env.store
    FakeSessionEnv(monkeypatch, KEY="agent:main:telegram:group:-100:111", PLATFORM="telegram",
                   CHAT_ID="-100", THREAD_ID="111", CHAT_TYPE="group")
    ctx = FakeCtx()
    mine = json.loads(plugin.handle_tool(ctx, {"what": "mine", "check": "test -f /tmp/a"}))["id"]
    FakeSessionEnv(monkeypatch, KEY="agent:main:telegram:group:-100:222", PLATFORM="telegram",
                   CHAT_ID="-100", THREAD_ID="222", CHAT_TYPE="group")
    other = json.loads(plugin.handle_tool(ctx, {"what": "other", "check": "test -f /tmp/b"}))["id"]
    listed = json.loads(plugin.handle_tool(ctx, {"action": "list"}))
    assert [r["id"] for r in listed["armed"]] == [other]
    assert listed["armed"][0]["what"] == "other"
    out = json.loads(plugin.handle_tool(ctx, {"action": "cancel", "id": other}))
    assert out["ok"] is True and store.get(other)["state"] == "cancelled"
    # a finished watcher cannot be cancelled again
    assert json.loads(plugin.handle_tool(ctx, {"action": "cancel", "id": other}))["ok"] is False
    # by prefix
    FakeSessionEnv(monkeypatch, KEY="agent:main:telegram:group:-100:111", PLATFORM="telegram",
                   CHAT_ID="-100", THREAD_ID="111", CHAT_TYPE="group")
    assert json.loads(plugin.handle_tool(ctx, {"action": "cancel", "id": mine[:4]}))["ok"] is True


def test_tick_fires_and_wakes(env, monkeypatch):
    plugin, store = env.plugin, env.store
    FakeSessionEnv(monkeypatch, KEY="agent:main:telegram:group:-100:111", PLATFORM="telegram",
                   CHAT_ID="-100", THREAD_ID="111", CHAT_TYPE="group")
    ctx = FakeCtx()
    wid = json.loads(plugin.handle_tool(ctx, {
        "what": "User turns the box on", "check": "test -f /tmp/wf-fire",
        "next": "Install the APK", "every": "5s",
    }))["id"]
    rec = store.get(wid)
    wakes = []

    def wake(r, reason, output):
        wakes.append((reason, output))
        return True, None

    assert store.tick(rec, wake) == "waiting"
    assert store.get(wid)["state"] == "armed"
    Path("/tmp/wf-fire").write_text("ok", encoding="utf-8")
    try:
        assert store.tick(store.get(wid), wake) == "fired"
    finally:
        Path("/tmp/wf-fire").unlink(missing_ok=True)
    rec = store.get(wid)
    assert rec["state"] == "fired" and rec["fire_reason"] == "check" and rec["wake_ok"] is True
    assert rec["checks"] == 2 and wakes and wakes[-1][0] == "check"


def test_tick_timeout_wakes_still_not_done(env, monkeypatch):
    plugin, store = env.plugin, env.store
    FakeSessionEnv(monkeypatch, KEY="agent:main:telegram:group:-100:111", PLATFORM="telegram",
                   CHAT_ID="-100", THREAD_ID="111", CHAT_TYPE="group")
    ctx = FakeCtx()
    wid = json.loads(plugin.handle_tool(ctx, {"what": "x", "check": "false", "timeout": "1s"}))["id"]
    rec = store.get(wid)
    rec["created_at"] = rec["created_at"] - 3600
    wakes = []
    assert store.tick(rec, lambda r, reason, out: (wakes.append(reason) or True, None)) == "timed_out"
    assert wakes == ["timeout"]
    assert store.get(wid)["state"] == "timed_out"


def test_tick_retries_wake_when_inject_refused(env, monkeypatch):
    plugin, store = env.plugin, env.store
    FakeSessionEnv(monkeypatch, KEY="agent:main:telegram:group:-100:111", PLATFORM="telegram",
                   CHAT_ID="-100", THREAD_ID="111", CHAT_TYPE="group")
    ctx = FakeCtx()
    wid = json.loads(plugin.handle_tool(ctx, {"what": "x", "check": "true"}))["id"]
    calls = []

    def wake(r, reason, output):
        calls.append(reason)
        return (len(calls) >= 2), None

    assert store.tick(store.get(wid), wake) == "wake_failed"
    rec = store.get(wid)
    assert rec["state"] == "armed" and rec["wake_attempts"] == 1 and rec["wake_ok"] is False
    assert store.tick(rec, wake) == "fired"
    assert store.get(wid)["state"] == "fired" and store.get(wid)["wake_attempts"] == 2


def test_profile_dir_binding_for_bundled_copy(env, tmp_path, monkeypatch):
    plugin, store = env.plugin, env.store
    monkeypatch.delenv("WATCH_FOR_PROFILE_DIR", raising=False)
    monkeypatch.delenv("WATCH_FOR_STORE", raising=False)
    home = tmp_path / "profiles" / "someone"

    class _Mgr:
        home_path = home

    class _Ctx:
        _manager = _Mgr()

    plugin._bind_profile_dir(_Ctx())
    assert store.profile_dir() == home
    assert store.store_path() == home / "watch-for" / "waiters.json"


def test_wake_text_names_watcher_and_next(env):
    store = env.store
    rec = {"what": "User taps Allow on the TV ADB dialog", "next": "Install BabyCam",
           "timeout": 7200, "last_check_rc": 1, "last_error": "no match"}
    text = store.build_wake_text(rec, "check", "192.168.0.4 device")
    assert "AUTO-WAKE" in text and "not a message from the user" in text
    assert "User taps Allow" in text and "Install BabyCam" in text and "192.168.0.4 device" in text
    timeout_text = store.build_wake_text({"what": "x", "timeout": 1800, "last_check_rc": 1}, "timeout", "")
    assert "Still not done after 30m" in timeout_text and "Decide now" in timeout_text


def test_rule_hook_armed_and_rule_toggle(env, monkeypatch):
    plugin, store = env.plugin, env.store
    FakeSessionEnv(monkeypatch, KEY="agent:main:telegram:group:-100:111", PLATFORM="telegram",
                   CHAT_ID="-100", THREAD_ID="111", CHAT_TYPE="group")
    ctx = FakeCtx()
    hook = plugin.make_rule_hook(ctx)
    out = hook()
    assert out and "WAIT RULE" in out["context"] and "armed here" not in out["context"]
    plugin.handle_tool(ctx, {"what": "User runs the installer", "check": "test -f /tmp/x"})
    out = hook()
    assert "armed here" in out["context"] and "User runs the installer" in out["context"]
    ctx.rule = False
    out = hook()
    assert out and "armed here" in out["context"] and "WAIT RULE" not in out["context"]
    for w in store.active():
        store.cancel(w["id"])
    assert hook() is None


def test_wake_fn_prefers_session_key_then_origin(env, monkeypatch):
    plugin, store = env.plugin, env.store
    FakeSessionEnv(monkeypatch, KEY="agent:main:telegram:group:-100:111", PLATFORM="telegram",
                   CHAT_ID="-100", THREAD_ID="111", CHAT_TYPE="group")
    ctx = FakeCtx()
    wid = json.loads(plugin.handle_tool(ctx, {"what": "x", "check": "true"}))["id"]
    rec = store.get(wid)
    wake = plugin._wake_fn(ctx)
    ok, _ = wake(rec, "check", "out")
    assert ok is True and ctx.injected[-1]["session_key"] == rec["session_key"]
    # session key refused (e.g. session gone) -> falls back to the chat origin
    ctx.injected.clear()
    ctx.inject_message = lambda content, *, session_key=None, origin=None: (
        ctx.injected.append({"content": content, "session_key": session_key, "origin": origin})
        or origin is not None
    )
    ok, _ = wake(rec, "check", "out")
    assert ok is True and ctx.injected[-1]["origin"] == {
        "platform": "telegram", "chat_id": "-100", "chat_type": "group", "thread_id": "111"}
