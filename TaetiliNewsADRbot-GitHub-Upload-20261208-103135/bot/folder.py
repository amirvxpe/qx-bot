"""Fail-closed, explicit folder allowlist. No auto-joining or private-chat processing."""

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime

from telethon import TelegramClient, events, functions, types, utils
from telethon.errors import FloodWaitError
from telethon.sessions import StringSession

from bot.config import Settings
from bot.domain import normalize, now_utc, relevant
from bot.errors import StartupError
from bot.storage import Store

log = logging.getLogger(__name__)
AUTO_FLAGS = ("contacts", "non_contacts", "groups", "broadcasts", "bots")


class FolderError(Exception):
    pass


def folder_peer_ids(filters, name: str) -> set[int]:
    matches = [
        f
        for f in filters
        if normalize(getattr(getattr(f, "title", ""), "text", getattr(f, "title", "")))
        == normalize(name)
    ]
    if len(matches) != 1:
        raise FolderError("folder_missing_or_duplicate")
    folder = matches[0]
    if any(getattr(folder, flag, False) for flag in AUTO_FLAGS):
        raise FolderError("automatic_categories_not_allowed")
    # State-based folders could leak new messages before a later refresh sees them hidden.
    if any(
        getattr(folder, flag, False)
        for flag in ("exclude_read", "exclude_muted", "exclude_archived")
    ):
        raise FolderError("dynamic_exclusions_not_allowed")
    peers = list(getattr(folder, "include_peers", [])) + list(getattr(folder, "pinned_peers", []))
    allowed = {
        utils.get_peer_id(p)
        for p in peers
        if isinstance(p, (types.InputPeerChannel, types.InputPeerChat))
    }
    excluded = {utils.get_peer_id(p) for p in getattr(folder, "exclude_peers", [])}
    return allowed - excluded


@dataclass(frozen=True)
class Source:
    id: int
    title: str
    username: str = ""

    def link(self, message_id: int) -> str:
        # Private invite links and access hashes are never exposed in the destination.
        return f"https://t.me/{self.username}/{message_id}" if self.username else ""


