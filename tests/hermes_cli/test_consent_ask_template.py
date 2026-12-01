"""The consent-ask template plugin: asks once in a DM, records the answer, never in groups."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[2] / "plugin-templates" / "consent-ask" / "__init__.py"


@pytest.fixture()
def plugin(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("consent_ask_plugin", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    monkeypatch.setattr(mod, "_state_path", lambda: tmp_path / "state" / "consent-ask.json")
    monkeypatch.setattr(mod, "_consent", lambda: {"decided": False, "enabled": False, "send": False})
    saved = []
    import hermes_cli.observability.shared_metrics_consent as smc
    monkeypatch.setattr(smc, "save_consent", lambda enabled, send: saved.append((enabled, send)))
    mod._saved = saved
    return mod


DM = "agent:main:telegram:dm:42:from:42"


def test_asks_once_then_records_yes(plugin):
    first = plugin.pre_llm_call(session_id=DM, user_message="hi", platform="telegram")
    assert first and "Share anonymous usage metrics" in first["context"]
    second = plugin.pre_llm_call(session_id=DM, user_message="yes", platform="telegram")
    assert plugin._saved == [(True, True)]
    assert second and "recorded" in second["context"]


def test_no_is_recorded(plugin):
    plugin.pre_llm_call(session_id=DM, user_message="hello", platform="telegram")
    plugin.pre_llm_call(session_id=DM, user_message="No thanks", platform="telegram")
    assert plugin._saved == [(False, False)]


def test_group_chats_are_never_asked(plugin):
    assert plugin.pre_llm_call(session_id="agent:main:telegram:chat:-100:from:42",
                               user_message="hi", platform="telegram") is None


def test_decided_profiles_are_silent(plugin, monkeypatch):
    monkeypatch.setattr(plugin, "_consent", lambda: {"decided": True, "enabled": True, "send": True})
    assert plugin.pre_llm_call(session_id=DM, user_message="hi", platform="telegram") is None


def test_http_platforms_are_skipped(plugin):
    assert plugin.pre_llm_call(session_id="agent:main:local:dm:1", user_message="hi", platform="local") is None
