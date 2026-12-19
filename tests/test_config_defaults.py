"""The models a settings file gets when it names none."""

from aihawk.config import Config


def test_every_model_defaults_to_deepseek_flash() -> None:
    fields = Config.__dataclass_fields__
    assert fields["model"].default == "deepseek/deepseek-flash"
    assert fields["quick_model"].default == "deepseek/deepseek-flash"
    assert fields["decision_model"].default == "deepseek/deepseek-flash"
