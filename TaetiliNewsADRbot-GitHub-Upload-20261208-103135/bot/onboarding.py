"""Interactive enrollment for a trusted foreground terminal; never used by systemd."""

import asyncio
import re
import sys
import warnings
from contextlib import contextmanager
from contextvars import ContextVar
from getpass import GetPassWarning, getpass
from pathlib import Path

from telegram import Bot
from telegram.error import InvalidToken, TelegramError
from telethon import TelegramClient
from telethon.errors import (
    ApiIdInvalidError,
    FloodWaitError,
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    PhoneNumberInvalidError,
    SessionPasswordNeededError,
)
from telethon.sessions import StringSession

from bot.config import Settings, validate_session
from bot.errors import ConfigError, StartupError

VISIBLE_INPUT = ContextVar('visible_setup_input', default=False)
SECRET_FIELDS = {'BOT_TOKEN', 'AI_API_KEY', 'TELEGRAM_API_HASH', 'TELEGRAM_SESSION'}


@contextmanager
def input_visibility(visible: bool):
    token = VISIBLE_INPUT.set(visible)
    try:
        yield
    finally:
        VISIBLE_INPUT.reset(token)


def terminal_available() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def secret_input(prompt: str) -> str:
    if VISIBLE_INPUT.get():
        return input(prompt.replace('(hidden)', '(VISIBLE — قابل دیدن)')).strip()
    # getpass normally falls back to visible input when terminal echo cannot be disabled.
    # Refuse that fallback rather than accidentally exposing a credential in logs.
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        try:
            return getpass(prompt).strip()
        except GetPassWarning:
            raise StartupError(
                "Cannot hide terminal input. Connect using a real interactive SSH terminal (ssh -t), not pipes, logs or a notebook."
            ) from None


def ask(label: str, default: str = "", *, secret: bool = False, optional: bool = False) -> str:
    while True:
        suffix = (
            " [Enter: keep existing]"
            if secret and default
            else (f" [{default}]" if default and not secret else "")
        )
        value = (secret_input if secret else input)(f"{label}{suffix}: ").strip()
        if optional and value == "-":
            return ""
        if value:
            return value
        if default or optional:
            return default
        print("این مورد لازم است؛ مقدار را همین‌جا وارد کنید.")


def yes_no(label: str, default: bool = False) -> bool:
    while True:
        value = input(label + (" [Y/n]: " if default else " [y/N]: ")).strip().lower()
        if not value:
            return default
        if value in ("y", "yes", "بله", "آره"):
            return True
        if value in ("n", "no", "نه", "خیر"):
            return False
        print("y یا n وارد کنید.")


async def login_account(api_id: int, api_hash: str) -> tuple[str, int]:
    """Create session in memory. Phone, code and password are not stored or printed."""
    client = TelegramClient(
        StringSession(),
        api_id,
        api_hash,
        receive_updates=False,
        flood_sleep_threshold=0,
        device_model="Closure Monitor Linux Setup",
    )
    try:
        await client.connect()
        phone = await asyncio.to_thread(secret_input, "Phone (+98..., hidden): ")
        try:
            sent = await client.send_code_request(phone)
        except PhoneNumberInvalidError:
            raise StartupError(
                "Telegram rejected the phone number. Use international format (+98...). No values logged."
            ) from None
        authorized = False
        for _ in range(3):
            code = await asyncio.to_thread(secret_input, "Telegram login code (hidden): ")
            try:
                await client.sign_in(phone=phone, code=code, phone_code_hash=sent.phone_code_hash)
                authorized = True
                break
            except PhoneCodeInvalidError:
                print("کد صحیح نبود؛ دوباره وارد کنید (حداکثر ۳ تلاش).")
            except PhoneCodeExpiredError:
                raise StartupError(
                    "Telegram code expired. Restart interactive setup to request a new code."
                ) from None
            except SessionPasswordNeededError:
                for _attempt in range(3):
                    password = await asyncio.to_thread(
                        secret_input, "Telegram 2FA password (hidden): "
                    )
                    try:
                        await client.sign_in(password=password)
                        authorized = True
                        break
                    except PasswordHashInvalidError:
                        print("رمز دومرحله‌ای صحیح نبود؛ دوباره وارد کنید.")
                break
        if not authorized:
            raise StartupError(
                "Telegram login did not complete after three attempts. Restart setup; do not share login codes."
            )
        me = await client.get_me()
        if me is None or me.bot:
            raise StartupError("Monitoring requires a user account, not a bot token.")
        return client.session.save(), me.id
    except ApiIdInvalidError:
        raise StartupError(
            "Telegram rejected TELEGRAM_API_ID / TELEGRAM_API_HASH. Check API development tools at my.telegram.org (values hidden)."
        ) from None
    except FloodWaitError:
        raise StartupError(
            "Telegram requested a login cooldown. Wait before retrying; repeated attempts can extend restrictions."
        ) from None
    except StartupError:
        raise
    except Exception as exc:
        raise StartupError(
            f"Telegram setup could not finish ({type(exc).__name__}; details hidden). Check connectivity and account access, then retry."
        ) from None
    finally:
        await client.disconnect()


