import html
import json
from datetime import date, datetime

from bot.domain import (
    AUDIENCES,
    PROVINCES,
    SECTORS,
    SHIFTS,
    STATUSES,
    TEHRAN,
    Claim,
    clean_text,
    jalali,
    now_utc,
)


def e(text) -> str:
    return html.escape(clean_text(str(text)), quote=True)


def split_blocks(blocks: list[str], limit: int = 3500) -> list[str]:
    pages, page = [], ""
    for block in blocks:
        if telegram_length(block) > limit:
            raise ValueError("A single block exceeds Telegram-safe length")
        if page and telegram_length(page) + telegram_length(block) + 2 > limit:
            pages.append(page)
            page = ""
        page += ("\n\n" if page else "") + block
    if page:
        pages.append(page)
    return pages


def telegram_length(text: str) -> int:
    # Telegram counts rendered UTF-16 code units, not HTML entity bytes or Python code points.
    import re

    plain = html.unescape(re.sub(r"<[^>]+>", "", text))
    return len(plain.encode("utf-16-le")) // 2


def claim_line(claim: Claim) -> str:
    location = (
        f"{claim.province} / {claim.city}"
        if claim.city
        else f"استان {claim.province} (سراسر استان)"
    )
    restriction = f"\n📌 {e(claim.scope)}" if claim.scope else ""
    return (
        f"<b>{e(location)}</b> — {STATUSES[claim.status]}\n"
        f"🏫 {SECTORS[claim.sector]} | {SHIFTS[claim.shift]} | 🗓 {jalali(claim.day)}\n"
        f"👥 {AUDIENCES[claim.audience]}\n"
        f"{e(claim.details)}{restriction}"
    )


def news_deliveries(rows, signature: str) -> list[tuple[str, list[int]]]:
    header = "🚨 <b>تازه‌ترین گزارش‌های تعطیلی</b>\nاولین دریافت میان منابع متصل؛ نه تضمین اولین خبر کل تلگرام."
    footer = html.escape(signature)
    pages = []
    blocks, refs = [], []
    for row in rows:
        claim = Claim.model_validate_json(row["payload"])
        verified = (
            "✅ منبع در فهرست مورداعتماد مدیر است؛ بررسی اصل اطلاعیه لازم است."
            if row["trusted"]
            else "⚠️ گزارش منبع؛ تأیید رسمی مستقل انجام نشده."
        )
        correction = "🔄 <b>اصلاح / تغییر خبر قبلی</b>\n" if row["correction"] else ""
        source = e(row["source_name"])
        if row["source_link"].startswith("https://t.me/"):
            source = f'<a href="{html.escape(row["source_link"], quote=True)}">{source}</a>'
        stamp = datetime.fromisoformat(row["received"]).astimezone(TEHRAN).strftime("%H:%M:%S")
        block = f"{correction}{claim_line(claim)}\n{verified}\n📰 منبع: {source} | دریافت: {stamp}"
        proposed = "\n\n".join([header, *blocks, block, footer])
        if blocks and telegram_length(proposed) > 3500:
            pages.append(("\n\n".join([header, *blocks, footer]), refs))
            blocks, refs = [], []
        blocks.append(block)
        refs.append(row["id"])
    if blocks:
        pages.append(("\n\n".join([header, *blocks, footer]), refs))
    return pages


def news_pages(rows, signature: str) -> list[str]:
    return [page for page, _ in news_deliveries(rows, signature)]


def report_pages(rows, day: date, signature: str) -> list[str]:
    grouped = {p: [] for p in PROVINCES}
    for row in rows:
        claim = Claim.model_validate_json(row["payload"])
        if claim.day == day:
            grouped[claim.province].append((claim, row))
    blocks = [
        f"🗺 <b>وضعیت استان‌ها — {jalali(day)}</b>\n"
        f"🕒 به‌روزرسانی {now_utc().astimezone(TEHRAN):%H:%M} تهران\n"
        "⚪ اعلام معتبر نداریم ≠ تعطیل نیست. وضعیت شهرها و مقاطع ممکن است متفاوت باشد."
    ]
    for province, facts in grouped.items():
        if not facts:
            blocks.append(f"⚪ <b>{e(province)}</b>: در منابع متصل اعلامی نداریم.")
            continue
        lines = [f"📍 <b>{e(province)}</b>"]
        for claim, row in facts:
            tag = "منبع مورداعتماد مدیر" if row["trusted"] else "تأییدنشده"
            lines.append(
                f"{STATUSES[claim.status]} | {e(claim.city or 'سراسر استان')} | {SECTORS[claim.sector]} | {SHIFTS[claim.shift]}\n"
                f"👥 {AUDIENCES[claim.audience]}\n"
                f"{e(claim.details)}"
                + (f" — {e(claim.scope)}" if claim.scope else "")
                + f"\n📰 {e(row['source_name'])} ({tag})"
            )
        # Each city is its own block so a large province cannot exceed Telegram's message limit.
        blocks.append(lines[0])
        blocks.extend(lines[1:])
    blocks.append(
        "📌 فقط تصمیم‌های صریح ثبت‌شده گزارش می‌شوند؛ برای اقدام مهم اصل اطلاعیه را بررسی کن.\n"
        + html.escape(signature)
    )
    return split_blocks(blocks)


def evidence_context(rows, limit: int = 18000) -> str:
    items, size = [], 0
    for row in reversed(rows):
        item = {
            "claim": json.loads(row["payload"]),
            "trusted_by_admin": bool(row["trusted"]),
            "source": row["source_name"],
            "received": row["received"],
        }
        serialized = json.dumps(item, ensure_ascii=False)
        if size + len(serialized) > limit:
            break
        items.append(item)
        size += len(serialized)
    return json.dumps(
        {"now_tehran": now_utc().astimezone(TEHRAN).isoformat(), "news": items}, ensure_ascii=False
    )
