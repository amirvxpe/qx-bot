import warnings
from unittest.mock import AsyncMock

import pytest

from bot import onboarding
from bot.credentials import export_settings
from bot.errors import StartupError


def test_secret_default_is_never_displayed(monkeypatch, capsys):
    prompts = []
    monkeypatch.setattr(onboarding, "secret_input", lambda prompt: prompts.append(prompt) or "")
    assert onboarding.ask("Token", "secret-existing-value", secret=True) == "secret-existing-value"
    assert "secret-existing-value" not in "".join(prompts) + capsys.readouterr().out


def test_refuse_getpass_visible_fallback(monkeypatch):
    from getpass import GetPassWarning

    def fallback(prompt):
        warnings.warn("Cannot hide input", GetPassWarning, stacklevel=2)
        pytest.fail("Must not reach visible input")

    monkeypatch.setattr(onboarding, "getpass", fallback)
    with pytest.raises(StartupError):
        onboarding.secret_input("Token: ")


def test_optional_value_can_be_cleared(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt: "-")
    assert onboarding.ask("Optional", "-100123", optional=True) == ""


def test_folder_wizard_login_generates_session_and_removes_bot_api_exceptions(
    monkeypatch, tmp_path, settings, capsys
):
    from telethon.crypto import AuthKey
    from telethon.sessions import StringSession

    session = StringSession()
    session.set_dc(2, "149.154.167.51", 443)
    session.auth_key = AuthKey(b"\x02" * 256)
    generated = session.save()
    values = export_settings(settings)
    values["TELEGRAM_API_ID"] = "123"
    values["TELEGRAM_API_HASH"] = "a" * 32
    monkeypatch.setattr(onboarding, "terminal_available", lambda: True)
    monkeypatch.setattr(onboarding, "login_account", AsyncMock(return_value=(generated, 44)))
    monkeypatch.setattr(onboarding, "secret_input", lambda prompt: "")
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    monkeypatch.setattr(onboarding, "yes_no", lambda *a, **k: False)
    result = onboarding.wizard(values, tmp_path)
    assert result.session == generated
    assert result.folder_name == "تعطیلی"
    assert not result.bot_sources  # explicit folder only, no leftover .env exceptions
    assert result.admins == settings.admins  # never silently replace an existing admin
    output = capsys.readouterr().out
    assert generated not in output and settings.ai_key not in output


async def test_login_wrong_code_retries_without_requesting_another_code(monkeypatch):
    from types import SimpleNamespace

    from telethon.errors import PhoneCodeInvalidError

    client = AsyncMock()
    client.send_code_request.return_value = SimpleNamespace(phone_code_hash="hidden")
    client.sign_in.side_effect = [PhoneCodeInvalidError(None), None]
    client.get_me.return_value = SimpleNamespace(bot=False, id=44)
    client.session = SimpleNamespace(save=lambda: "hidden-session")
    monkeypatch.setattr(onboarding, "TelegramClient", lambda *a, **k: client)
    monkeypatch.setattr(onboarding, "secret_input", lambda prompt: "hidden-value")
    assert (await onboarding.login_account(123, "a" * 32))[1] == 44
    assert client.send_code_request.await_count == 1
    assert client.sign_in.await_count == 2


async def test_login_flood_wait_does_not_print_account_data(monkeypatch):
    from telethon.errors import FloodWaitError

    client = AsyncMock()
    client.send_code_request.side_effect = FloodWaitError(None, capture=60)
    monkeypatch.setattr(onboarding, "TelegramClient", lambda *a, **k: client)
    monkeypatch.setattr(onboarding, "secret_input", lambda prompt: "hidden-phone")
    with pytest.raises(StartupError, match="cooldown"):
        await onboarding.login_account(123, "a" * 32)
    client.disconnect.assert_awaited_once()


def test_wizard_bot_only_needs_no_session_or_file_edits(monkeypatch, tmp_path, settings, capsys):
    monkeypatch.setattr(onboarding, "terminal_available", lambda: True)
    monkeypatch.setattr(onboarding, "secret_input", lambda prompt: "")
    monkeypatch.setattr("builtins.input", lambda prompt: "2" if "روش پایش" in prompt else "")
    monkeypatch.setattr(onboarding, "yes_no", lambda *a, **k: False)
    result = onboarding.wizard(export_settings(settings), tmp_path)
    assert result.bot_sources == settings.bot_sources
    assert not result.session
    output = capsys.readouterr().out
    assert settings.bot_token not in output and settings.ai_key not in output


async def test_login_account_handles_2fa_without_printing_secrets(monkeypatch, capsys):
    from types import SimpleNamespace

    from telethon.errors import SessionPasswordNeededError

    client = AsyncMock()
    client.send_code_request.return_value = SimpleNamespace(phone_code_hash="not-printed-hash")
    client.sign_in.side_effect = [SessionPasswordNeededError(None), None]
    client.get_me.return_value = SimpleNamespace(bot=False, id=123)
    client.session = SimpleNamespace(save=lambda: "generated-secret-session")
    monkeypatch.setattr(onboarding, "TelegramClient", lambda *a, **k: client)
    replies = iter(["+989000000000", "not-printed-code", "not-printed-password"])
    monkeypatch.setattr(onboarding, "secret_input", lambda prompt: next(replies))
    session, user_id = await onboarding.login_account(123, "a" * 32)
    assert session == "generated-secret-session" and user_id == 123
    assert client.sign_in.await_count == 2
    client.disconnect.assert_awaited_once()
    output = capsys.readouterr().out
    assert "generated-secret-session" not in output and "not-printed-code" not in output


async def test_login_disconnects_and_sanitizes_failure(monkeypatch):
    client = AsyncMock()
    client.connect.side_effect = RuntimeError("do-not-log-server-secret")
    monkeypatch.setattr(onboarding, "TelegramClient", lambda *a, **k: client)
    with pytest.raises(StartupError) as caught:
        await onboarding.login_account(123, "a" * 32)
    assert "do-not-log-server-secret" not in str(caught.value)
    client.disconnect.assert_awaited_once()
