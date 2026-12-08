import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from conftest import incoming

from bot import cli, onboarding
from bot.ai import AI, AIUnavailable
from bot.credentials import export_settings, read_config, write_config
from bot.engine import Engine
from bot.errors import StartupError
from bot.folder import Source
from bot.storage import Store
from scripts.backup import backup_database


def test_two_processes_cannot_recover_each_others_queue(tmp_path):
    path = str(tmp_path / 'db.sqlite3')
    first = Store(path)
    try:
        first.enqueue_report('test', ['test'])
        oid = first.prepare_batch(first.pending_outbox(), 'test', -1001)
        first.mark_sending(oid)
        with pytest.raises(StartupError, match='Another bot process'):
            Store(path)
        assert first.db.execute('SELECT state FROM outbox WHERE id=?', (oid,)).fetchone()[0] == 'sending'
    finally:
        first.close()
    reopened = Store(path)
    assert reopened.uncertain()[0]['id'] == oid
    reopened.close()


def test_visible_input_uses_input_and_resets_to_hidden(monkeypatch):
    monkeypatch.setattr('builtins.input', lambda prompt: 'visible-test-value')
    monkeypatch.setattr(onboarding, 'getpass', lambda prompt: 'hidden-test-value')
    with onboarding.input_visibility(True):
        assert onboarding.secret_input('Key (hidden): ') == 'visible-test-value'
    assert onboarding.secret_input('Key: ') == 'hidden-test-value'


def test_editor_only_changes_selected_field_and_preserves_secrets(settings, tmp_path, monkeypatch, capsys):
    keys = list(export_settings(settings))
    choices = iter([str(keys.index('AI_MODEL') + 1), 'new-model', '0'])
    monkeypatch.setattr('builtins.input', lambda prompt: next(choices))
    checkpoints = []
    result = onboarding.editor(export_settings(settings), tmp_path, lambda values: checkpoints.append(values.copy()))
    assert result.ai_model == 'new-model'
    assert result.bot_token == settings.bot_token and result.ai_key == settings.ai_key
    assert checkpoints[-1]['AI_MODEL'] == 'new-model'
    output = capsys.readouterr().out
    assert settings.bot_token not in output and settings.ai_key not in output


def test_setup_interruption_keeps_draft_not_active_config(tmp_path, settings, monkeypatch):
    path = tmp_path / 'private' / 'config.json'
    monkeypatch.setattr(cli, 'config_path', lambda: path)
    monkeypatch.setattr(cli, 'terminal_available', lambda: True)
    monkeypatch.setattr(cli, 'initial_values', lambda: {})
    monkeypatch.setattr(cli, 'yes_no', lambda *a, **k: True)

    def interrupted(values, state, checkpoint):
        checkpoint({'BOT_TOKEN': settings.bot_token})
        raise KeyboardInterrupt()

    monkeypatch.setattr(cli, 'wizard', interrupted)
    with pytest.raises(KeyboardInterrupt):
        cli.prepare(['--setup'])
    assert not path.exists()
    draft = path.with_name('config.json.draft')
    assert read_config(draft) == {'BOT_TOKEN': settings.bot_token}


def test_saved_settings_reused_without_wizard(tmp_path, settings, monkeypatch):
    path = tmp_path / 'private' / 'config.json'
    write_config(path, settings)
    monkeypatch.setattr(cli, 'config_path', lambda: path)
    monkeypatch.setattr(cli, 'terminal_available', lambda: True)
    monkeypatch.setattr(cli, 'yes_no', lambda *a, **k: True)
    monkeypatch.setattr(cli, 'wizard', lambda *a: pytest.fail('Should not prompt again'))
    assert cli.prepare([]) == settings


async def test_transient_folder_refresh_defers_incoming_without_discarding(settings, store):
    engine = Engine(replace(settings, session='fake', bot_sources=frozenset()), store, SimpleNamespace(extract=AsyncMock()))
    row = incoming(store)
    store.db.execute("UPDATE incoming SET state='pending'")
    task = asyncio.create_task(engine.extract_loop())
    try:
        async with asyncio.timeout(3):
            while store.db.execute('SELECT next_attempt FROM incoming WHERE id=?', (row['id'],)).fetchone()[0] == 0:  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        assert store.counts()['incoming'] == {'pending': 1}
        engine.ai.extract.assert_not_awaited()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_removed_source_is_not_temporary(settings, store):
    from bot.domain import now_utc
    engine = Engine(replace(settings, session='fake', bot_sources=frozenset()), store, None)
    engine.monitor.healthy = True
    engine.monitor.last_refresh = now_utc()
    engine.monitor.sources = {-42: Source(-42, 'allowed')}
    assert not engine.monitor.temporarily_unavailable(-100123)
    assert not engine.monitor.allowed(-100123)


def test_runtime_feature_toggles_survive_restart(settings, store):
    first = Engine(settings, store, None)
    first.set_feature('chat_enabled', False)
    first.set_feature('reports_enabled', False)
    second = Engine(settings, store, None)
    assert not second.chat_enabled and not second.reports_enabled
    with pytest.raises(ValueError):
        first.set_feature('unsupported', True)


async def test_malformed_ai_choice_is_handled_not_crash(settings, store):
    ai = AI(settings, store)
    await ai.client.aclose()
    ai.client = httpx.AsyncClient(base_url='https://example.invalid/', transport=httpx.MockTransport(lambda request: httpx.Response(200, json={'choices': [42]})))
    try:
        with pytest.raises(AIUnavailable):
            await ai.completion('system', 'user')
    finally:
        await ai.close()


def test_consistent_backup_does_not_copy_credentials(tmp_path, claim):
    source = tmp_path / 'source.sqlite3'
    store = Store(str(source))
    try:
        store.finish(incoming(store), [claim])
        target = tmp_path / 'private' / 'backup.sqlite3'
        backup_database(source, target)
        backup = Store(str(target))
        assert len(backup.facts()) == 1
        assert backup.get('BOT_TOKEN') is None
        backup.close()
        with pytest.raises(StartupError):
            backup_database(source, target)
    finally:
        store.close()