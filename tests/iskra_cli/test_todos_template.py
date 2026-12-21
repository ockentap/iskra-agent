"""The todos plugin template: config is honored, autofile is strict, the injected
summary covers every list in the topic, and item text is stored in full."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parents[2] / "plugin-templates" / "todos"


@pytest.fixture()
def plugin(tmp_path, monkeypatch):
    for key in [k for k in sys.modules if k == "todos_tpl" or k.startswith("todos_tpl.")]:
        sys.modules.pop(key)
    spec = importlib.util.spec_from_file_location(
        "todos_tpl", PKG / "__init__.py", submodule_search_locations=[str(PKG)])
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["todos_tpl"] = mod
    spec.loader.exec_module(mod)
    monkeypatch.setenv("TODO_PROFILE_DIR", str(tmp_path))
    monkeypatch.delenv("TODO_STORE", raising=False)
    monkeypatch.delenv("TODO_CONFIG", raising=False)
    monkeypatch.setenv("TODO_SCOPE_KEY", "telegram:-100:36355")
    monkeypatch.setenv("TODO_SCOPE_LABEL", "Iskra Topics · t36355")
    return mod.plugin


@pytest.fixture()
def store(plugin, tmp_path):
    (tmp_path / "todos").mkdir(parents=True, exist_ok=True)
    return plugin.todo_store


def _write_config(tmp_path, cfg):
    (tmp_path / "todos").mkdir(parents=True, exist_ok=True)
    (tmp_path / "todos" / "config.json").write_text(json.dumps(cfg), encoding="utf-8")


def test_config_file_is_read_and_autofile_off_is_honored(plugin, store, tmp_path):
    _write_config(tmp_path, {"inject": True, "autofile": False, "footer": False, "rules": True})
    cfg = store.load_config()
    assert cfg["autofile"] is False and cfg["inject"] is True
    assert plugin.autofile_user(user_message="I need to fix the blog deploy tomorrow") is None
    assert store.read_store()["items"] == []


def test_string_false_and_missing_config_keep_autofile_off(plugin, store, tmp_path):
    _write_config(tmp_path, {"autofile": "false"})
    assert store.load_config()["autofile"] is False
    (tmp_path / "todos" / "config.json").unlink()
    assert store.load_config()["autofile"] is False
    assert plugin.autofile_user(user_message="I need to fix the blog deploy tomorrow") is None


def test_autofile_on_files_real_first_person_commitment(plugin, store, tmp_path):
    _write_config(tmp_path, {"inject": True, "autofile": True, "footer": False, "rules": False})
    out = plugin.autofile_user(user_message="I need to fix the blog deploy tomorrow.")
    assert out and "[todo auto-filed]" in out["context"]
    items = store.read_store()["items"]
    assert len(items) == 1 and items[0]["source"] == "auto:user"
    assert "blog deploy" in items[0]["text"]


def test_debate_argument_and_question_are_not_auto_filed(plugin, store, tmp_path):
    _write_config(tmp_path, {"inject": True, "autofile": True, "footer": False, "rules": False})
    messages = [
        'They argue that the west must intervene, and he said "we need to stop the war".',
        "You need to understand the context before judging the argument.",
        "Should I fix the blog deploy tomorrow?",
        "If I had time I would rewrite the store and fix the tests.",
        "The system needs a better design and that should be fixed by someone.",
        "I'll try to look at it later maybe.",
    ]
    for message in messages:
        assert plugin.todo_store is store
        assert plugin.autofile_user(user_message=message) is None, message
    assert store.read_store()["items"] == []


def test_assistant_offer_and_future_chatter_are_not_filed(plugin, store, tmp_path):
    _write_config(tmp_path, {"inject": True, "autofile": True, "footer": False, "rules": False})
    reply = ("If you want, I can fix that later. I'll be busy tomorrow with the reader. "
             "I would rewrite it later if asked. That should be fixed tomorrow. "
             "I'll wait for the log later.")
    assert plugin.autofile_assistant(response_text=reply) is None
    assert store.read_store()["items"] == []


def test_injected_summary_shows_lists_in_the_same_scope(plugin, store, tmp_path):
    _write_config(tmp_path, {"inject": True, "autofile": False, "footer": False, "rules": False})
    store.add_item("Copy the Surge login into this profile", list_slug="vitez-blog")
    out = plugin.inject_context()
    assert out and "#1" in out["context"]
    assert "vitez-blog" in out["context"]
    assert "Copy the Surge login" in out["context"]


def test_long_text_is_stored_and_rendered_in_full(plugin, store, tmp_path):
    _write_config(tmp_path, {"inject": True, "autofile": False, "footer": False, "rules": False})
    long_text = ("Copy endevourch-laptop's Surge login into this profile so blog deploys work "
                 "without the laptop — and deploy 'The Madkhali Soldier' when the laptop comes "
                 "online. " + "detail " * 60).strip()
    assert len(long_text) > 400
    item = store.add_item(long_text)
    assert item["text"] == long_text
    out = store.run("ls")
    assert long_text in out
    assert "pending" in out and "vitez" not in out  # current list is the topic list
    listed = store.run("all")
    assert "#1" in listed and long_text in listed


def test_note_action_and_schema_enum_match(plugin, store, tmp_path):
    item = store.add_item("Deploy the article")
    assert "note" in plugin.UPDATE_SCHEMA["parameters"]["properties"]["action"]["enum"]
    store.update_item(item["id"], "note", "wait for the laptop")
    saved = store.read_store()["items"][0]
    assert saved["note"] == "wait for the laptop"
