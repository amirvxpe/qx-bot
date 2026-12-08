import html
import time
from datetime import timedelta

from telegram import Update
from telegram.constants import ChatMemberStatus, ChatType, MessageEntityType
from telegram.ext import CommandHandler, ContextTypes, MessageHandler, filters

from bot.ai import AIUnavailable
from bot.domain import PROVINCES, TEHRAN, Claim, normalize, now_utc
from bot.engine import Engine
from bot.render import claim_line, evidence_context, split_blocks

HELP = """سلام مشتی 👋 من خبرهای تعطیلی منابع مجاز رو جمع می‌کنم؛ خبر نامطمئن رو قطعی جا نمی‌زنم.
برای سؤال، منشنم کن یا روی پیامم ریپلای بزن؛ لازم نیست به تک‌تک پیام‌ها جواب بدم 😄

/today — گزارش امروز
/tomorrow — گزارش فردا
/ask تهران فردا تعطیل میشه؟ — تحلیل بر اساس داده‌های موجود
/about — معرفی
/id — شناسهٔ خودت و این چت
/news — ده خبر ثبت‌شدهٔ اخیر امروز و فردا
/province تهران — گزارش یک استان، بدون مصرف AI
/search تهران — جست‌وجوی خبرهای امروز و فردا

مدیریت (فقط شناسه‌های مجاز):
/bind — اتصال همین گروه (بات باید مدیر باشد)
/status — وضعیت سرویس و صف‌ها
/sources — منابع پوشه و شناسه‌ها
/refresh — بازخوانی پوشه
/pause و /resume — توقف/ادامهٔ خبر و گفت‌وگو
/uncertain — پیام‌های با وضعیت ارسال نامشخص
/resolve ID sent — بستن مورد نامشخص پس از بررسی
/resolve ID retry — ارسال دوباره با پذیرش احتمال تکرار
/stats — آمار، زمان روشن‌بودن و مصرف سهمیه
/queue — خلاصهٔ صف‌ها
/chat on یا off — روشن/خاموش‌کردن گفت‌وگوی هوشمند
/reports on یا off — روشن/خاموش‌کردن گزارش خودکار
"""


