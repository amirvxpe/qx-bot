from unittest.mock import Mock

import pytest

from bot import cli
from bot.credentials import export_settings, write_config
from bot.errors import ConfigError, StartupError


@pytest.fixture
def cli_environment(monkeypatch, tmp_path):
    path = tmp_path / "private" / "config.json"
    monkeypatch.setattr(cli, "config_path", lambda: path)
    monkeypatch.setattr(cli, "data_directory", lambda: tmp_path / "state")
    monkeypatch.setattr(cli, "initial_values", lambda: {})
    monkeypatch.setattr(cli, "terminal_available", lambda: True)
    return path


def test_first_foreground_start_prompts_without_touching_env(
    cli_environment, settings, monkeypatch
):
    wizard = Mock(return_value=settings)
    monkeypatch.setattr(cli, "wizard", wizard)
    monkeypatch.setattr(cli, "yes_no", lambda *a, **k: False)
    assert cli.prepare([]) == settings
    wizard.assert_called_once()
    assert not cli_environment.exists()


def test_no_save_never_writes_credentials(cli_environment, settings, monkeypatch):
    monkeypatch.setattr(cli, "wizard", lambda *a: settings)
    monkeypatch.setattr(cli, "write_config", lambda *a, **k: pytest.fail("Must not save"))
    monkeypatch.setattr(cli, 'yes_no', lambda *a, **k: False)
    assert cli.prepare(["--interactive", "--no-save"]) == settings
    assert not cli_environment.exists()


def test_setup_saves_then_exits_without_running_service(cli_environment, settings, monkeypatch):
    monkeypatch.setattr(cli, "wizard", lambda *a: settings)
    monkeypatch.setattr(cli, 'yes_no', lambda *a, **k: False)
    assert cli.prepare(["--setup"]) is None
    assert cli_environment.exists()


def test_unattended_uses_saved_file_no_terminal_no_prompt(cli_environment, settings, monkeypatch):
    write_config(cli_environment, settings)
    monkeypatch.setattr(cli, "terminal_available", lambda: False)
    monkeypatch.setattr(cli, "wizard", lambda *a: pytest.fail("Must not prompt"))
    monkeypatch.setattr(
        cli.Settings, "from_env", lambda: pytest.fail("Explicit file is authoritative")
    )
    assert cli.prepare(["--non-interactive", "--config", str(cli_environment)]) == settings


def test_headless_first_start_uses_environment(cli_environment, settings, monkeypatch):
    monkeypatch.setattr(cli, "terminal_available", lambda: False)
    monkeypatch.setattr(cli.Settings, "from_env", lambda: settings)
    monkeypatch.setattr(cli, "wizard", lambda *a: pytest.fail("Must not prompt"))
    assert cli.prepare([]) == settings


def test_explicit_missing_config_never_falls_back(cli_environment):
    with pytest.raises(StartupError, match="does not exist"):
        cli.prepare(["--non-interactive", "--config", str(cli_environment)])


def test_setup_requires_terminal(cli_environment, monkeypatch):
    monkeypatch.setattr(cli, "terminal_available", lambda: False)
    with pytest.raises(StartupError, match="interactive terminal"):
        cli.prepare(["--setup"])


def test_do_not_overwrite_saved_without_confirmation(cli_environment, settings, monkeypatch):
    from dataclasses import replace

    from bot.credentials import read_config

    write_config(cli_environment, settings)
    monkeypatch.setattr(cli, "editor", lambda *a: replace(settings, ai_key="new-secret"))
    monkeypatch.setattr(cli, "yes_no", lambda *a, **k: False)
    assert cli.prepare(["--setup"]) is None
    assert read_config(cli_environment)["AI_API_KEY"] == settings.ai_key


def test_environment_not_required_for_mapping(settings, monkeypatch):
    monkeypatch.setattr("bot.config.load_dotenv", lambda: pytest.fail("Do not read .env"))
    assert cli.Settings.from_mapping(export_settings(settings)) == settings
    with pytest.raises(ConfigError):
        cli.Settings.from_mapping({})


def test_no_secret_command_line_options():
    with pytest.raises(SystemExit):
        cli.parse_args(["--bot-token", "must-not-use-command-line"])
