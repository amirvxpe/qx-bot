import os
from datetime import timedelta

import pytest

from bot.config import Settings
from bot.domain import TEHRAN, Claim, now_utc
from bot.storage import Store

os.environ["PTB_TIMEDELTA"] = "1"


@pytest.fixture
def store():
    db = Store(":memory:")
    yield db
    db.close()


@pytest.fixture
def settings():
    return Settings(
        bot_token="12345:test-only-token",
        admins=frozenset({1}),
        ai_key="test-only-key",
        bot_sources=frozenset({-100123}),
        target_chat_id=-100999,
    )


@pytest.fixture
def claim():
    return Claim(
        province="تهران",
        city="تهران",
        day=now_utc().astimezone(TEHRAN).date() + timedelta(days=1),
        sector="school",
        status="remote",
        shift="morning",
        audience="all",
        scope="",
        details="مدارس شهر تهران فردا صبح غیرحضوری است.",
        evidence="مدارس شهر تهران فردا صبح غیرحضوری است.",
    )


def incoming(
    store, text="مدارس شهر تهران فردا صبح غیرحضوری است.", *, source=-100123, mid=1, trusted=False
):
    assert store.ingest(
        source_id=source,
        message_id=mid,
        source_name="خبر تست",
        source_link="",
        text=text,
        published=now_utc().isoformat(),
        trusted=trusted,
        limit=100,
    )
    return store.take_incoming()
