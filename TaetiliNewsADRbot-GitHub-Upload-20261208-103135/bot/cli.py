"""Terminal setup vs unattended service mode. Secrets never travel as command-line flags."""

import argparse
import os
from pathlib import Path

from dotenv import dotenv_values

from bot.config import Settings
from bot.credentials import ENV_FIELDS, read_config, write_config, write_values
from bot.errors import ConfigError, StartupError
from bot.onboarding import editor, input_visibility, terminal_available, wizard, yes_no


def config_path() -> Path:
    return Path.home() / ".config" / "taetili-bot" / "config.json"


def data_directory() -> Path:
    return Path.home() / ".local" / "share" / "taetili-bot"


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Iran closure news bot: interactive terminal setup or unattended service."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--interactive",
        action="store_true",
        help="Ask for configuration in this terminal, then run.",
    )
    mode.add_argument(
        "--setup",
        action="store_true",
        help="Configure and save a private file, then exit without starting the bot.",
    )
    mode.add_argument(
        "--non-interactive",
        action="store_true",
        help="Never prompt. Use saved config or environment (systemd / Railway).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="Private JSON config path; never pass secrets on the command line.",
    )
    parser.add_argument(
        "--no-save",
        action="store_true",
        help="Keep entered credentials in memory only; do not write config.",
    )
    visibility = parser.add_mutually_exclusive_group()
    visibility.add_argument('--visible-input', action='store_true', help='Show NEWLY typed secrets after an on-screen warning; never displays stored secrets.')
    visibility.add_argument('--hidden-input', action='store_true', help='Always hide newly typed secrets.')
    parser.add_argument('--fresh', action='store_true', help='Start a fresh wizard; do not reuse previous values. Existing files are not deleted.')
    args = parser.parse_args(argv)
    if args.setup and args.no_save:
        parser.error(
            "--setup and --no-save are mutually exclusive; use --interactive --no-save to run without saving."
        )
    if args.non_interactive and (args.visible_input or args.hidden_input or args.fresh):
        parser.error('Input visibility / --fresh require interactive setup, not --non-interactive.')
    return args


def initial_values() -> dict[str, str]:
    # Compatibility with local .env without mutating os.environ or interpolating secret strings.
    local = dotenv_values(Path.cwd() / ".env", interpolate=False)
    allowed = set(ENV_FIELDS) | {"RAILWAY_ENVIRONMENT_ID", "RAILWAY_PROJECT_ID"}
    values = {key: value for key, value in local.items() if key in allowed and value is not None}
    values.update({key: value for key, value in os.environ.items() if key in allowed})
    return values


def prepare(argv=None) -> Settings | None:
    args = parse_args(argv)
    path = (args.config or config_path()).expanduser().absolute()
    tty = terminal_available()
    interactive = args.interactive or args.setup or args.fresh
    if interactive and not tty:
        raise StartupError(
            "Setup requires an interactive terminal. Connect using ssh -t. Use --non-interactive only AFTER saving configuration."
        )
    exists = path.exists() or path.is_symlink()
    # An explicit config path is authoritative. Never fall back to an unrelated .env if missing.
    if args.config and not exists and not interactive:
        raise StartupError(
            "The specified --config file does not exist. Run python -m bot --setup --config PATH first."
        )
    if exists:
        saved = {} if args.fresh else read_config(path)
        if args.non_interactive or (not tty and not interactive):
            return Settings.from_mapping(saved)
        if not interactive and yes_no("از تنظیمات ذخیره‌شده استفاده شود؟", True):
            try:
                return Settings.from_mapping(saved)
            except ConfigError as exc:
                print('تنظیمات قبلی کامل نیست؛ فقط موارد لازم را اصلاح کنید.')
                for issue in exc.issues:
                    print(f'{issue.variable}: {issue.message}')
        values = {} if args.fresh else saved
    else:
        if args.non_interactive or (not tty and not interactive):
            return Settings.from_env()
        values = {} if args.fresh else initial_values()
    draft = path.with_name(path.name + '.draft')
    if not args.fresh and not args.no_save and draft.exists() and yes_no('تنظیم نیمه‌تمام قبلی پیدا شد؛ از همان‌جا ادامه بدهیم؟', True):
        values = read_config(draft)
    print('ورودی قابل‌دیدن روی صفحه و ضبط SSH می‌ماند. مقادیر قبلی هرگز خودکار نمایش داده نمی‌شوند.')
    visible = False if args.hidden_input else yes_no('می‌خواهید مقدارهای حساس جدید هنگام تایپ دیده شوند؟ فقط در ترمینال خصوصی تأیید کنید.', args.visible_input)
    save = not args.no_save and (args.setup or yes_no('تنظیمات تأییدشده در فایل خصوصی ذخیره شوند و دفعات بعد باقی بمانند؟ (متن ساده؛ 600)', True))

    def checkpoint(current):
        write_values(draft, {key: value for key, value in current.items() if key in ENV_FIELDS}, overwrite=draft.exists())

    with input_visibility(visible):
        if exists and not args.fresh:
            settings = editor(values, data_directory(), checkpoint if save else None)
        else:
            settings = wizard(values, data_directory(), checkpoint if save else None)
    if save:
        replace = exists and yes_no("فایل تنظیمات فعلی با مقادیر جدید جایگزین شود؟")
        if exists and not replace:
            if args.setup:
                print("ذخیره لغو شد؛ فایل قبلی تغییر نکرد.")
                return None
            print("فایل قبلی تغییر نکرد؛ این اجرا از تنظیمات تازه در حافظه استفاده می‌کند.")
        else:
            write_config(path, settings, overwrite=replace)
            if draft.exists():
                draft.unlink()
            print(f"تنظیمات خصوصی ذخیره شد: {path}")
            print(
                "این فایل سشن و کلیدها را دارد. آن را در چت، مخزن کد یا نسخه پشتیبان عمومی قرار ندهید."
            )
    elif not args.setup:
        print("اطلاعات ورود ذخیره نشد؛ پس از خروج برای اجرای دوباره باید وارد کنید.")
    return None if args.setup else settings
