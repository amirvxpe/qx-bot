import asyncio
from contextlib import suppress
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import incoming
from telegram.error import BadRequest, NetworkError, RetryAfter

from bot.domain import Extraction
from bot.engine import Engine, quiet


@pytest.mark.parametrize(
    "hour,start,end,expected",
    [
        (0, 0, 0, False),
        (23, 23, 7, True),
        (6, 23, 7, True),
        (7, 23, 7, False),
        (12, 23, 7, False),
        (14, 12, 15, True),
    ],
)
def test_quiet(hour, start, end, expected):
    assert quiet(hour, start, end) is expected


async def wait_until(predicate):
    async with asyncio.timeout(5):
        while not predicate():  # noqa: ASYNC110 -- polling a synchronous SQLite state in tests only
            await asyncio.sleep(0.01)


async def stop(task):
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


async def test_full_news_pipeline_and_exact_repost(settings, store, claim):
    ai = SimpleNamespace(extract=AsyncMock(return_value=Extraction(claims=[claim])))
    engine = Engine(replace(settings, news_batch=0, send_interval=0), store, ai)
    engine.bot = SimpleNamespace(
        send_message=AsyncMock(return_value=SimpleNamespace(message_id=55))
    )
    incoming(store)
    store.db.execute("UPDATE incoming SET state='pending'")
    extract = asyncio.create_task(engine.extract_loop())
    dispatch = asyncio.create_task(engine.dispatch_loop())
    try:
        await wait_until(lambda: store.counts()["outbox"].get("sent") == 1)
        incoming(store, source=-100123, mid=2)
        store.db.execute("UPDATE incoming SET state='pending' WHERE state='processing'")
        await wait_until(lambda: store.counts()["incoming"].get("done") == 2)
        assert ai.extract.await_count == 1
        assert engine.bot.send_message.await_count == 1
    finally:
        await stop(extract)
        await stop(dispatch)


@pytest.mark.parametrize(
    "error,state",
    [
        (NetworkError("test"), "uncertain"),
        (BadRequest("test"), "failed"),
        (RetryAfter(2), "pending"),
    ],
)
async def test_delivery_failure_states(settings, store, error, state):
    engine = Engine(replace(settings, send_interval=0), store, None)
    engine.bot = SimpleNamespace(send_message=AsyncMock(side_effect=error))
    store.enqueue_report("test", ["test"])
    oid = store.prepare_batch(store.pending_outbox(), "test", engine.target())
    task = asyncio.create_task(engine.dispatch_loop())
    try:
        await wait_until(
            lambda: (
                store.db.execute("SELECT attempts FROM outbox WHERE id=?", (oid,)).fetchone()[0]
                == 1
            )
        )
        assert (
            store.db.execute("SELECT state FROM outbox WHERE id=?", (oid,)).fetchone()[0] == state
        )
    finally:
        await stop(task)


async def test_revoked_source_not_passed_to_ai(settings, store):
    ai = SimpleNamespace(extract=AsyncMock())
    engine = Engine(settings, store, ai)
    incoming(store, source=-42)
    store.db.execute("UPDATE incoming SET state='pending'")
    task = asyncio.create_task(engine.extract_loop())
    try:
        await wait_until(lambda: store.counts()["incoming"].get("discarded") == 1)
        ai.extract.assert_not_awaited()
    finally:
        await stop(task)


async def test_policy_gate_before_network(settings, store):
    engine = Engine(replace(settings, send_interval=0), store, None)
    engine.bot = SimpleNamespace(send_message=AsyncMock())
    assert await engine.send("test", engine.target(), permitted=lambda: False) is None
    engine.bot.send_message.assert_not_awaited()


def test_late_older_input_cannot_undo_newer_fact(store, claim):
    old = incoming(store, text="خبر قدیمی", mid=1)
    new = incoming(store, text="خبر جدید", mid=2)
    store.finish(new, [claim.model_copy(update={"status": "open"})])
    store.finish(old, [claim])
    assert store.facts()[0]["status"] == "open"
