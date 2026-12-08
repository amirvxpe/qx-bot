import json
import os
import stat
from dataclasses import replace

import pytest

from bot.config import Settings
from bot.credentials import ENV_FIELDS, export_settings, read_config, write_config
from bot.errors import StartupError


def test_config_roundtrip_is_valid_and_does_not_save_unrelated_environment(
    tmp_path, settings, monkeypatch
):
    monkeypatch.setenv("UNRELATED_SECRET", "do-not-save")
    path = tmp_path / "private" / "config.json"
    write_config(path, settings)
    loaded = read_config(path)
    assert Settings.from_mapping(loaded) == settings
    assert "UNRELATED_SECRET" not in loaded
    assert "do-not-save" not in path.read_text(encoding="utf-8")
    assert set(loaded) == set(ENV_FIELDS)


def test_overwrite_requires_explicit_consent(tmp_path, settings):
    path = tmp_path / "private" / "config.json"
    write_config(path, settings)
    changed = replace(settings, ai_key="new-test-key")
    with pytest.raises(StartupError):
        write_config(path, changed)
    assert read_config(path)["AI_API_KEY"] == settings.ai_key
    write_config(path, changed, overwrite=True)
    assert read_config(path)["AI_API_KEY"] == "new-test-key"
    assert not list(path.parent.glob(".setup-*"))


def test_malformed_config_safe_error(tmp_path):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    path = private / "config.json"
    path.write_text("private-invalid-json-value", encoding="utf-8")
    path.chmod(0o600)
    with pytest.raises(StartupError) as caught:
        read_config(path)
    assert "private-invalid-json-value" not in str(caught.value)


@pytest.mark.parametrize("payload", [[], {"UNKNOWN_SECRET": "value"}, {"BOT_TOKEN": 123}])
def test_invalid_config_structure(tmp_path, payload):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    path = private / "config.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    path.chmod(0o600)
    with pytest.raises(StartupError):
        read_config(path)


@pytest.mark.skipif(os.name != "posix", reason="POSIX file mode enforcement")
def test_linux_private_file_and_directory_permissions(tmp_path, settings):
    path = tmp_path / "private" / "config.json"
    write_config(path, settings)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    path.chmod(0o644)
    with pytest.raises(StartupError):
        read_config(path)
    path.chmod(0o600)
    path.parent.chmod(0o755)
    with pytest.raises(StartupError):
        read_config(path)


def test_foreign_owner_or_permissions_fail_closed(monkeypatch):
    from types import SimpleNamespace

    import bot.credentials as module

    monkeypatch.setattr(module.os, "name", "posix")
    monkeypatch.setattr(module.os, "getuid", lambda: 1000, raising=False)
    with pytest.raises(StartupError):
        module.check_owner(SimpleNamespace(st_uid=1001, st_mode=stat.S_IFREG | 0o600))
    with pytest.raises(StartupError):
        module.check_owner(SimpleNamespace(st_uid=1000, st_mode=stat.S_IFREG | 0o644))


@pytest.mark.skipif(os.name != "posix", reason="Linux symlink support")
def test_never_follows_config_symlink(tmp_path, settings):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    real = private / "real.json"
    write_config(real, settings)
    link = private / "config.json"
    link.symlink_to(real)
    with pytest.raises(StartupError):
        read_config(link)
    with pytest.raises(StartupError):
        write_config(link, settings, overwrite=True)


def test_export_ids_and_optional_fields(settings):
    values = export_settings(replace(settings, target_chat_id=None, admins=frozenset({5, 1})))
    assert values["ADMIN_USER_IDS"] == "1,5"
    assert values["TARGET_CHAT_ID"] == ""


def test_saved_config_diagnostic_does_not_load_dotenv(tmp_path, settings, monkeypatch, capsys):
    from scripts.check_config import main

    path = tmp_path / "private" / "config.json"
    write_config(path, settings)
    monkeypatch.setattr(
        "bot.config.load_dotenv", lambda: pytest.fail("Saved config must not read .env")
    )
    main(["--config", str(path)])
    output = capsys.readouterr().out
    assert "PASS" in output
    assert settings.bot_token not in output
