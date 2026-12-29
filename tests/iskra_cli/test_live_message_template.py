"""The live-message template plugin: one message edited in place on a tick."""

from __future__ import annotations

import importlib.util
import json
import sys
import time
import types
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[2] / "plugin-templates" / "live-message"


def _load_package():
    name = "live_message_template_test"
    spec = importlib.util.spec_from_file_location(
        name, PLUGIN_DIR / "__init__.py", submodule_search_locations=[str(PLUGIN_DIR)]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    sys.modules.pop(name + ".plugin", None)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("LIVE_MESSAGE_PROFILE_DIR", str(tmp_path))
    monkeypatch.setenv("LIVE_MESSAGE_STORE", str(tmp_path / "live-messages" / "messages.json"))
    monkeypatch.setenv("ISKRA_SESSION_PLATFORM", "telegram")
    monkeypatch.setenv("ISKRA_SESSION_CHAT_ID", "-100123")
    monkeypatch.setenv("ISKRA_SESSION_THREAD_ID", "77")
    monkeypatch.setenv("ISKRA_SESSION_KEY", "agent:main~:telegram:group:-100123:77")
    _load_package()
    plugin = sys.modules["live_message_template_test.plugin"]
    return types.SimpleNamespace(plugin=plugin, store=plugin.store, tmp=tmp_path)


class FakeHandle:
    def __init__(self, ok=True, message_id="500", error=None):
        self.ok = ok
        self.message_id = message_id
        self.error = error


class FakeCtx:
    def __init__(self, handle=None):
        self.handle = handle or FakeHandle()
        self.posted = []

    def post_message(self, text):
        self.posted.append(text)
        return self.handle

    def session_cwd(self):
        return "/tmp"

    def get_config(self, key, default=None):
        return default


def test_parse_every_and_render(env):
    store = env.store
    assert store.parse_every(None) == 10.0
    assert store.parse_every("15s") == 15.0
    assert store.parse_every(4) == 4.0
    assert store.parse_every("2m") == 120.0
    assert store.parse_every("every 30s") == 30.0
    assert store.parse_every(0.1) == store.MIN_EVERY
    with pytest.raises(ValueError):
        store.parse_every("soon")
    assert store.render("Installing… {output}", "13%") == "Installing… 13%"
    assert store.render("Installing…", "13%") == "13%"
    assert store.render("Installing…", "") == "Installing…"
    assert store.initial_text("Installing… {output}") == "Installing…"
    assert store.initial_text("{output}") == "..."


def test_create_posts_and_records(env):
    plugin, store = env.plugin, env.store
    ctx = FakeCtx()
    out = json.loads(plugin.handle_tool(ctx, {
        "action": "create", "text": "Installing… {output}", "command": "echo 13%",
        "every": "3s", "stop_when": "test -f /tmp/nope", "final_text": "Installed ✓",
    }))
    assert out["ok"] is True and out["id"].startswith("lv_")
    assert ctx.posted == ["Installing…"]
    rec = store.get(out["id"])
    assert rec["state"] == "active"
    assert rec["message_id"] == "500"
    assert rec["platform"] == "telegram" and rec["chat_id"] == "-100123"
    assert rec["thread_id"] == "77"
    assert rec["session_key"] == "agent:main~:telegram:group:-100123:77"
    assert rec["every"] == 3.0
    assert rec["last_text"] == "Installing…"
    assert rec["next_run_at"] > rec["created_at"]


def test_create_refuses_without_a_conversation(env):
    plugin = env.plugin
    ctx = FakeCtx(handle=FakeHandle(ok=False, message_id=None, error="no_conversation"))
    out = json.loads(plugin.handle_tool(ctx, {"action": "create", "text": "x"}))
    assert out["ok"] is False and "could not post" in out["error"]
    assert env.store.active() == []


def test_tick_runs_command_edits_only_on_change_and_stops(env):
    plugin, store = env.plugin, env.store
    cfg = env.tmp / "progress.txt"
    cfg.write_text("13%", encoding="utf-8")
    flag = env.tmp / "done.flag"
    ctx = FakeCtx()
    out = json.loads(plugin.handle_tool(ctx, {
        "action": "create", "text": "Installing… {output}",
        "command": f"cat {cfg}", "stop_when": f"test -f {flag}", "final_text": "Installed ✓",
        "every": "2s",
    }))
    rid = out["id"]
    rec = store.get(rid)
    edits = []
    fake_edit = lambda r, text: (edits.append(text) or {"ok": True, "message_id": "500"})

    assert store.tick(rec, fake_edit) == "edited"
    # the parsed % draws a bar pinned to the bottom of the message
    assert edits == ["Installing… 13%\n██░░░░░░░░░░░░░░ 13%"]
    rec = store.get(rid)
    assert rec["last_text"] == "Installing… 13%\n██░░░░░░░░░░░░░░ 13%" and rec["ticks"] == 1

    # Same output: no edit, still ticks.
    assert store.tick(rec, fake_edit) == "idle"
    assert edits == ["Installing… 13%\n██░░░░░░░░░░░░░░ 13%"]

    # New output: edited.
    cfg.write_text("57%", encoding="utf-8")
    rec = store.get(rid)
    assert store.tick(rec, fake_edit) == "edited"
    assert edits[-1] == "Installing… 57%\n█████████░░░░░░░ 57%"

    # stop_when fires: final edit, state done, no more ticks.
    flag.write_text("", encoding="utf-8")
    rec = store.get(rid)
    assert store.tick(rec, fake_edit) == "done"
    assert edits[-1] == "Installed ✓"
    rec = store.get(rid)
    assert rec["state"] == "done" and rec["finish_reason"] == "stop_when"
    assert store.active() == []


def test_idle_live_message_gets_a_heartbeat_after_silence(env, monkeypatch):
    plugin, store = env.plugin, env.store
    ctx = FakeCtx()
    cfg = env.tmp / "progress.txt"
    cfg.write_text("13%", encoding="utf-8")
    out = json.loads(plugin.handle_tool(ctx, {
        "action": "create", "text": "Building… {output}", "command": f"cat {cfg}",
        "every": "5s", "max_ticks": 50,
    }))
    rid = out["id"]
    edits = []
    fake_edit = lambda r, text: (edits.append(text) or {"ok": True, "message_id": "500"})
    rec = store.get(rid)
    assert store.tick(rec, fake_edit) == "edited"
    assert "13%" in edits[-1] and "still running" not in edits[-1]

    # Same output inside the window: idle, no edit.
    rec = store.get(rid)
    assert store.tick(rec, fake_edit) == "idle"

    # After >90 s with no new output the bubble gets a visible age line.
    clock = time.time() + 200
    monkeypatch.setattr(store.time, "time", lambda: clock)
    rec = store.get(rid)
    assert store.tick(rec, fake_edit) == "edited"
    assert "still running" in edits[-1] and "no new output for" in edits[-1]

    # New output replaces the heartbeat line.
    cfg.write_text("57%", encoding="utf-8")
    rec = store.get(rid)
    assert store.tick(rec, fake_edit) == "edited"
    assert "57%" in edits[-1] and "still running" not in edits[-1]


def test_tick_counts_errors_and_gives_up(env):
    plugin, store = env.plugin, env.store
    ctx = FakeCtx()
    out = json.loads(plugin.handle_tool(ctx, {
        "action": "create", "text": "x {output}", "command": "echo boom >&2; exit 3",
        "every": "2s",
    }))
    rid = out["id"]
    edits = []
    fake_edit = lambda r, text: (edits.append(text) or {"ok": True, "message_id": "500"})
    for i in range(store.MAX_ERROR_STREAK - 1):
        assert store.tick(store.get(rid), fake_edit) == "error"
    rec = store.get(rid)
    assert rec["ticks"] == store.MAX_ERROR_STREAK - 1 and rec["error_streak"] == store.MAX_ERROR_STREAK - 1
    assert "boom" in rec["last_error"]
    assert store.tick(rec, fake_edit) == "done"
    rec = store.get(rid)
    assert rec["state"] == "done" and rec["finish_reason"] == "error"
    assert edits and "live update stopped" in edits[-1]


def test_max_ticks_finishes(env):
    plugin, store = env.plugin, env.store
    ctx = FakeCtx()
    out = json.loads(plugin.handle_tool(ctx, {
        "action": "create", "text": "{output}", "command": "echo hi", "every": "2s", "max_ticks": 2,
    }))
    rid = out["id"]
    fake_edit = lambda r, text: {"ok": True, "message_id": "500"}
    assert store.tick(store.get(rid), fake_edit) == "edited"
    assert store.tick(store.get(rid), fake_edit) == "done"
    rec = store.get(rid)
    assert rec["state"] == "done" and rec["finish_reason"] == "max_ticks"


def test_update_finish_cancel_list(env, monkeypatch):
    plugin, store = env.plugin, env.store

    ctx = FakeCtx()
    created = json.loads(plugin.handle_tool(ctx, {"action": "create", "text": "starting"}))
    rid = created["id"]

    calls = []

    def fake_edit(home, rec, text):
        calls.append((rec["id"], text))
        return {"ok": True, "message_id": rec.get("message_id"), "edited": True}

    monkeypatch.setattr(plugin, "_edit_message", fake_edit)

    listed = json.loads(plugin.handle_tool(ctx, {"action": "list"}))
    assert listed["count"] == 1 and listed["messages"][0]["id"] == rid

    updated = json.loads(plugin.handle_tool(ctx, {"action": "update", "text": "half way"}))
    assert updated["ok"] is True and calls[-1] == (rid, "half way")
    assert store.get(rid)["last_text"] == "half way"

    finished = json.loads(plugin.handle_tool(ctx, {"action": "finish", "text": "done!"}))
    assert finished["ok"] is True and calls[-1] == (rid, "done!")
    rec = store.get(rid)
    assert rec["state"] == "done" and rec["finish_reason"] == "manual"
    assert store.active() == []

    created2 = json.loads(plugin.handle_tool(ctx, {"action": "create", "text": "second"}))
    cancelled = json.loads(plugin.handle_tool(ctx, {"action": "cancel", "id": created2["id"]}))
    assert cancelled["ok"] is True and store.get(created2["id"])["state"] == "cancelled"


def test_live_command_lists_and_stops(env):
    plugin = env.plugin
    ctx = FakeCtx()
    out = json.loads(plugin.handle_tool(ctx, {"action": "create", "text": "watch {output}",
                                               "command": "echo 1"}))
    rid = out["id"]
    listed = plugin.live_command("")
    assert rid in listed
    stopped = plugin.live_command(f"stop {rid}")
    assert "stopped" in stopped
    assert plugin.live_command("") == "no live messages"


def test_ticker_lease_is_exclusive(env):
    plugin = env.plugin
    first = plugin._acquire_tick_lease()
    assert first is not None
    assert plugin._acquire_tick_lease() is None
    plugin._release_tick_lease(first)
    again = plugin._acquire_tick_lease()
    assert again is not None
    plugin._release_tick_lease(again)


def test_long_command_detection(env):
    rules = env.plugin.rules
    for cmd in (
        "apt-get install -y jq",
        "sudo apt install -y nginx",
        "pip3 install requests",
        "python3 -m pip install --upgrade pip",
        "npm ci",
        "docker build -t x .",
        "make -j8",
        "curl -L -o file.zip https://example.com/f.zip",
        "git clone https://example.com/repo",
        "ffmpeg -i in.mp4 out.mp4",
        "bash -c 'pip install x'",
        "timeout 600 rsync -a a b",
    ):
        assert rules.long_command_reason(cmd), cmd
    for cmd in ("ls -la", "echo apt-get install", "cat /etc/os-release",
                "python3 -c \"print(1)\"", "make --version", ""):
        assert rules.long_command_reason(cmd) is None, cmd


def test_progress_symbol_detection(env):
    rules = env.plugin.rules
    assert rules.progress_symbol("Reading package lists... 13% done") == "13%"
    assert rules.progress_symbol("Downloading 5/10 files") == "5/10"
    assert rules.progress_symbol("[####>    ]") == "[####>    ]"
    assert rules.progress_symbol("all good, no numbers") is None
    assert rules.progress_symbol("1/2 cup sugar") is None


def test_gate_blocks_once_then_grants(env, monkeypatch):
    monkeypatch.setenv("ISKRA_SESSION_KEY", "")
    gate = env.plugin.make_long_command_gate(FakeCtx())
    block = gate(tool_name="terminal", args={"command": "apt-get install -y jq"}, session_id="s1")
    assert isinstance(block, dict) and block["action"] == "block"
    assert "live_message" in block["message"]
    # the retry in the same session passes (grant), and a different command is never checked
    assert gate(tool_name="terminal", args={"command": "apt-get install -y jq"}, session_id="s1") is None
    assert gate(tool_name="terminal", args={"command": "ls -la"}, session_id="s2") is None
    assert gate(tool_name="read_file", args={"path": "x"}, session_id="s3") is None
    # another session is blocked too
    block2 = gate(tool_name="terminal", args={"command": "pip install x"}, session_id="s9")
    assert isinstance(block2, dict) and block2["action"] == "block"


def test_progress_nudge_appends_hint(env, monkeypatch):
    monkeypatch.setenv("ISKRA_SESSION_KEY", "")
    nudge = env.plugin.make_progress_nudge(FakeCtx())
    out = nudge(tool_name="terminal", result="Step 5/10: 13% done", duration_ms=1000, session_id="n1")
    assert out and out.startswith("Step 5/10: 13% done") and "[live-message hint]" in out
    # throttled in the same session
    assert nudge(tool_name="terminal", result="50%", duration_ms=1000, session_id="n1") is None
    # plain output is left alone
    assert nudge(tool_name="terminal", result="hello", duration_ms=1000, session_id="n2") is None
    # a long call alone also nudges
    out2 = nudge(tool_name="terminal", result="done", duration_ms=25000, session_id="n3")
    assert out2 and "[live-message hint]" in out2
    # non-terminal tools are never touched
    assert nudge(tool_name="read_file", result="13%", duration_ms=1, session_id="n4") is None


def test_countdown_bar_and_wake(env):
    plugin, store = env.plugin, env.store
    ctx = FakeCtx()
    out = json.loads(plugin.handle_tool(ctx, {
        "action": "create", "text": "Waiting 2s…", "countdown": "2s",
        "on_finish": "retry the request",
    }))
    assert out["ok"] is True and out["countdown"] == 2.0 and out["wake"] is True
    assert out["every"] == 2.0
    rid = out["id"]
    rec = store.get(rid)
    assert rec["on_finish"] == "retry the request"
    assert rec["final_text"] == "Waiting 2s… ✓"
    assert rec["countdown_until"] > rec["created_at"]

    edits = []
    wakes = []
    edit = lambda r, text: (edits.append(text) or {"ok": True, "message_id": "500"})
    wake = lambda r, reason, detail: (wakes.append((reason, detail)) or (True, None))

    assert store.tick(store.get(rid), edit, wake) == "edited"
    assert edits and "█" in edits[-1] and "left" in edits[-1]
    assert wakes == []  # still counting down

    store.update(rid, countdown_until=1.0)  # force the end
    assert store.tick(store.get(rid), edit, wake) == "done"
    assert edits[-1] == "Waiting 2s… ✓"
    rec = store.get(rid)
    assert rec["state"] == "done" and rec["finish_reason"] == "countdown"
    assert rec["wake_ok"] is True and rec["wake_attempts"] == 1
    assert wakes and wakes[0][0] == "countdown"
    text = store.build_wake_text(rec, "countdown", rec["last_text"])
    assert "AUTO-WAKE" in text and "Next: retry the request" in text


def test_on_finish_wakes_on_stop_when_but_not_manual_finish(env):
    plugin, store = env.plugin, env.store
    ctx = FakeCtx()
    out = json.loads(plugin.handle_tool(ctx, {
        "action": "create", "text": "job {output}", "command": "echo 50%",
        "stop_when": "true", "final_text": "done ✓", "on_finish": "tell the user the totals",
        "every": "2s",
    }))
    rid = out["id"]
    wake = lambda r, reason, detail: (True, None)
    assert store.tick(store.get(rid), lambda r, t: {"ok": True, "message_id": "500"}, wake) == "done"
    rec = store.get(rid)
    assert rec["finish_reason"] == "stop_when" and rec["wake_ok"] is True
    text = store.build_wake_text(rec, "stop_when", "done ✓")
    assert "Next: tell the user the totals" in text and "stop_when" in text

    # manual finish / cancel never wake
    out2 = json.loads(plugin.handle_tool(ctx, {
        "action": "create", "text": "manual {output}", "command": "echo 1",
        "on_finish": "should not fire",
    }))
    assert json.loads(plugin.handle_tool(ctx, {"action": "finish", "id": out2["id"], "text": "ok"}))["ok"]
    assert store.get(out2["id"])["wake_ok"] is None
    out3 = json.loads(plugin.handle_tool(ctx, {
        "action": "create", "text": "x {output}", "command": "echo 1", "on_finish": "nope",
    }))
    json.loads(plugin.handle_tool(ctx, {"action": "cancel", "id": out3["id"]}))
    assert store.get(out3["id"])["wake_ok"] is None
    assert store.pending_wakes() == []


def test_wake_retry_after_refusal(env):
    plugin, store = env.plugin, env.store
    ctx = FakeCtx()
    out = json.loads(plugin.handle_tool(ctx, {
        "action": "create", "text": "x {output}", "command": "echo 1",
        "stop_when": "true", "final_text": "done", "on_finish": "follow up",
    }))
    rid = out["id"]
    refused = lambda r, reason, detail: (False, "session gone")
    assert store.tick(store.get(rid), lambda r, t: {"ok": True, "message_id": "500"}, refused) == "done"
    rec = store.get(rid)
    assert rec["wake_ok"] is False and rec["wake_attempts"] == 1 and "session gone" in rec["wake_error"]
    store.update(rid, next_wake_at=0.0)
    assert [r["id"] for r in store.pending_wakes()] == [rid]
    store.retry_wake(store.get(rid), lambda r, reason, detail: (True, None))
    rec = store.get(rid)
    assert rec["wake_ok"] is True and rec["wake_attempts"] == 2
    assert store.pending_wakes() == []


def test_check_every_progress_wake(env):
    plugin, store = env.plugin, env.store
    ctx = FakeCtx()
    out = json.loads(plugin.handle_tool(ctx, {
        "action": "create", "text": "Downloading {output}", "command": "echo 50%",
        "check_every": "20m", "every": "2s", "stop_when": "false",
    }))
    rid = out["id"]
    rec = store.get(rid)
    assert rec["check_every"] == 1200.0 and rec["next_check_at"] > rec["created_at"]
    wakes = []
    wake = lambda r, reason, detail: (wakes.append(reason) or (True, None))
    assert store.tick(rec, lambda r, t: {"ok": True, "message_id": "500"}, wake) == "edited"
    assert wakes == []  # not due yet
    store.update(rid, next_check_at=0.0)
    store.tick(store.get(rid), lambda r, t: {"ok": True, "message_id": "500"}, wake)
    assert wakes == ["check_in"]
    assert store.get(rid)["next_check_at"] > time.time() + 1100
    text = store.build_wake_text(store.get(rid), "check_in", "Downloading 50%")
    assert "progress check-in" in text and "still running" in text


def test_sleep_and_code_detection(env):
    rules = env.plugin.rules
    assert rules.long_command_reason("sleep 90") == "sleep 1m30s"
    assert rules.long_command_reason("sleep 30s") == "sleep 30s"
    assert rules.long_command_reason("sleep 1m 30s") == "sleep 1m30s"
    assert rules.long_command_reason("sleep 0.5m") == "sleep 30s"
    assert rules.long_command_reason("bash -c 'sleep 20'")
    assert rules.long_command_reason("sleep 5") is None
    assert rules.long_command_reason("sleep 0.1") is None
    assert rules.long_command_reason("import time; time.sleep(45)") == "sleep 45s"
    assert rules.long_command_reason("import time\ntime.sleep(0.2)") is None
    assert rules.long_command_reason("import subprocess\nsubprocess.run(['pip','install','x'])")
    assert rules.long_command_reason("echo apt-get install") is None
    msg = rules.gate_message("sleep 1m30s", "sleep 90")
    assert "countdown" in msg and 'on_finish' in msg and "END YOUR TURN" in msg
    assert rules.progress_symbol("ETA 20m54s") == "ETA 20m54s"
    assert rules.progress_symbol("↓2.44 MB/s") == "2.44 MB/s"
    assert "countdown" in rules.nudge_message(None, 90000, "sleep 1m30s")


def test_gate_skips_background_and_rules_hook(env):
    rules = env.plugin
    gate = rules.make_long_command_gate(FakeCtx())
    assert gate(tool_name="terminal", args={"command": "make -j8", "background": True},
                session_id="bg") is None
    hook = rules.make_rule_hook(FakeCtx())
    out = hook()
    assert out and "live-message] RULE" in out["context"] and "on_finish" in out["context"]
    assert "countdown" in out["context"]
    # an active live message in this conversation is listed
    ctx = FakeCtx()
    json.loads(rules.handle_tool(ctx, {"action": "create", "text": "ticking", "command": "echo 1"}))
    out2 = hook()
    assert "active here" in out2["context"]


def test_parse_metrics_shapes(env):
    store = env.store
    m = store.parse_metrics("dl [#1a2b3c 5.2MiB/690MiB(0%) CN:1 DL:4.1MiB ETA:2m45s]")
    assert m["done"] == pytest.approx(5.2 * 1024 ** 2)
    assert m["total"] == pytest.approx(690 * 1024 ** 2)
    assert m["percent"] == 0.0
    assert m["rate"] == pytest.approx(4.1 * 1024 ** 2)
    assert m["eta"] == 165.0

    m = store.parse_metrics("━━━━ 45% 1.2/2.4 MB 12.3 kB/s eta 0:00:56")
    assert m["percent"] == 45.0
    assert m["done"] == pytest.approx(1.2 * 1024 ** 2) and m["total"] == pytest.approx(2.4 * 1024 ** 2)
    assert m["rate"] == pytest.approx(12.3 * 1024)
    assert m["eta"] == 56.0

    m = store.parse_metrics(" 690M 100% 12.3MB/s 0:00:56")
    assert m["percent"] == 100.0 and m["done"] == pytest.approx(690 * 1024 ** 2)
    assert m["rate"] == pytest.approx(12.3 * 1024 ** 2) and m["eta"] == 56.0

    m = store.parse_metrics("  1,234,567 45% 12.34MB/s 0:00:56 (xfr#1, to-chk=12/30)")
    assert m["percent"] == 45.0 and "done" not in m and "total" not in m
    assert m["rate"] == pytest.approx(12.34 * 1024 ** 2) and m["eta"] == 56.0

    assert store.parse_metrics("690M") == {"done": pytest.approx(690 * 1024 ** 2)}
    assert store.parse_metrics("all done, nothing to see") == {}
    assert store.parse_metrics("") == {}
    # "5 m" is a distance, not 5 megabytes
    assert store.parse_metrics("took 5 m") == {}


def test_size_and_rate_formatting(env):
    store = env.store
    assert store.parse_size("690M") == pytest.approx(690 * 1024 ** 2)
    assert store.parse_size("1.4G") == pytest.approx(1.4 * 1024 ** 3)
    assert store.parse_size("512 MB") == pytest.approx(512 * 1024 ** 2)
    assert store.parse_size("734003200") == 734003200.0
    assert store.parse_size("soon") is None
    assert store.fmt_size(690 * 1024 ** 2) == "690M"
    assert store.fmt_size(537 * 1024 ** 2) == "537M"
    assert store.fmt_size(1.4 * 1024 ** 3) == "1.4G"
    assert store.fmt_size(4 * 1024) == "4K"
    assert store.fmt_rate(12.3 * 1024 ** 2) == "12.3MB/s"
    line = store.progress_line(percent=76, done=537 * 1024 ** 2, total=690 * 1024 ** 2,
                               rate=12.3 * 1024 ** 2, eta=14)
    assert line == "█" * 12 + "░" * 4 + " 76% · 537M/690M · 12.3MB/s · 14s left"
    assert store.progress_line() == ""


def test_tick_parses_metrics_into_bottom_bar(env):
    plugin, store = env.plugin, env.store
    ctx = FakeCtx()
    out = json.loads(plugin.handle_tool(ctx, {
        "action": "create", "text": "Downloading {output}",
        "command": "printf 'rom.zip 76%% 537M/690M 12.3MB/s ETA 14s'", "every": "2s",
    }))
    edits = []
    edit = lambda r, text: (edits.append(text) or {"ok": True, "message_id": "500"})
    assert store.tick(store.get(out["id"]), edit) == "edited"
    lines = edits[-1].splitlines()
    assert lines[0] == "Downloading rom.zip 76% 537M/690M 12.3MB/s ETA 14s"
    assert lines[-1] == "█" * 12 + "░" * 4 + " 76% · 537M/690M · 12.3MB/s · 14s left"


def test_size_only_output_adds_no_bar(env):
    plugin, store = env.plugin, env.store
    ctx = FakeCtx()
    out = json.loads(plugin.handle_tool(ctx, {
        "action": "create", "text": "Downloading …\n{output}", "command": "echo 690M", "every": "2s",
    }))
    edits = []
    edit = lambda r, text: (edits.append(text) or {"ok": True, "message_id": "500"})
    assert store.tick(store.get(out["id"]), edit) == "edited"
    assert edits[-1] == "Downloading …\n690M"


def test_file_progress_tracks_size_speed_and_eta(env):
    plugin, store = env.plugin, env.store
    target = env.tmp / "rom.zip"
    target.write_bytes(b"0" * 1024)
    ctx = FakeCtx()
    out = json.loads(plugin.handle_tool(ctx, {
        "action": "create", "text": "Downloading big rom…", "file": str(target), "total": "4K",
        "every": "2s",
    }))
    assert out["ok"] is True
    rid = out["id"]
    rec = store.get(rid)
    assert rec["file"] == str(target) and rec["total"] == 4096.0 and rec["sample_bytes"] == 1024
    edits = []
    edit = lambda r, text: (edits.append(text) or {"ok": True, "message_id": "500"})

    assert store.tick(store.get(rid), edit) == "edited"
    lines = edits[-1].splitlines()
    assert lines[0] == "Downloading big rom…" and lines[-1].endswith(" 25% · 1K/4K")

    target.write_bytes(b"0" * (3 * 1024))
    store.update(rid, sample_at=time.time() - 2.0)
    assert store.tick(store.get(rid), edit) == "edited"
    bar = edits[-1].splitlines()[-1]
    assert "75% · 3K/4K · " in bar and "/s" in bar and bar.endswith("left")


def test_bubble_reposts_when_a_newer_message_landed_below(env):
    plugin, store = env.plugin, env.store
    cfg = env.tmp / "progress.txt"
    cfg.write_text("45%", encoding="utf-8")
    ctx = FakeCtx()
    out = json.loads(plugin.handle_tool(ctx, {
        "action": "create", "text": "Downloading… {output}", "command": f"cat {cfg}", "every": "2s",
    }))
    rid = out["id"]
    edits = []
    edit = lambda r, text: (edits.append(text) or {"ok": True, "message_id": "500"})
    assert store.tick(store.get(rid), edit) == "edited"
    assert store.tick(store.get(rid), edit) == "idle"  # same text, no newer message
    # a newer message landed below the bubble: the same text is re-posted (the edit callback re-anchors)
    assert store.tick(store.get(rid), edit, needs_move=lambda rec: True) == "edited"
    assert edits[-1] == edits[0]


def test_newer_message_below_probe(env):
    plugin = env.plugin

    class Adapter:
        def newer_message_below(self, chat_id, thread_id, message_id):
            return True

    rec = {"chat_id": "-100", "thread_id": "77", "message_id": "500"}
    assert plugin._newer_message_below(types.SimpleNamespace(adapter=Adapter()), rec) is True
    assert plugin._newer_message_below(types.SimpleNamespace(adapter=None), rec) is False
    assert plugin._newer_message_below(types.SimpleNamespace(adapter=object()), rec) is False


def test_edit_reposts_instead_of_editing_when_not_bottom_most(env, monkeypatch):
    plugin = env.plugin
    posted = {}

    class Adapter:
        def newer_message_below(self, chat_id, thread_id, message_id):
            return message_id == "500"

        async def delete_message(self, chat_id, message_id):
            posted["deleted"] = message_id
            return True

    target = types.SimpleNamespace(adapter=Adapter(), metadata=None)
    monkeypatch.setattr(plugin, "_gateway", lambda: (object(), object()))
    monkeypatch.setattr(plugin, "_resolve_target", lambda runner, home, rec: target)

    from gateway import plugin_messages

    async def fake_post(t, text, *, plugin_id):
        return {"ok": True, "message_id": "777"}

    monkeypatch.setattr(plugin_messages, "post", fake_post)

    class FakeFuture:
        def result(self, timeout=None):
            # run the coroutine the plugin scheduled on the fake loop
            coro = scheduled["coro"]
            import asyncio
            return asyncio.run(coro)

    scheduled = {}

    def fake_run_threadsafe(coro, loop):
        scheduled["coro"] = coro
        return FakeFuture()

    monkeypatch.setattr(plugin.asyncio, "run_coroutine_threadsafe", fake_run_threadsafe)
    rec = {"chat_id": "-100", "thread_id": "77", "message_id": "500", "id": "lv_t"}
    res = plugin._edit_message(env.tmp, rec, "Downloading… 45%")
    assert res["ok"] is True and res["message_id"] == "777" and res.get("moved") is True
    assert posted["deleted"] == "500"


def test_update_without_command_keeps_plain_text(env, monkeypatch):
    plugin, store = env.plugin, env.store
    ctx = FakeCtx()
    created = json.loads(plugin.handle_tool(ctx, {"action": "create", "text": "starting"}))
    monkeypatch.setattr(plugin, "_edit_message", lambda home, rec, text: {"ok": True, "message_id": "500"})
    json.loads(plugin.handle_tool(ctx, {"action": "update", "id": created["id"], "text": "half way"}))
    assert store.get(created["id"])["last_text"] == "half way"
