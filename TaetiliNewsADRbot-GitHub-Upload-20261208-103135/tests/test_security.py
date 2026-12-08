from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bot.domain import now_utc
from bot.engine import Engine
from bot.folder import Monitor, Source
from bot.handlers import Handlers


def test_folder_allowlist_expires_without_refresh(settings, store):
    monitor = Monitor(
        replace(settings, session="test", bot_sources=frozenset()), store, lambda: -100999
    )
    monitor.sources = {-42: Source(-42, "test")}
    monitor.healthy = True
    monitor.last_refresh = now_utc()
    assert monitor.allowed(-42)
    monitor.last_refresh = now_utc() - timedelta(minutes=10)
    assert not monitor.allowed(-42)


async def test_outside_source_body_is_not_read(settings, store):
    monitor = Monitor(settings, store, lambda: -100999)

    class Event:
        chat_id = 3333

        @property
        def message(self):
            raise AssertionError("Personal message content was inspected")

    await monitor.on_message(Event())


async def test_protected_source_message_not_ingested(settings, store):
    engine = Engine(settings, store, None)
    handlers = Handlers(engine)
    message = SimpleNamespace(chat_id=-100123, has_protected_content=True)
    await handlers.source(SimpleNamespace(effective_message=message), None)
    assert not store.counts()["incoming"]


async def test_ai_response_suppressed_when_paused_during_call(settings, store):
    engine = Engine(settings, store, SimpleNamespace())

    async def ai_response(*args):
        engine.paused = True
        return "answer"

    engine.ai.chat = ai_response
    engine.send = AsyncMock()
    # The gating is checked both before the call and before outgoing traffic.
    handlers = Handlers(engine)
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=1, is_bot=False),
        effective_chat=SimpleNamespace(id=-100999),
        effective_message=SimpleNamespace(message_id=2),
    )
    await handlers.answer(update, "آیا تهران تعطیل می‌شود؟")
    engine.send.assert_not_awaited()
