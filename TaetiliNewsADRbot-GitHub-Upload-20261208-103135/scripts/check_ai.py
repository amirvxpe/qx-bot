"""Opt-in provider connectivity check. Uses at most two paid completions; no Telegram connection."""

import asyncio
import logging
import os
from datetime import datetime
from types import SimpleNamespace

from dotenv import load_dotenv

from bot.ai import AI, AIUnavailable
from bot.domain import TEHRAN, jalali
from bot.storage import Store


async def main():
    load_dotenv()
    key = os.getenv("AI_API_KEY", "").strip()
    if not key:
        raise ValueError("AI_API_KEY missing")
    settings = SimpleNamespace(
        ai_base_url=os.getenv("AI_BASE_URL", "https://miarouter.online/v1").rstrip("/"),
        ai_key=key,
        ai_model=os.getenv("AI_MODEL", "gpt-6.1-sol"),
        ai_timeout=35,
        ai_calls=2,
        ai_chat_calls=1,
        creator="گروه رازی",
    )
    if not settings.ai_base_url.startswith("https://"):
        raise ValueError("HTTPS required")
    store = Store(":memory:")
    ai = AI(settings, store)
    try:
        published = datetime.now(TEHRAN)
        text = f"طبق اطلاعیه آزمایشی، تمام مدارس شهر تهران در تاریخ {jalali(published.date())} در نوبت صبح غیرحضوری است."
        result = await ai.extract(text, published)
        assert any(
            c.city == "تهران" and c.status == "remote" and c.day == published.date()
            for c in result.claims
        ), "date/scope extraction mismatch"
        rumors = await ai.extract(
            "بچه‌ها به نظرتون تهران فردا تعطیل میشه؟ هیچ خبری هنوز نیومده.", published
        )
        assert not rumors.claims, "rumor incorrectly treated as decision"
        print(
            "PASS: provider/model reachable; dated sample parsed; rumor ignored. This is not a guarantee of future accuracy."
        )
    except (AIUnavailable, AssertionError) as exc:
        print(
            f"FAIL: {ai.last_error or type(exc).__name__}. Response bodies and credentials are hidden."
        )
        raise SystemExit(1) from None
    finally:
        await ai.close()
        store.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.CRITICAL)
    try:
        asyncio.run(main())
    except (ValueError, KeyboardInterrupt):
        print("Check AI settings in local .env. No secrets were printed.")
        raise SystemExit(1) from None
