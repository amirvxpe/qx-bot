from dataclasses import replace
from types import SimpleNamespace

import pytest
from telethon import types

from bot.folder import FolderError, Monitor, folder_peer_ids


def folder(**kwargs):
    return SimpleNamespace(
        title=SimpleNamespace(text="تعطیلی"),
        include_peers=[types.InputPeerChannel(123, 456), types.InputPeerUser(777, 888)],
        pinned_peers=[types.InputPeerChat(42)],
        exclude_peers=[],
        **kwargs,
    )


def test_only_explicit_groups_and_channels():
    assert folder_peer_ids([folder()], "تعطیلی") == {-1000000000123, -42}


def test_legacy_title_supported():
    f = folder()
    f.title = "تعطیلی"
    assert folder_peer_ids([f], "تعطیلی")


def test_excluded_peer():
    f = folder()
    f.exclude_peers = f.include_peers[:1]
    assert folder_peer_ids([f], "تعطیلی") == {-42}


@pytest.mark.parametrize(
    "flag",
    [
        "groups",
        "broadcasts",
        "contacts",
        "non_contacts",
        "bots",
        "exclude_read",
        "exclude_muted",
        "exclude_archived",
    ],
)
def test_auto_categories_fail_closed(flag):
    with pytest.raises(FolderError):
        folder_peer_ids([folder(**{flag: True})], "تعطیلی")


def test_missing_and_duplicate_folders():
    with pytest.raises(FolderError):
        folder_peer_ids([], "تعطیلی")
    with pytest.raises(FolderError):
        folder_peer_ids([folder(), folder()], "تعطیلی")


def test_destination_and_personal_never_sources(settings, store):
    monitor = Monitor(settings, store, lambda: -100123)
    assert not monitor.allowed(-100123)
    assert not monitor.allowed(777)


async def test_failed_refresh_clears_old_permissions(settings, store):
    from unittest.mock import AsyncMock

    settings = replace(settings, session="test")
    monitor = Monitor(settings, store, lambda: -100999)
    monitor.client = AsyncMock(side_effect=RuntimeError("network"))
    monitor.sources = {-42: object()}
    monitor.healthy = True
    await monitor.refresh()
    assert monitor.sources == {}
    assert not monitor.healthy
    assert not monitor.allowed(-42)


async def test_refresh_batches_peers_without_fetching_personal_chats(settings, store):
    from unittest.mock import AsyncMock

    from telethon import functions

    from bot.domain import now_utc

    f = folder()

    async def rpc(request):
        if isinstance(request, functions.messages.GetDialogFiltersRequest):
            return SimpleNamespace(filters=[f])
        if isinstance(request, functions.channels.GetChannelsRequest):
            assert len(request.id) == 1
            return SimpleNamespace(
                chats=[
                    types.Channel(
                        id=123,
                        title="آزمایشی",
                        photo=types.ChatPhotoEmpty(),
                        date=now_utc(),
                        broadcast=True,
                        access_hash=456,
                    )
                ]
            )
        if isinstance(request, functions.messages.GetChatsRequest):
            assert request.id == [42]
            return SimpleNamespace(
                chats=[
                    types.Chat(
                        id=42,
                        title="گروه آزمایشی",
                        photo=types.ChatPhotoEmpty(),
                        participants_count=2,
                        date=now_utc(),
                        version=1,
                    )
                ]
            )
        raise AssertionError("Unexpected Telegram request")

    monitor = Monitor(
        replace(settings, session="test", bot_sources=frozenset()), store, lambda: -100999
    )
    monitor.client = AsyncMock(side_effect=rpc)
    await monitor.refresh()
    assert monitor.healthy
    assert monitor.allowed(-1000000000123)
    assert monitor.allowed(-42)
    assert not monitor.allowed(777)
    assert monitor.client.await_count == 3
