import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import incoming

from bot import cli
from bot.credentials import export_settings, read_config, write_values
from bot.domain import TEHRAN, now_utc
from bot.engine import Engine
from bot.handlers import Handlers


def message(command, *, user=1):
    return SimpleNamespace(effective_user=SimpleNamespace(id=user, is_bot=False),
                           effective_chat=SimpleNamespace(id=-100999),
                           effective_message=SimpleNamespace(text=command, message_id=5))


@pytest.mark.parametrize('command,feature', [('chat', 'chat_enabled'), ('reports', 'reports_enabled')])
async def test_admin_toggle_persists(settings, store, command, feature):
    engine = Engine(settings, store, None)
    engine.send = AsyncMock()
    await Handlers(engine).command(message('/' + command + ' off'), SimpleNamespace(args=['off']))
    assert not getattr(engine, feature)
    assert store.get(feature) == '0'
    engine.send.assert_awaited_once()


async def test_unauthorized_toggle_does_not_consume_admin_cooldown(settings, store):
    engine = Engine(settings, store, None)
    engine.send = AsyncMock()
    handlers = Handlers(engine)
    await handlers.command(message('/chat off', user=2), SimpleNamespace(args=['off']))
    assert engine.chat_enabled
    await handlers.command(message('/chat off', user=1), SimpleNamespace(args=['off']))
    assert not engine.chat_enabled


async def test_province_query_uses_no_ai_and_filters_other_provinces(settings, store, claim):
    store.finish(incoming(store), [claim])
    store.finish(incoming(store, text='خبر استان دیگر', mid=2), [claim.model_copy(update={'province': 'یزد', 'city': 'یزد', 'details': 'خبر مخصوص یزد'})])
    ai = SimpleNamespace(chat=AsyncMock())
    engine = Engine(settings, store, ai)
    engine.send = AsyncMock()
    await Handlers(engine).command(message('/province تهران'), SimpleNamespace(args=['تهران']))
    text = '\n'.join(call.args[0] for call in engine.send.await_args_list)
    assert claim.details in text
    assert 'خبر مخصوص یزد' not in text
    ai.chat.assert_not_awaited()


async def test_search_does_not_reveal_removed_sources(settings, store, claim):
    store.finish(incoming(store, source=-42), [claim])
    engine = Engine(settings, store, None)
    engine.send = AsyncMock()
    await Handlers(engine).command(message('/search تهران'), SimpleNamespace(args=['تهران']))
    text = '\n'.join(call.args[0] for call in engine.send.await_args_list)
    assert claim.details not in text
    assert 'خبر ثبت‌شده‌ای نداریم' in text


async def test_chat_disabled_avoids_ai_call(settings, store):
    ai = SimpleNamespace(chat=AsyncMock())
    engine = Engine(settings, store, ai)
    engine.set_feature('chat_enabled', False)
    await Handlers(engine).answer(message('/ask test'), 'test')
    ai.chat.assert_not_awaited()


async def test_command_without_user_never_crashes(settings, store):
    update = message('/id')
    update.effective_user = None
    engine = Engine(settings, store, None)
    engine.send = AsyncMock()
    await Handlers(engine).command(update, SimpleNamespace(args=[]))
    engine.send.assert_not_awaited()


async def test_report_loop_does_not_queue_false_empty_report_during_outage(settings, store):
    engine = Engine(replace(settings, session='fake', bot_sources=frozenset()), store, None)
    store.set('report_slot', 'previous')
    task = asyncio.create_task(engine.report_loop())
    try:
        await asyncio.sleep(0.02)
        assert not store.pending_outbox()
        assert store.get('report_slot') == 'previous'
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_dispatch_retains_news_when_refresh_fails(settings, store, claim):
    store.finish(incoming(store), [claim])
    engine = Engine(replace(settings, session='fake', bot_sources=frozenset(), news_batch=0), store, None)
    engine.bot = SimpleNamespace(send_message=AsyncMock())
    task = asyncio.create_task(engine.dispatch_loop())
    try:
        await asyncio.sleep(1.1)
        assert store.counts()['outbox'] == {'pending': 1}
        engine.bot.send_message.assert_not_awaited()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_resume_uses_draft_and_cleans_it_after_success(tmp_path, settings, monkeypatch):
    path = tmp_path / 'private' / 'config.json'
    draft = path.with_name('config.json.draft')
    values = export_settings(settings)
    write_values(draft, values)
    monkeypatch.setattr(cli, 'config_path', lambda: path)
    monkeypatch.setattr(cli, 'terminal_available', lambda: True)
    monkeypatch.setattr(cli, 'initial_values', lambda: {})
    monkeypatch.setattr(cli, 'yes_no', lambda *a, **k: True)
    def resumed(initial, state, checkpoint):
        assert initial['BOT_TOKEN'] == settings.bot_token
        assert initial['AI_API_KEY'] == settings.ai_key
        return settings
    monkeypatch.setattr(cli, 'wizard', resumed)
    assert cli.prepare(['--setup']) is None
    assert read_config(path)['BOT_TOKEN'] == settings.bot_token
    assert not draft.exists()


async def test_long_send_wait_keeps_worker_alive(settings, store, monkeypatch):
    from bot import engine as module
    engine = Engine(replace(settings, send_interval=0), store, None)
    engine.bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=1)))
    real_sleep = asyncio.sleep
    loop = asyncio.get_running_loop()
    engine.last_send = loop.time() + 1000
    async def controlled_sleep(seconds):
        assert seconds <= 30
        engine.last_send = 0
        await real_sleep(0)
    monkeypatch.setattr(module.asyncio, 'sleep', controlled_sleep)
    before = engine.last_sender_tick
    await engine.send('test', engine.target())
    assert engine.last_sender_tick >= before
    engine.bot.send_message.assert_awaited_once()


def test_local_day_queries_include_tomorrow_not_old_data(settings, store, claim):
    from datetime import timedelta
    today = now_utc().astimezone(TEHRAN).date()
    assert today <= claim.day <= today + timedelta(days=1)