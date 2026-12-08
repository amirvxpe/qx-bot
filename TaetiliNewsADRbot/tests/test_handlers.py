from types import SimpleNamespace
from unittest.mock import AsyncMock

from telegram import MessageEntity
from telegram.constants import ChatType, MessageEntityType

from bot.engine import Engine
from bot.handlers import Handlers


def update(chat_id=-100999, user_id=1, text="/status", chat_type=ChatType.SUPERGROUP):
    user = SimpleNamespace(id=user_id, is_bot=False)
    chat = SimpleNamespace(id=chat_id, type=chat_type)
    message = SimpleNamespace(text=text, message_id=7, entities=[], reply_to_message=None)
    return SimpleNamespace(effective_user=user, effective_chat=chat, effective_message=message)


async def test_nonadmin_cannot_pause_or_rebind(settings, store):
    engine = Engine(settings, store, None)
    engine.send = AsyncMock()
    handlers = Handlers(engine)
    await handlers.command(update(user_id=2, text="/pause"), SimpleNamespace(args=[]))
    assert not engine.paused
    engine.send.assert_not_awaited()


async def test_unrelated_group_not_chatted_with(settings, store):
    engine = Engine(settings, store, None)
    handlers = Handlers(engine)
    handlers.answer = AsyncMock()
    context = SimpleNamespace(bot=SimpleNamespace(id=100, username="testbot"))
    await handlers.conversation(update(chat_id=-42, text="سلام"), context)
    handlers.answer.assert_not_awaited()


async def test_no_unsolicited_group_replies(settings, store):
    handlers = Handlers(Engine(settings, store, None))
    handlers.answer = AsyncMock()
    context = SimpleNamespace(bot=SimpleNamespace(id=100, username="testbot"))
    await handlers.conversation(update(text="سلام بچه‌ها"), context)
    handlers.answer.assert_not_awaited()


async def test_explicit_mention_responds(settings, store):
    handlers = Handlers(Engine(settings, store, None))
    handlers.answer = AsyncMock()
    u = update(text="@testbot سلام")
    u.effective_message.entities = [MessageEntity(MessageEntityType.MENTION, 0, 8)]
    u.effective_message.parse_entity = lambda entity: "@testbot"
    await handlers.conversation(u, SimpleNamespace(bot=SimpleNamespace(id=100, username="testbot")))
    handlers.answer.assert_awaited_once()


def test_registration_and_application_build(settings, store):
    from telegram.ext import Application

    app = Application.builder().token(settings.bot_token).build()
    Handlers(Engine(settings, store, None)).register(app)
    assert len(app.handlers[0]) == 2
    assert len(app.handlers[1]) == 1
