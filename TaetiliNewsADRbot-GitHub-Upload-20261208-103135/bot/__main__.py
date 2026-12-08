import asyncio
import logging
import os
import signal
import sqlite3
from contextlib import AsyncExitStack

from telegram.error import Conflict, InvalidToken, TelegramError
from telegram.ext import Application, ContextTypes

from bot.ai import AI
from bot.cli import prepare
from bot.config import Settings
from bot.engine import Engine
from bot.errors import ConfigError, StartupError
from bot.handlers import Handlers
from bot.health import Health
from bot.storage import Store

log = logging.getLogger("bot")


async def run(settings: Settings | None = None):
    settings = settings or Settings.from_env()
    log.info(
        "Configuration structure validated (values hidden). Live credentials are checked next."
    )
    async with AsyncExitStack() as cleanup:
        store = Store(settings.db_path)
        cleanup.callback(store.close)
        ai = AI(settings, store)
        cleanup.push_async_callback(ai.close)
        await serve(settings, store, ai)


async def cleanup_step(label, operation):
    try:
        await operation()
    except Exception as exc:
        # Shutdown failures must not mask the startup exception or skip other resource cleanup.
        log.warning('Cleanup step %s: %s (details hidden).', label, type(exc).__name__)


async def serve(settings: Settings, store: Store, ai: AI):
    engine = Engine(settings, store, ai)
    app = (
        Application.builder()
        .token(settings.bot_token)
        .concurrent_updates(8)
        .connect_timeout(15)
        .read_timeout(30)
        .write_timeout(30)
        .get_updates_connect_timeout(15)
        .get_updates_read_timeout(40)
        .build()
    )
    Handlers(engine).register(app)
    stop = asyncio.Event()
    fatal = []
    health = Health(engine)
    tasks = []

    async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
        log.error("Telegram handler error: %s", type(context.error).__name__)

    app.add_error_handler(error_handler)

    def polling_error(error: TelegramError):
        log.warning("Polling error: %s", type(error).__name__)
        if isinstance(error, Conflict):
            fatal.append("Another process is polling this bot token. Run only one replica.")
            stop.set()

    def failed(task):
        if task.cancelled():
            return
        exc = task.exception()
        if exc:
            log.error("Background task stopped: %s (%s)", task.get_name(), type(exc).__name__)
            fatal.append(type(exc).__name__)
            stop.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    try:
        await health.start()
        log.info("Startup: checking BOT_TOKEN with Telegram.")
        await app.initialize()
        log.info("Startup: checking monitoring account session and folder.")
        await engine.start(app.bot)
        # Long polling and webhooks are mutually exclusive. Never drop queued updates silently.
        await app.bot.delete_webhook(drop_pending_updates=False)
        await app.start()
        await app.updater.start_polling(
            poll_interval=0.2,
            timeout=25,
            bootstrap_retries=0,
            allowed_updates=["message", "edited_message", "channel_post", "edited_channel_post"],
            error_callback=polling_error,
            drop_pending_updates=False,
        )
        for name, coro in [
            ("folder", engine.monitor.loop()),
            ("extract", engine.extract_loop()),
            ("dispatch", engine.dispatch_loop()),
            ("report", engine.report_loop()),
        ]:
            task = asyncio.create_task(coro, name=name)
            task.add_done_callback(failed)
            tasks.append(task)
        health.ready = True
        log.info("Service started. Private source content and credentials are never logged.")
        await stop.wait()
    finally:
        health.ready = False
        if app.updater and app.updater.running:
            await cleanup_step('polling', app.updater.stop)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if app.running:
            await cleanup_step('application', app.stop)
        await cleanup_step('monitor', engine.monitor.stop)
        await cleanup_step('telegram', app.shutdown)
        await cleanup_step('health', health.stop)
    if fatal:
        raise RuntimeError(fatal[0])


def main(argv=None):
    if os.name == "posix":
        # Protect SQLite/WAL and any enrollment files, including on unattended Linux services.
        os.umask(0o077)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    # HTTP client INFO logs can expose Telegram bot tokens in request URLs.
    for name in ("httpx", "httpcore", "telethon", "telegram"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    try:
        settings = prepare(argv)
        if settings is not None:
            asyncio.run(run(settings))
    except KeyboardInterrupt:
        pass
    except EOFError:
        log.error(
            "Terminal input ended; setup cancelled. Reconnect using an interactive SSH terminal."
        )
        raise SystemExit(1) from None
    except Exception as exc:
        # Avoid tracebacks / library exception messages containing request URLs or session values.
        if isinstance(exc, ConfigError):
            for issue in exc.issues:
                log.error("Configuration invalid [%s]: %s", issue.variable, issue.message)
            log.error(
                "Fix configuration without sharing secrets. On a terminal: python -m bot --setup. On Railway: fix service Variables and redeploy. Offline check: python -m scripts.check_config [--config PATH]"
            )
        elif isinstance(exc, StartupError):
            log.error("Startup blocked: %s", exc)
        elif isinstance(exc, InvalidToken):
            log.error(
                "BOT_TOKEN was rejected. Use a current BotFather token in Railway Variables (value hidden)."
            )
        elif isinstance(exc, sqlite3.OperationalError):
            log.error(
                "SQLite could not start or operate. Check DATABASE_PATH, disk space, write permissions and single-process operation; Railway also needs a /data Volume (details hidden)."
            )
        elif isinstance(exc, ValueError):
            log.error(
                "Startup/runtime ValueError (details hidden), not necessarily an environment validation error. Run python -m scripts.check_config; check the last startup stage above."
            )
        else:
            log.error(
                "Startup/runtime failure: %s. Check configuration and /status.", type(exc).__name__
            )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
