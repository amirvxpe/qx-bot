"""Interactive LOCAL-ONLY login. Never runs inside Railway or the bot process."""

import asyncio
import logging
import os
import stat
from getpass import getpass
from pathlib import Path

from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.sessions import StringSession


async def main():
    load_dotenv()
    print("ورود محلی تلگرام؛ کد، رمز و خروجی را در چت یا گیت‌هاب نفرستید.")
    api_id = int(os.environ.get("TELEGRAM_API_ID") or input("API ID: ").strip())
    api_hash = os.environ.get("TELEGRAM_API_HASH") or getpass("API Hash (hidden): ")
    client = TelegramClient(
        StringSession(),
        api_id,
        api_hash,
        device_model="Closure Monitor Setup",
        receive_updates=False,
    )
    try:
        await client.start(
            phone=lambda: input("Phone in international format (+98...): ").strip(),
            code_callback=lambda: getpass("Telegram login code (hidden): "),
            password=lambda: getpass("Two-step password (hidden): "),
        )
        me = await client.get_me()
        if me.bot:
            raise ValueError("Use a user account, not a bot token.")
        folder = Path(".secrets")
        folder.mkdir(mode=0o700, exist_ok=True)
        path = folder / "railway-session.env"
        # Refuse to overwrite an earlier credential file or follow a planted symlink.
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        fd = os.open(path, flags, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(f"TELEGRAM_SESSION={client.session.save()}\n")
        print(f"سشن ذخیره شد: {path.resolve()}")
        print("مقدار را فقط در Railway Variables و .env محلی بگذارید. آن را برای هیچ‌کس نفرستید.")
        print("در ویندوز مجوز پوشه را به حساب خودتان محدود کنید؛ این فایل دسترسی حساب تلگرام دارد.")
        print(
            "برای لغو دسترسی: Telegram → Settings → Devices → نشست Closure Monitor را پایان دهید."
        )
    finally:
        await client.disconnect()


if __name__ == "__main__":
    logging.basicConfig(level=logging.CRITICAL)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("لغو شد.")
    except Exception as exc:
        print(f"ورود کامل نشد ({type(exc).__name__}). مقادیر محرمانه چاپ نمی‌شوند.")
        raise SystemExit(1) from None
