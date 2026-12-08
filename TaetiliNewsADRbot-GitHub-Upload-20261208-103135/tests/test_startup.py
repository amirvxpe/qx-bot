from unittest.mock import AsyncMock

import pytest

from bot import __main__ as entry
from bot.errors import ConfigError, ConfigIssue


@pytest.fixture(autouse=True)
def bypass_cli(monkeypatch):
    # Startup logging tests must not depend on a developer's terminal, .env or saved login.
    monkeypatch.setattr(entry, "prepare", lambda argv: object())


def test_main_prints_safe_actionable_config_error(monkeypatch, caplog):
    monkeypatch.setattr(
        entry,
        "run",
        AsyncMock(
            side_effect=ConfigError(
                [
                    ConfigIssue("TELEGRAM_SESSION", "missing; create it locally."),
                    ConfigIssue("DATABASE_PATH", "use /data/bot.sqlite3 on Railway."),
                ]
            )
        ),
    )
    with pytest.raises(SystemExit) as caught:
        entry.main([])
    assert caught.value.code == 1
    assert "Configuration invalid [TELEGRAM_SESSION]" in caplog.text
    assert "Configuration invalid [DATABASE_PATH]" in caplog.text


def test_unexpected_value_error_does_not_expose_message(monkeypatch, caplog):
    monkeypatch.setattr(
        entry, "run", AsyncMock(side_effect=ValueError("secret-value-that-must-not-be-logged"))
    )
    with pytest.raises(SystemExit):
        entry.main([])
    assert "secret-value-that-must-not-be-logged" not in caplog.text
    assert "not necessarily an environment validation error" in caplog.text