class Monitor:
    def __init__(self, settings: Settings, store: Store, target):
        self.s = settings
        self.store = store
        self.target = target
        self.client: TelegramClient | None = None
        self.sources: dict[int, Source] = {}
        self.healthy = not bool(settings.session)
        self.error = "not_started" if settings.session else "disabled"
        self.last_refresh: datetime | None = None
        self.refresh_lock = asyncio.Lock()
        self.next_refresh = 0.0

    def allowed(self, source_id: int) -> bool:
        if source_id == self.target():
            return False
        if source_id in self.s.bot_sources:
            return source_id < 0
        fresh = (
            self.last_refresh is not None
            and (now_utc() - self.last_refresh).total_seconds() <= self.s.folder_refresh * 2 + 15
        )
        return self.healthy and fresh and source_id in self.sources

    def temporarily_unavailable(self, source_id: int) -> bool:
        if source_id in self.s.bot_sources or not self.s.session or source_id == self.target():
            return False
        fresh = self.last_refresh is not None and (now_utc() - self.last_refresh).total_seconds() <= self.s.folder_refresh * 2 + 15
        return not self.healthy or not fresh

    def ingest(
        self,
        *,
        source_id: int,
        message_id: int,
        name: str,
        link: str,
        text: str,
        published: datetime,
    ):
        if not self.allowed(source_id) or not text or not relevant(text):
            return
        age = (now_utc() - published).total_seconds()
        if age < -300 or age > self.s.max_age_hours * 3600:
            return
        ok = self.store.ingest(
            source_id=source_id,
            message_id=message_id,
            source_name=name,
            source_link=link,
            text=text,
            published=published.isoformat(),
            trusted=source_id in self.s.trusted_sources,
            limit=self.s.queue_size,
        )
        if not ok:
            log.debug("Incoming item skipped (duplicate or queue capacity).")

    async def start(self):
        if not self.s.session:
            return
        try:
            session = StringSession(self.s.session)
        except Exception:
            raise StartupError(
                "TELEGRAM_SESSION is malformed. Recreate locally and paste only the session value into Railway Variables (no quotes or key name)."
            ) from None
        self.client = TelegramClient(
            session,
            self.s.api_id,
            self.s.api_hash,
            receive_updates=False,
            flood_sleep_threshold=0,
            device_model="Closure Source Monitor",
            system_version="Railway",
        )
        await self.client.connect()
        if not await self.client.is_user_authorized():
            raise StartupError(
                "TELEGRAM_SESSION is no longer authorized. Create a new session locally using python -m scripts.create_session; never enter login codes on Railway or in chat."
            )
        me = await self.client.get_me()
        if me is None or me.bot:
            raise StartupError(
                "TELEGRAM_SESSION must belong to a user account, not a bot. Generate a user session locally."
            )
        self.client.add_event_handler(self.on_message, events.NewMessage())
        self.client.add_event_handler(self.on_message, events.MessageEdited())
        await self.refresh()
        await self.client.set_receive_updates(True)

    async def refresh(self):
        async with self.refresh_lock:
            await self._refresh()

    async def _refresh(self):
        if not self.client:
            return
        if now_utc().timestamp() < self.next_refresh:
            self.healthy = False
            self.sources = {}
            return
        # Empty permissions before any network request; failed refresh never preserves stale access.
        self.healthy = False
        self.sources = {}
        try:
            result = await self.client(functions.messages.GetDialogFiltersRequest())
            # Telethon versions/layers used both a vector and messages.DialogFilters.
            peer_ids = folder_peer_ids(getattr(result, "filters", result), self.s.folder_name)
            source_map = {}
            input_peers = {}
            # Only inspect explicit channel/group entities. No iter_dialogs over personal chats.
            filters = getattr(result, "filters", result)
            for folder in filters:
                title = getattr(folder, 'title', '')
                if normalize(getattr(title, 'text', title)) != normalize(self.s.folder_name):
                    continue
                peers = list(getattr(folder, "include_peers", [])) + list(
                    getattr(folder, "pinned_peers", [])
                )
                for peer in peers:
                    if not isinstance(peer, (types.InputPeerChannel, types.InputPeerChat)):
                        continue
                    pid = utils.get_peer_id(peer)
                    if pid not in peer_ids or pid == self.target() or pid in input_peers:
                        continue
                    input_peers[pid] = peer
            channels = [
                types.InputChannel(p.channel_id, p.access_hash)
                for p in input_peers.values()
                if isinstance(p, types.InputPeerChannel)
            ]
            groups = [p.chat_id for p in input_peers.values() if isinstance(p, types.InputPeerChat)]
            entities = []
            # Batch lookups avoid one RPC per source on every refresh. Never fetch private users.
            for start in range(0, len(channels), 100):
                response = await self.client(
                    functions.channels.GetChannelsRequest(channels[start : start + 100])
                )
                entities.extend(response.chats)
            for start in range(0, len(groups), 100):
                response = await self.client(
                    functions.messages.GetChatsRequest(groups[start : start + 100])
                )
                entities.extend(response.chats)
            for entity in entities:
                pid = utils.get_peer_id(entity)
                if (
                    pid not in peer_ids
                    or pid == self.target()
                    or not isinstance(entity, (types.Channel, types.Chat))
                    or getattr(entity, "left", False)
                    or getattr(entity, "noforwards", False)
                    or getattr(entity, "deactivated", False)
                    or getattr(entity, "migrated_to", None)
                ):
                    continue
                source_map[pid] = Source(pid, entity.title, getattr(entity, "username", None) or "")
            self.sources = source_map
            self.healthy = True
            self.error = ""
            self.last_refresh = now_utc()
        except Exception as exc:
            self.sources = {}
            if isinstance(exc, FloodWaitError):
                self.next_refresh = now_utc().timestamp() + exc.seconds + 1
            self.error = str(exc) if isinstance(exc, FolderError) else type(exc).__name__
            log.warning("Folder refresh blocked: %s", self.error)

    async def loop(self):
        while True:
            await asyncio.sleep(self.s.folder_refresh)
            if self.client:
                await self.refresh()

    async def on_message(self, event):
        # Do not read body, sender, or entities until the group/channel ID has passed policy.
        source_id = event.chat_id
        if not self.allowed(source_id) or source_id not in self.sources:
            return
        message = event.message
        if getattr(message, "out", False) or getattr(message, "noforwards", False):
            return
        source = self.sources[source_id]
        self.ingest(
            source_id=source_id,
            message_id=message.id,
            name=source.title,
            link=source.link(message.id),
            text=message.message or "",
            published=message.date,
        )

    async def stop(self):
        if self.client:
            await self.client.disconnect()
