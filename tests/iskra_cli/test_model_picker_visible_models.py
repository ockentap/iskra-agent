"""tests for the picker visibility allowlist (``model_picker_visible_models``)."""

from iskra_cli import model_switch_providers as msp


class _Info:
    def __init__(self, paid: bool):
        self._paid = paid

    def has_cost_data(self) -> bool:
        return self._paid


def test_allowlist_keeps_named_and_free_and_hides_other_paid(monkeypatch):
    monkeypatch.setattr(
        "iskra_cli.config.load_config_readonly",
        lambda: {"model_picker_visible_models": {"opencode-go": ["deepseek-v4.1-flash", "hy4-flash"]}},
    )
    # models.dev: glm-5.3 paid; beam-contributor has no positive cost (free)
    monkeypatch.setattr(
        "agent.models_dev.get_model_info",
        lambda provider, model: None if model == "unknown-paid" else _Info(paid=(model == "glm-5.3")),
    )
    spent = {"slug": "opencode-go", "models": ["deepseek-v4.1-flash", "glm-5.3", "hy4-flash", "beam-contributor",
                                               "iceman-contributor-free", "unknown-paid"], "total_models": 6}
    other = {"slug": "openrouter", "models": ["x/y"], "total_models": 1}
    rows = [spent, other]

    msp._apply_picker_visible_models(rows)

    assert spent["models"] == [
        "deepseek-v4.1-flash", "hy4-flash", "beam-contributor", "iceman-contributor-free",
    ]
    assert spent["total_models"] == 4
    assert other["models"] == ["x/y"]


def test_no_config_is_a_noop(monkeypatch):
    monkeypatch.setattr("iskra_cli.config.load_config_readonly", dict)
    row = {"slug": "opencode-go", "models": ["glm-5.3", "hy4-flash"], "total_models": 2}
    msp._apply_picker_visible_models([row])
    assert row["models"] == ["glm-5.3", "hy4-flash"]
    assert row["total_models"] == 2


def test_current_model_survives_finalize(monkeypatch):
    """The active model is injected after the filter, so an unlisted current model stays visible."""
    monkeypatch.setattr(
        "iskra_cli.config.load_config_readonly",
        lambda: {"model_picker_visible_models": {"opencode-go": ["hy4-flash"]}},
    )
    monkeypatch.setattr("agent.models_dev.get_model_info", lambda provider, model: _Info(paid=True))
    row = {"slug": "opencode-go", "is_current": True, "models": ["hy4-flash", "glm-5.3"], "total_models": 2}
    msp._finalize_picker_rows([row], user_providers={}, current_model="glm-5.3")
    assert row["models"] == ["glm-5.3", "hy4-flash"]
