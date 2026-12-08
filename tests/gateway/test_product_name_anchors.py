"""Anchors that name the product or its home must accept the current hermes spelling.

The rename changed the binary, the data dir and the bundled skill name; each of these
checks still keyed on the pre-rename hermes spelling and failed silently (no test
covered them). They accept both spellings: hermes stays for upgraded installs and the
legacy binary names.
"""

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_plaintext_restart_phrases_accept_hermes():
    from gateway.platforms.base import _PLAINTEXT_GATEWAY_RESTART_PATTERNS as patterns

    for text in ("restart hermes", "restart the hermes gateway", "restart hermes gateway",
                 "please restart hermes gateway"):
        assert any(p.match(text) for p in patterns), text
    # The legacy spellings keep working for installs upgraded from upstream.
    for text in ("restart hermes", "restart the hermes gateway"):
        assert any(p.match(text) for p in patterns), text


def test_home_assignment_accepts_both_env_names():
    from gateway.status import hermes_home_assignments

    assert hermes_home_assignments("hermes_home=/root/profiles/ops hermes gateway run") == ["/root/profiles/ops"]
    assert hermes_home_assignments("hermes_home=/root/profiles/ops hermes gateway run") == ["/root/profiles/ops"]
    # A token-bounded name only: this is not an assignment.
    assert hermes_home_assignments("foo=hermes_home=/x hermes gateway run") == []


def test_home_assignment_with_a_space_recovers_by_literal_match():
    from gateway.status import command_line_names_hermes_home

    home = "c:/users/john doe/.hermes"
    assert command_line_names_hermes_home(f"hermes_home={home} gateway run", home)
    assert command_line_names_hermes_home(f"hermes_home={home} gateway run", home)


def test_stock_prompt_uses_the_skill_pointer_guidance():
    """The bundled skill is `hermes-agent`; the pointer variant must fire for it.

    The stock render is in the committed prompt surface, so a regression (the check
    looking for hermes-agent only) shows up as the generic no-skills sentence here.
    """
    prompt = (REPO / "tests/fixtures/prompt_surface/prompts/telegram.claude.txt").read_text(encoding="utf-8")
    assert "The `hermes-agent` skill has the actual commands" in prompt
    assert "Point the user there (or read it yourself" not in prompt