class Handlers:
    def __init__(self, engine: Engine):
        self.e = engine
        self.cooldowns: dict[str, float] = {}

    def cooldown(self, key: str, seconds: int) -> bool:
        current = time.monotonic()
        if current - self.cooldowns.get(key, -1e9) < seconds:
            return True
        if len(self.cooldowns) > 4000:
            self.cooldowns = {k: v for k, v in self.cooldowns.items() if current - v < 3600}
        self.cooldowns[key] = current
        return False

    def permitted(self, update: Update) -> bool:
        chat, user = update.effective_chat, update.effective_user
        if not chat or not user or user.is_bot:
            return False
        return chat.id == self.e.target() or (
            chat.type == ChatType.PRIVATE and user.id in self.e.s.admins
        )

    def admin(self, update: Update) -> bool:
        return bool(update.effective_user and update.effective_user.id in self.e.s.admins)

    async def reply(self, update: Update, text: str):
        return await self.e.send(
            text, update.effective_chat.id, reply_to=update.effective_message.message_id
        )

    async def command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        message = update.effective_message
        if not message or not message.text:
            return
        if not update.effective_user or update.effective_user.is_bot:
            return
        command = message.text.split()[0].split("@")[0][1:]
        admin = self.admin(update)
        # Only /id is available for discovering IDs before allowlisting; no AI to arbitrary users.
        if command == "id":
            if (
                update.effective_chat.type != ChatType.PRIVATE
                and not self.permitted(update)
                and not admin
            ):
                return
            if not self.cooldown(f"id:{update.effective_user.id}", 15):
                await self.reply(
                    update,
                    f"شناسهٔ شما: <code>{update.effective_user.id}</code>\nشناسهٔ چت: <code>{update.effective_chat.id}</code>",
                )
            return
        if not self.permitted(update) and not (admin and command == "bind"):
            return
        management = {
            "bind",
            "status",
            "sources",
            "refresh",
            "pause",
            "resume",
            "uncertain",
            "resolve",
            'stats', 'queue', 'chat', 'reports',
        }
        if command in management and not admin:
            return
        if self.cooldown(f"cmd:{update.effective_chat.id}:{update.effective_user.id}", 3):
            return
        if command in ("start", "help"):
            await self.reply(update, html.escape(HELP))
        elif command == "about":
            await self.reply(
                update,
                f"🤖 ساخته‌شده توسط {html.escape(self.e.s.creator)}\nخودمونی حرف می‌زنم؛ ولی خبر تعطیلی شوخی‌بردار نیست 😄\nنبود خبر، یعنی هنوز نمی‌دونیم؛ نه اینکه حتماً بازه.",
            )
        elif command == "bind":
            if update.effective_chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
                await self.reply(update, "این فرمان رو داخل گروه مقصد بزن.")
                return
            member = await context.bot.get_chat_member(
                update.effective_chat.id, update.effective_user.id
            )
            bot_member = await context.bot.get_chat_member(update.effective_chat.id, context.bot.id)
            if (
                member.status not in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
                or bot_member.status != ChatMemberStatus.ADMINISTRATOR
            ):
                await self.reply(update, "هم شما و هم بات باید مدیر همین گروه باشید.")
                return
            if self.e.s.target_chat_id and update.effective_chat.id != self.e.s.target_chat_id:
                await self.reply(
                    update, "گروه مقصد در متغیر TARGET_CHAT_ID ثابت شده؛ اول تنظیمات را اصلاح کن."
                )
                return
            self.e.store.set("target", update.effective_chat.id)
            self.e.monitor.sources.pop(update.effective_chat.id, None)
            await self.reply(update, "✅ همین گروه مقصد خبرها شد. برای دیدن منابع /sources رو بزن.")
        elif command in ("pause", "resume"):
            self.e.paused = command == "pause"
            self.e.store.set("paused", int(self.e.paused))
            await self.reply(
                update,
                "⏸ ارسال و گفت‌وگو متوقف شد؛ دریافت منابع ادامه دارد."
                if self.e.paused
                else "▶️ ارسال و گفت‌وگو فعال شد.",
            )
        elif command == "refresh":
            await self.e.monitor.refresh()
            await self.reply(update, "پوشه بازخوانی شد؛ وضعیت رو با /status ببین.")
        elif command == "status":
            monitor = self.e.monitor
            counts = self.e.store.counts()
            await self.reply(
                update,
                html.escape(
                    f"🩺 وضعیت\nتوقف: {self.e.paused}\nپوشه: {self.e.s.folder_name}\n"
                    f"پایش سالم: {monitor.healthy}\nخطای پایش: {monitor.error or 'ندارد'}\n"
                    f"گفت‌وگو: {self.e.chat_enabled}\nگزارش خودکار: {self.e.reports_enabled}\n"
                    f"منابع پوشه: {len(monitor.sources)}\nمقصد: {self.e.target()}\n"
                    f"خطای AI: {self.e.ai.last_error or 'ندارد / هنوز آزموده نشده'}\n"
                    f"ورودی‌ها: {counts['incoming']}\nخروجی‌ها: {counts['outbox']}\n"
                    "اگر uncertain وجود دارد، /uncertain را بررسی کن."
                ),
            )
        elif command in ('chat', 'reports'):
            if len(context.args) != 1 or context.args[0].lower() not in ('on', 'off'):
                await self.reply(update, f'فرمت: /{command} on یا /{command} off')
                return
            self.e.set_feature('chat_enabled' if command == 'chat' else 'reports_enabled', context.args[0].lower() == 'on')
            await self.reply(update, '✅ ثبت شد و پس از ری‌استارت هم حفظ می‌شود. گزارش دستی همچنان در دسترس است.')
        elif command in ('stats', 'queue'):
            counts = self.e.store.counts()
            uptime = int((now_utc() - self.e.started_at).total_seconds() // 60)
            text = (f'📊 مدت اجرا: {uptime} دقیقه\nورودی‌ها: {counts["incoming"]}\nخروجی‌ها: {counts["outbox"]}\n'
                    f'سقف صف ورودی: {self.e.s.queue_size}\nمصرف AI این ساعت (UTC): {self.e.store.budget_usage()}\n'
                    f'سقف مجموع: {self.e.s.ai_calls} | سقف گفت‌وگو: {self.e.s.ai_chat_calls}\n'
                    'مصرف درخواست با هزینهٔ پولی یکسان نیست؛ سقف مالی را در پنل AI تنظیم کنید.')
            await self.reply(update, html.escape(text))
        elif command in ('news', 'province', 'search'):
            if self.cooldown(f'browse:{update.effective_chat.id}', 20):
                return
            query = normalize(' '.join(context.args))[:120]
            if command == 'province':
                canonical = {normalize(p): p for p in PROVINCES}
                if query not in canonical:
                    await self.reply(update, 'نام استان را دقیق وارد کن؛ مثال: /province خراسان رضوی')
                    return
            if command == 'search' and len(query) < 2:
                await self.reply(update, 'بعد از /search حداقل دو حرف بنویس؛ مثال: /search ابتدایی')
                return
            today = now_utc().astimezone(TEHRAN).date()
            days = {today.isoformat(), (today + timedelta(days=1)).isoformat()}
            rows = []
            for row in sorted(self.e.visible_facts(), key=lambda item: item['received'], reverse=True):
                if row['day'] not in days:
                    continue
                claim = Claim.model_validate_json(row['payload'])
                if command == 'province' and normalize(claim.province) != query:
                    continue
                if command == 'search' and query not in normalize(' '.join((claim.province, claim.city, claim.details, claim.scope))):
                    continue
                rows.append((claim, row))
            notice = '⚠️ پایش پوشه موقتاً در دسترس نیست؛ این نتیجه گزارش کامل منابع نیست.\n' if not self.e.monitor_ready() else ''
            blocks = [notice + '📰 خبرهای ثبت‌شدهٔ امروز و فردا؛ حداکثر ۱۰ مورد. نبود داده به معنی بازبودن نیست.']
            if not rows:
                blocks.append('برای این جست‌وجو در منابع مجاز خبر ثبت‌شده‌ای نداریم.')
            for claim, row in rows[:10]:
                trusted = 'مورداعتماد مدیر' if row['trusted'] else 'تأییدنشده'
                blocks.append(claim_line(claim) + f'\n📰 {html.escape(row["source_name"])} — {trusted}')
            if len(rows) > 10:
                blocks.append(f'{len(rows) - 10} مورد دیگر وجود دارد؛ جست‌وجو را دقیق‌تر کن.')
            for page in split_blocks(blocks):
                await self.reply(update, page)
        elif command == "sources":
            lines = [f"📂 {self.e.s.folder_name}"]
            lines += [f"{source.title} | {source.id}" for source in self.e.monitor.sources.values()]
            lines += [f"Bot API: {source_id}" for source_id in self.e.s.bot_sources]
            lines.append(
                "برای اعتماد به منبع، شناسهٔ بررسی‌شده را در TRUSTED_SOURCE_IDS بگذار؛ صرفاً اسم کانال کافی نیست."
            )
            text = "\n".join(lines)
            for start in range(0, len(text), 2800):
                await self.reply(update, html.escape(text[start : start + 2800]))
        elif command == "uncertain":
            rows = self.e.store.uncertain()
            text = (
                "\n".join(f"ID={r['id']} | {r['created']} | {r['error']}" for r in rows)
                or "مورد نامشخصی نداریم ✅"
            )
            await self.reply(update, html.escape(text))
        elif command == "resolve":
            if (
                len(context.args) != 2
                or not context.args[0].isdigit()
                or context.args[1] not in ("sent", "retry")
            ):
                await self.reply(
                    update,
                    "فرمت: /resolve 12 sent یا /resolve 12 retry\nقبل از retry گروه را بررسی کن؛ ممکن است پیام قبلاً رسیده باشد.",
                )
                return
            done = self.e.store.resolve(int(context.args[0]), context.args[1] == "retry")
            await self.reply(update, "ثبت شد ✅" if done else "این شناسه مورد نامشخصی ندارد.")
        elif command in ("today", "tomorrow"):
            if self.cooldown(f"report:{update.effective_chat.id}", 120):
                return
            from bot.render import report_pages

            day = now_utc().astimezone(TEHRAN).date() + timedelta(days=command == "tomorrow")
            if not self.e.monitor_ready():
                await self.reply(update, '⚠️ پایش پوشه موقتاً در دسترس نیست؛ گزارش زیر ممکن است دادهٔ ناقص داشته باشد. نبود خبر به معنی بازبودن نیست.')
            for page in report_pages(
                self.e.visible_facts(day.isoformat()), day, self.e.s.signature
            ):
                await self.reply(update, page)
        elif command == "ask":
            await self.answer(update, " ".join(context.args))

    async def answer(self, update: Update, question: str):
        if self.e.paused or not self.e.chat_enabled or not question.strip() or not self.permitted(update):
            return
        user_id = update.effective_user.id
        if self.cooldown(f"chat-user:{user_id}", 45) or self.cooldown(
            f"chat-group:{update.effective_chat.id}", 15
        ):
            return
        try:
            answer = await self.e.ai.chat(question, evidence_context(self.e.visible_facts()))
        except AIUnavailable:
            answer = "مغز خبرخوانم فعلاً در دسترس نیست یا سهمیه‌اش تموم شده 😅 خبر قطعی نمی‌سازم؛ کمی بعد امتحان کن."
        if self.e.paused or not self.e.chat_enabled or not self.permitted(update):
            return
        await self.e.send(
            html.escape(answer),
            update.effective_chat.id,
            reply_to=update.effective_message.message_id,
            permitted=lambda: not self.e.paused and self.e.chat_enabled and self.permitted(update),
        )

    async def conversation(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self.permitted(update) or self.e.paused:
            return
        message = update.effective_message
        if not message or not message.text:
            return
        username = "@" + context.bot.username.lower()
        mentioned = any(
            entity.type == MessageEntityType.MENTION
            and message.parse_entity(entity).lower() == username
            for entity in (message.entities or [])
        )
        replying = bool(
            message.reply_to_message
            and message.reply_to_message.from_user
            and message.reply_to_message.from_user.id == context.bot.id
        )
        private = update.effective_chat.type == ChatType.PRIVATE
        if mentioned or replying or private:
            # Telegram usernames are case-insensitive; don't leak the mention into the question.
            import re
            await self.answer(update, re.sub(re.escape('@' + context.bot.username), '', message.text, flags=re.IGNORECASE).strip())

    async def source(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        message = update.effective_message
        if not message or message.chat_id not in self.e.s.bot_sources:
            return
        if message.has_protected_content or getattr(message.chat, "has_protected_content", False):
            return
        if message.from_user and message.from_user.is_bot:
            return
        text = message.text or message.caption or ""
        username = message.chat.username
        self.e.monitor.ingest(
            source_id=message.chat_id,
            message_id=message.message_id,
            name=message.chat.title or "منبع",
            text=text,
            link=f"https://t.me/{username}/{message.message_id}" if username else "",
            published=message.date,
        )

    def register(self, app):
        commands = [
            "start",
            "help",
            "id",
            "about",
            "bind",
            "status",
            "sources",
            "refresh",
            "pause",
            "resume",
            "uncertain",
            "resolve",
            "today",
            "tomorrow",
            "ask",
            'news', 'province', 'search', 'stats', 'queue', 'chat', 'reports',
        ]
        app.add_handler(CommandHandler(commands, self.command), group=0)
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.conversation), group=0)
        app.add_handler(MessageHandler(filters.ALL, self.source), group=1)