async def check_bot_token(token: str) -> bool:
    try:
        async with Bot(token=token) as bot:
            await bot.get_me()
        print("✅ توکن بات توسط تلگرام پذیرفته شد.")
        return True
    except InvalidToken:
        print("❌ توکن بات معتبر نیست؛ توکن جدید BotFather را وارد کنید.")
        return False
    except TelegramError:
        raise StartupError(
            "Cannot check BOT_TOKEN with Telegram. Check server connectivity; no token or request URL was printed."
        ) from None


def wizard(initial: dict[str, str], state_dir: Path, checkpoint=None) -> Settings:
    if not terminal_available():
        raise StartupError(
            "Interactive setup needs a real terminal. Use ssh -t and run python -m bot --setup. Services must use --non-interactive after enrollment."
        )
    print("\nراه‌اندازی تعاملی ربات تعطیلی — اطلاعات را در کد قرار ندهید.")
    print("فقط روی سرور و ترمینال مورداعتماد وارد شوید. توکن/کلید قبلاً افشاشده را عوض کنید.")
    print("سشن به کل حساب دسترسی فنی دارد؛ پوشه محدودیت نرم‌افزاری است. حساب جدا توصیه می‌شود.")
    values = initial.copy()
    values["HEALTH_HOST"] = values.get("HEALTH_HOST") or "127.0.0.1"
    values["DATABASE_PATH"] = values.get("DATABASE_PATH") or str(state_dir / "data" / "bot.sqlite3")

    def field(key: str, label: str, default: str = "", *, secret=False, optional=False):
        values[key] = ask(label, values.get(key) or default, secret=secret, optional=optional)
        if checkpoint:
            checkpoint(values)

    field("BOT_TOKEN", "BotFather bot token (hidden)", secret=True)
    field("AI_API_KEY", "AI API key (hidden)", secret=True)
    field("AI_BASE_URL", "AI base URL", "https://miarouter.online/v1")
    field("AI_MODEL", "AI model", "gpt-6.1-sol")
    mode = ask("روش پایش: 1=پوشه حساب تلگرام، 2=فقط منابع Bot API", "1")
    while mode not in ("1", "2"):
        mode = ask("فقط 1 یا 2 وارد کنید", "1")
    account_id = None
    if mode == "1":
        field("TELEGRAM_API_ID", "Telegram API ID (my.telegram.org)")
        field("TELEGRAM_API_HASH", "Telegram API hash (hidden)", secret=True)
        while (
            not re.fullmatch(r"[0-9]+", values["TELEGRAM_API_ID"])
            or int(values["TELEGRAM_API_ID"]) <= 0
            or not re.fullmatch(r"[0-9a-fA-F]{32}", values["TELEGRAM_API_HASH"])
        ):
            print("API ID باید عدد مثبت و API Hash یک رشتهٔ ۳۲ کاراکتری هگز باشد.")
            field("TELEGRAM_API_ID", "Telegram API ID")
            field("TELEGRAM_API_HASH", "Telegram API hash (hidden)", secret=True)
        field("TELEGRAM_FOLDER_NAME", "نام پوشه تلگرام", "تعطیلی")
        if values.get("TELEGRAM_SESSION") and not yes_no("سشن فعلی استفاده شود؟", True):
            values["TELEGRAM_SESSION"] = ""
        if not values.get("TELEGRAM_SESSION"):
            if yes_no("از قبل StringSession دارید و می‌خواهید همین‌جا وارد کنید؟"):
                field("TELEGRAM_SESSION", "Telethon StringSession (hidden)", secret=True)
            else:
                session, account_id = asyncio.run(
                    login_account(int(values["TELEGRAM_API_ID"]), values["TELEGRAM_API_HASH"])
                )
                values["TELEGRAM_SESSION"] = session
                if checkpoint:
                    checkpoint(values)
                print("✅ ورود حساب انجام شد؛ خود سشن نمایش داده نمی‌شود.")
        problems = []
        validate_session(values["TELEGRAM_SESSION"], problems)
        while problems:
            print(problems[0].message)
            values["TELEGRAM_SESSION"] = ask("StringSession معتبر (hidden)", secret=True)
            problems = []
            validate_session(values["TELEGRAM_SESSION"], problems)
        # Folder mode must not silently retain old Bot API exceptions from .env.
        values["BOT_SOURCE_IDS"] = ""
    else:
        for key in ("TELEGRAM_SESSION", "TELEGRAM_API_ID", "TELEGRAM_API_HASH"):
            values[key] = ""
        field("BOT_SOURCE_IDS", "شناسه عددی منفی منابع Bot API، جداشده با کامای انگلیسی")
    field(
        "ADMIN_USER_IDS",
        "شناسه عددی مثبت مدیرها، جداشده با کامای انگلیسی",
        str(account_id) if account_id else "",
    )
    field(
        "TARGET_CHAT_ID",
        "شناسه منفی گروه مقصد (خالی: بعداً /bind؛ - برای پاک‌کردن مقدار قبلی)",
        optional=True,
    )
    field(
        "TRUSTED_SOURCE_IDS",
        "شناسه منابع مورداعتماد (خالی: هیچ‌کدام؛ - برای پاک‌کردن مقدار قبلی)",
        optional=True,
    )
    field("DATABASE_PATH", "مسیر فایل پایگاه داده")
    # Freeze relative database paths so systemd's working directory cannot change the data location.
    values["DATABASE_PATH"] = str(Path(values["DATABASE_PATH"]).expanduser().resolve())
    if checkpoint:
        checkpoint(values)
    if yes_no("تنظیمات پیشرفته مثل زمان گزارش و سقف AI را تغییر می‌دهید؟"):
        for key, label, default in [
            ("REPORT_INTERVAL_MINUTES", "فاصله گزارش، دقیقه", "60"),
            ("NEWS_BATCH_SECONDS", "تجمیع خبر، ثانیه", "15"),
            ("SEND_INTERVAL_SECONDS", "فاصله ارسال، ثانیه", "4"),
            ("AI_CALLS_PER_HOUR", "سقف کل درخواست AI در ساعت", "100"),
            ("AI_CHAT_CALLS_PER_HOUR", "سقف گفت‌وگوی AI در ساعت", "25"),
            ("REPORT_QUIET_START", "شروع سکوت گزارش، ساعت تهران", "0"),
            ("REPORT_QUIET_END", "پایان سکوت گزارش، ساعت تهران", "0"),
            ("PORT", "پورت healthcheck", "8080"),
            ("HEALTH_HOST", "نشانی healthcheck؛ 127.0.0.1 فقط محلی", "127.0.0.1"),
            ("CREATOR_NAME", "نام سازنده", "گروه رازی"),
            ("SIGNATURE", "امضای بات", "@TaetiliNewsADRbot"),
        ]:
            field(key, label, default)
    secret_fields = {"BOT_TOKEN", "AI_API_KEY", "TELEGRAM_API_HASH", "TELEGRAM_SESSION"}
    while True:
        try:
            settings = Settings.from_mapping(values)
            break
        except ConfigError as exc:
            for issue in exc.issues:
                print(f"{issue.variable}: {issue.message}")
                values[issue.variable] = ask(
                    issue.variable,
                    secret=issue.variable in secret_fields,
                    optional=issue.variable in {"TARGET_CHAT_ID", "TRUSTED_SOURCE_IDS"},
                )
                if checkpoint:
                    checkpoint(values)
    if yes_no("توکن بات همین الان با تلگرام بررسی شود؟", True):
        while not asyncio.run(check_bot_token(settings.bot_token)):
            values["BOT_TOKEN"] = ask("Bot token (hidden)", secret=True)
            while True:
                try:
                    settings = Settings.from_mapping(values)
                    break
                except ConfigError as exc:
                    for issue in exc.issues:
                        print(f"{issue.variable}: {issue.message}")
                        values[issue.variable] = ask(
                            issue.variable, secret=issue.variable in secret_fields
                        )
    if checkpoint:
        checkpoint(values)
    print("✅ تنظیمات کامل شد. ورودیِ قابل‌دیدن ممکن است در ضبط ترمینال باقی بماند؛ لاگ برنامه کلیدها را چاپ نمی‌کند.")
    return settings


