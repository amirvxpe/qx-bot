import asyncio
import json
import logging
from datetime import datetime, timedelta

from telegram import LinkPreviewOptions
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TelegramError

from bot.ai import AI, AIUnavailable
from bot.config import Settings
from bot.domain import TEHRAN, now_utc
from bot.folder import Monitor
from bot.render import news_deliveries, report_pages
from bot.storage import Store

log = logging.getLogger(__name__)


def quiet(hour: int, start: int, end: int) -> bool:
    if start == end:
        return False
    return start <= hour < end if start < end else hour >= start or hour < end


class Engine:
    def __init__(self, settings: Settings, store: Store, ai: AI):
        self.s = settings
        self.store = store
        self.ai = ai
        self.bot = None
        self.monitor = Monitor(settings, store, self.target)
        self.paused = store.get("paused", "0") == "1"
        self.send_lock = asyncio.Lock()
        self.last_send = 0.0
        self.last_worker_tick = now_utc()
        self.last_report_tick = now_utc()
        self.last_sender_tick = now_utc()
        self.dropped_source_items = 0
        if settings.target_chat_id is not None:
            self.store.set("target", settings.target_chat_id)

    def target(self) -> int | None:
        value = self.store.get("target")
        return int(value) if value else None

    async def start(self, bot):
        self.bot = bot
        await self.monitor.start()

    async def extract_loop(self):
        while True:
            self.last_worker_tick = now_utc()
            if self.paused or not self.target():
                await asyncio.sleep(2)
                continue
            row = self.store.take_incoming()
            if not row:
                await asyncio.sleep(1)
                continue
            # Revalidate queued data: removing a source stops even previously queued processing.
            if not self.monitor.allowed(row["source_id"]):
                self.store.discard(row)
                self.dropped_source_items += 1
                continue
            if self.store.already_processed(row):
                self.store.finish(row, [])
                continue
            published = datetime.fromisoformat(row["published"])
            if (now_utc() - published).total_seconds() > self.s.max_age_hours * 3600:
                self.store.discard(row)
                continue
            try:
                result = await self.ai.extract(row["text"], published)
            except AIUnavailable as exc:
                if str(exc) == "hourly_budget":
                    # Rate exhaustion must not consume the per-item retry budget.
                    self.store.db.execute(
                        "UPDATE incoming SET state='pending',attempts=attempts-1,next_attempt=? WHERE id=?",
                        (now_utc().timestamp() + 120, row["id"]),
                    )
                else:
                    self.store.retry_incoming(row)
                log.warning("Extraction deferred: %s", str(exc))
                await asyncio.sleep(2)
                continue
            # Folder can change while an AI call is in flight. Do not store/publish revoked sources.
            if not self.monitor.allowed(row["source_id"]):
                self.store.discard(row)
            else:
                self.store.finish(row, result.claims)

    async def send(self, text: str, chat_id: int, *, reply_to: int | None = None, permitted=None):
        """All outgoing messages share a rate gate; a failure is handled by the caller."""
        async with self.send_lock:
            loop = asyncio.get_running_loop()
            wait = self.s.send_interval - (loop.time() - self.last_send)
            if wait > 0:
                await asyncio.sleep(wait)
            if permitted is not None and not permitted():
                return None
            try:
                return await self.bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    parse_mode="HTML",
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                    reply_to_message_id=reply_to,
                    allow_sending_without_reply=True,
                )
            except RetryAfter as exc:
                seconds = (
                    exc.retry_after.total_seconds()
                    if isinstance(exc.retry_after, timedelta)
                    else float(exc.retry_after)
                )
                self.last_send = loop.time() + seconds
                raise
            finally:
                self.last_send = max(self.last_send, loop.time())

    async def dispatch_loop(self):
        while True:
            self.last_sender_tick = now_utc()
            await asyncio.sleep(1)
            if self.paused or not self.target():
                continue
            pending = self.store.pending_outbox()
            if not pending:
                continue
            first = pending[0]
            if first["kind"] == "news":
                # A short coalescing window reduces bursts while preserving receive order.
                if (
                    now_utc() - datetime.fromisoformat(first["created"])
                ).total_seconds() < self.s.news_batch:
                    continue
                batch = []
                facts = []
                for entry in pending:
                    if entry["kind"] != "news":
                        break
                    entry_facts = self.store.facts_by_ids(json.loads(entry["fact_ids"]))
                    entry_facts = [
                        f
                        for f in entry_facts
                        if self.monitor.allowed(f["source_id"]) and self.store.fact_is_current(f)
                    ]
                    # Expired announcements must never emerge from a stale queue after downtime.
                    entry_facts = [
                        f
                        for f in entry_facts
                        if (now_utc() - datetime.fromisoformat(f["published"])).total_seconds()
                        <= self.s.max_age_hours * 3600
                    ]
                    if len(facts) + len(entry_facts) > 24:
                        break
                    batch.append(entry)
                    facts.extend(entry_facts)
                if not facts:
                    for entry in batch:
                        self.store.failed_send(
                            entry["id"], "discarded", "source_revoked_or_expired"
                        )
                    continue
                pages = news_deliveries(facts, self.s.signature)
                # Each page is durable before sending, in a single transaction.
                with self.store.transaction():
                    for entry in batch:
                        self.store.db.execute(
                            "UPDATE outbox SET state='batched' WHERE id=?", (entry["id"],)
                        )
                    for page, page_refs in pages:
                        self.store.db.execute(
                            "INSERT INTO outbox(kind,text,destination,created,fact_ids) VALUES ('news_delivery',?,?,?,?)",
                            (page, self.target(), now_utc().isoformat(), json.dumps(page_refs)),
                        )
                continue
            if first["kind"] == "report":
                if (
                    now_utc() - datetime.fromisoformat(first["created"])
                ).total_seconds() > self.s.report_minutes * 60:
                    self.store.failed_send(first["id"], "discarded", "stale_report")
                    continue
                self.store.prepare_batch([first], first["text"], self.target())
                continue
            oid = first["id"]
            if first["destination"] != self.target():
                self.store.failed_send(oid, "discarded", "destination_changed")
                continue
            refs = json.loads(first["fact_ids"])
            if refs:
                facts = self.store.facts_by_ids(refs)
                if len(facts) != len(refs) or any(
                    not self.monitor.allowed(f["source_id"])
                    or not self.store.fact_is_current(f)
                    or (
                        first["kind"] == "news_delivery"
                        and (now_utc() - datetime.fromisoformat(f["published"])).total_seconds()
                        > self.s.max_age_hours * 3600
                    )
                    for f in facts
                ):
                    self.store.failed_send(oid, "discarded", "source_revoked_or_fact_superseded")
                    continue
            if (
                first["kind"] == "report_delivery"
                and (now_utc() - datetime.fromisoformat(first["created"])).total_seconds()
                > self.s.report_minutes * 60
            ):
                self.store.failed_send(oid, "discarded", "stale_report")
                continue
            self.store.mark_sending(oid)
            try:
                sent = await self.send(
                    first["text"],
                    first["destination"],
                    permitted=lambda first=first, refs=refs: (
                        not self.paused
                        and self.target() == first["destination"]
                        and all(
                            self.monitor.allowed(f["source_id"]) and self.store.fact_is_current(f)
                            for f in self.store.facts_by_ids(refs)
                        )
                    ),
                )
            except RetryAfter as exc:
                seconds = (
                    exc.retry_after.total_seconds()
                    if isinstance(exc.retry_after, timedelta)
                    else float(exc.retry_after)
                )
                self.store.failed_send(oid, "pending", "telegram_rate_limit", seconds + 1)
            except (Forbidden, BadRequest) as exc:
                self.store.failed_send(oid, "failed", type(exc).__name__)
                log.warning("Destination send rejected: %s", type(exc).__name__)
            except (NetworkError, TelegramError) as exc:
                self.store.failed_send(oid, "uncertain", type(exc).__name__)
                log.warning("Send status uncertain; administrator review needed.")
            else:
                if sent is None:
                    self.store.failed_send(oid, "discarded", "policy_changed_before_send")
                else:
                    self.store.sent(oid, sent.message_id)

    def visible_facts(self, day: str | None = None):
        return [row for row in self.store.facts(day) if self.monitor.allowed(row["source_id"])]

    def reports(self):
        today = now_utc().astimezone(TEHRAN).date()
        rows = self.visible_facts()
        pages = report_pages(rows, today, self.s.signature)
        tomorrow = today + timedelta(days=1)
        if any(row["day"] == tomorrow.isoformat() for row in rows):
            pages += report_pages(rows, tomorrow, self.s.signature)
        return pages

    async def report_loop(self):
        while True:
            self.last_report_tick = now_utc()
            local = now_utc().astimezone(TEHRAN)
            # Local-wall-time buckets make a 60-minute report align to :00 Tehran, not :30.
            slot = (
                local.toordinal() * 1440 + local.hour * 60 + local.minute
            ) // self.s.report_minutes
            if (
                self.target()
                and not self.paused
                and not quiet(local.hour, self.s.quiet_start, self.s.quiet_end)
            ):
                # Do not emit an immediate automatic report on first deployment.
                if self.store.get("report_slot") is None:
                    self.store.set("report_slot", slot)
                elif self.store.get("report_slot") != str(slot):
                    valid_days = {
                        local.date().isoformat(),
                        (local.date() + timedelta(days=1)).isoformat(),
                    }
                    self.store.enqueue_report(
                        str(slot),
                        self.reports(),
                        [row["id"] for row in self.visible_facts() if row["day"] in valid_days],
                    )
            self.store.cleanup()
            await asyncio.sleep(30)
