import os
from pathlib import Path

import pytest

from bot.config import Settings
from bot.errors import ConfigError


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr("bot.config.load_dotenv", lambda: None)
    template = Path(".env.example").read_text(encoding="utf-8")
    for key in list(os.environ):
        if key + "=" in template or key.startswith("RAILWAY_"):
            monkeypatch.delenv(key, raising=False)
    for key, value in {
        "BOT_TOKEN": "123:test",
        "AI_API_KEY": "test",
        "ADMIN_USER_IDS": "1",
        "BOT_SOURCE_IDS": "-100123",
    }.items():
        monkeypatch.setenv(key, value)
    return monkeypatch


def test_environment_defaults(env):
    s = Settings.from_env()
    assert s.folder_name == "تعطیلی"
    assert s.ai_model == "gpt-6.1-sol"
    assert s.signature == "@TaetiliNewsADRbot"
    assert "123:test" not in repr(s)


def test_bot_only_mode_with_blank_optional_api_id(env):
    env.setenv("TELEGRAM_API_ID", "")
    assert Settings.from_env().api_id == 0


@pytest.mark.parametrize(
    "key,value",
    [
        ("BOT_TOKEN", ""),
        ("ADMIN_USER_IDS", ""),
        ("AI_API_KEY", ""),
        ("AI_BASE_URL", "http://example.com"),
        ("SEND_INTERVAL_SECONDS", "0"),
        ("TARGET_CHAT_ID", "123"),
        ("AI_CHAT_CALLS_PER_HOUR", "999"),
    ],
)
def test_reject_invalid_configuration(env, key, value):
    env.setenv(key, value)
    with pytest.raises(ValueError):
        Settings.from_env()


def test_railway_requires_data_directory(env):
    env.setenv("RAILWAY_ENVIRONMENT_ID", "test")
    env.setenv("DATABASE_PATH", "./data/test.sqlite3")
    with pytest.raises(ValueError):
        Settings.from_env()


def make_fake_session() -> str:
    from telethon.crypto import AuthKey
    from telethon.sessions import StringSession

    session = StringSession()
    session.set_dc(2, "149.154.167.51", 443)
    session.auth_key = AuthKey(b"\x01" * 256)
    return session.save()


def test_all_missing_settings_reported_together(env):
    for key in ("BOT_TOKEN", "AI_API_KEY", "ADMIN_USER_IDS", "BOT_SOURCE_IDS"):
        env.delenv(key, raising=False)
    with pytest.raises(ConfigError) as caught:
        Settings.from_env()
    assert {i.variable for i in caught.value.issues} == {
        "BOT_TOKEN",
        "AI_API_KEY",
        "ADMIN_USER_IDS",
        "TELEGRAM_SESSION",
    }


@pytest.mark.parametrize(
    "key,value",
    [
        ("ADMIN_USER_IDS", "@not_a_numeric_id"),
        ("ADMIN_USER_IDS", "12،34"),
        ("TELEGRAM_API_ID", "private-invalid-id"),
        ("PORT", "PORT=8080"),
        ("TARGET_CHAT_ID", "https://t.me/private-value"),
        ("BOT_SOURCE_IDS", "[private-source-value]"),
        ("AI_BASE_URL", "https://[broken-private-value"),
        ("TELEGRAM_SESSION", "TELEGRAM_SESSION=private-session-value"),
        ("TELEGRAM_SESSION", '"private-session-value"'),
        ("TELEGRAM_SESSION", "account.session"),
        ("BOT_TOKEN", "bot123:private-value"),
    ],
)
def test_invalid_input_names_variable_never_value(env, key, value):
    env.setenv(key, value)
    with pytest.raises(ConfigError) as caught:
        Settings.from_env()
    assert key in {i.variable for i in caught.value.issues}
    assert value not in str(caught.value)
    assert value not in repr(caught.value)


def test_valid_session_is_checked_offline(env, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Network client must never be created by configuration parsing")

    monkeypatch.setattr("telethon.TelegramClient", forbidden)
    env.setenv("TELEGRAM_SESSION", make_fake_session())
    env.setenv("TELEGRAM_API_ID", "12345")
    env.setenv("TELEGRAM_API_HASH", "1" * 32)
    env.delenv("BOT_SOURCE_IDS")
    assert Settings.from_env().session


def test_railway_default_absolute_database_path(env):
    env.setenv("RAILWAY_ENVIRONMENT_ID", "test")
    env.delenv("DATABASE_PATH", raising=False)
    assert Settings.from_env().db_path == "/data/bot.sqlite3"


def test_explicit_relative_railway_path_remains_rejected(env):
    env.setenv("RAILWAY_ENVIRONMENT_ID", "test")
    env.setenv("DATABASE_PATH", "./data/bot.sqlite3")
    with pytest.raises(ConfigError) as caught:
        Settings.from_env()
    assert "DATABASE_PATH" in str(caught.value)
    assert "/data/bot.sqlite3" in str(caught.value)


def test_check_config_reports_only_safe_diagnostics(env, capsys):
    from scripts.check_config import main

    env.setenv("TELEGRAM_SESSION", "do-not-print-session-value")
    with pytest.raises(SystemExit) as caught:
        main([])
    output = capsys.readouterr().out
    assert caught.value.code == 1
    assert "TELEGRAM_SESSION" in output
    assert "do-not-print-session-value" not in output


def test_check_config_pass_is_not_a_live_connection_test(env, capsys):
    from scripts.check_config import main

    main([])
    output = capsys.readouterr().out
    assert "PASS" in output
    assert "Offline check only" in output