def editor(initial: dict[str, str], state_dir: Path, checkpoint=None) -> Settings:
    """Change selected fields only; no re-entry of existing credentials, code or password."""
    from bot.credentials import ENV_FIELDS

    values = initial.copy()
    keys = list(ENV_FIELDS)
    print('ویرایش انتخابی: فقط شمارهٔ موردی که می‌خواهید تغییر کند را بزنید.')
    print('0 = تأیید و پایان | login = ورود دوباره تلگرام | test = بررسی توکن بات')
    while True:
        for index, key in enumerate(keys, 1):
            value = values.get(key, '')
            shown = ('[تنظیم شده]' if value else '[خالی]') if key in SECRET_FIELDS else value or '[پیش‌فرض / خالی]'
            # Do not allow stored terminal controls to alter the setup screen.
            shown = ''.join(c for c in shown if c.isprintable())[:140]
            print(f'{index:2}. {key}: {shown}')
        choice = input('شماره / login / test / 0: ').strip().lower()
        if choice in ('0', ''):
            try:
                settings = Settings.from_mapping(values)
            except ConfigError as exc:
                for issue in exc.issues:
                    print(f'{issue.variable}: {issue.message}')
                continue
            if checkpoint:
                checkpoint(values)
            return settings
        if choice == 'test':
            try:
                asyncio.run(check_bot_token(values.get('BOT_TOKEN', '')))
            except StartupError as exc:
                print(str(exc))
            continue
        if choice == 'login':
            try:
                api_id = int(values.get('TELEGRAM_API_ID', '0'))
            except ValueError:
                api_id = 0
            if api_id <= 0 or not re.fullmatch(r'[0-9a-fA-F]{32}', values.get('TELEGRAM_API_HASH', '')):
                print('اول TELEGRAM_API_ID و TELEGRAM_API_HASH را تنظیم کنید.')
                continue
            session, user_id = asyncio.run(login_account(api_id, values['TELEGRAM_API_HASH']))
            values['TELEGRAM_SESSION'] = session
            values['BOT_SOURCE_IDS'] = ''
            if not values.get('ADMIN_USER_IDS'):
                values['ADMIN_USER_IDS'] = str(user_id)
        elif choice.isascii() and choice.isdigit() and 1 <= int(choice) <= len(keys):
            key = keys[int(choice) - 1]
            value = ask(key + ' (Enter: قبلی؛ -: پاک‌کردن)', values.get(key, ''), secret=key in SECRET_FIELDS, optional=True)
            if key == 'DATABASE_PATH' and value:
                value = str(Path(value).expanduser().resolve())
            values[key] = value
        else:
            print('شمارهٔ معتبر انتخاب کنید؛ هیچ مقداری عوض نشد.')
            continue
        if checkpoint:
            checkpoint(values)
