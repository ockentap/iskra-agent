"""Non-interactive ``hermes vault add`` — the path used when the owner pastes a credential in
chat (or a script holds one) and asks for it to be stored.

The password never rides argv: it is one stdin line (``--password-stdin``) or part of a JSON
object (``--json``). The store must end up with the same item the interactive wizard writes.
"""

import argparse
import io
import json

import pytest

from agent.vault_store import VaultStore
from hermes_cli import vault as vault_cli


@pytest.fixture
def store(tmp_path, monkeypatch):
    vault = VaultStore(tmp_path / "vault")
    monkeypatch.setattr("agent.vault_store.get_vault_store", lambda: vault)
    return vault


def _args(**overrides):
    base = dict(kind=None, label=None, origin=None, identifier=None, identifier_type=None,
                password_stdin=False, json=False)
    base.update(overrides)
    return argparse.Namespace(**base)


def test_password_stdin_stores_login_and_keeps_spaces(store, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("pw with spaces\n"))
    vault_cli._cmd_add(_args(kind="login", label="Example login",
                             origin="https://example.com", identifier="u@example.com",
                             identifier_type="email", password_stdin=True))

    items = store.list_items()
    assert len(items) == 1
    meta = items[0]
    assert (meta.kind, meta.label, meta.origin, meta.identifier) == (
        "login", "Example login", "https://example.com", "u@example.com")
    assert store.resolve_secret(meta.id)["password"] == "pw with spaces"
    assert "cannot unsend the transport" in capsys.readouterr().out


def test_json_stores_a_payment_item(store, monkeypatch):
    payload = {
        "kind": "payment",
        "label": "Test card",
        "origin": "https://shop.example.com",
        "secret": {"card_number": "4111111111111111", "cardholder_name": "Test User",
                   "exp_month": "12", "exp_year": "2030", "cvc": "123"},
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    vault_cli._cmd_add(_args(json=True))

    items = store.list_items()
    assert len(items) == 1
    assert items[0].kind == "payment"
    assert store.resolve_secret(items[0].id)["cvc"] == "123"


def test_missing_flags_store_nothing(store, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("pw\n"))
    vault_cli._cmd_add(_args(password_stdin=True, label="No origin"))
    assert store.list_items() == []
    assert "Missing required option" in capsys.readouterr().out


def test_empty_password_store_nothing(store, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("\n"))
    vault_cli._cmd_add(_args(kind="login", label="L", origin="https://example.com",
                             identifier="u@example.com", password_stdin=True))
    assert store.list_items() == []
