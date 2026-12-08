import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

from bot.errors import ConfigError, ConfigIssue


@dataclass(frozen=True)
class Settings:
    bot_token: str = field(repr=False)
    admins: frozenset[int]
    ai_key: str = field(repr=False)
    ai_base_url: str = "https://miarouter.online/v1"
    ai_model: str = "gpt-6.1-sol"
    api_id: int = 0
    api_hash: str = field(default="", repr=False)
    session: str = field(default="", repr=False)
    folder_name: str = "تعطیلی"
    target_chat_id: int | None = None
    bot_sources: frozenset[int] = frozenset()
    trusted_sources: frozenset[int] = frozenset()
    db_path: str = "./data/bot.sqlite3"
    port: int = 8080
    health_host: str = "0.0.0.0"
    folder_refresh: int = 60
    news_batch: int = 15
    send_interval: int = 4
    max_age_hours: int = 18
    queue_size: int = 1000
    report_minutes: int = 60
    quiet_start: int = 0
    quiet_end: int = 0
    ai_timeout: int = 35
    ai_calls: int = 100
    ai_chat_calls: int = 25
    creator: str = "گروه رازی"
    signature: str = "@TaetiliNewsADRbot"

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        return cls.from_mapping(os.environ)

    @classmethod
    def from_mapping(cls, env: Mapping[str, str]) -> "Settings":
        """Pure validation: no environment mutation, file reads, prompts or network access."""
        issues: list[ConfigIssue] = []

        def issue(variable: str, message: str):
            issues.append(ConfigIssue(variable, message))

        def text(key, default=""):
            return env.get(key, default).strip()

        def integer(key, default):
            raw = text(key)
            if not raw:
                return default
            if not re.fullmatch(r"[+-]?[0-9]+", raw):
                issue(key, "must be an integer, without quotes, labels or comments (value hidden).")
                return default
            try:
                return int(raw)
            except ValueError:
                issue(key, "integer is too large (value hidden).")
                return default

        def id_list(key):
            raw = text(key)
            if not raw:
                return frozenset()
            try:
                parts = [part.strip() for part in raw.split(",") if part.strip()]
                if not parts or any(not re.fullmatch(r"[+-]?[0-9]+", part) for part in parts):
                    raise ValueError()
                return frozenset(int(part) for part in parts)
            except ValueError:
                issue(
                    key,
                    "use numeric IDs separated by English commas; not usernames or phone numbers (values hidden).",
                )
                return frozenset()

        railway = bool(text("RAILWAY_ENVIRONMENT_ID") or text("RAILWAY_PROJECT_ID"))

        s = cls(
            bot_token=text("BOT_TOKEN"),
            admins=id_list("ADMIN_USER_IDS"),
            ai_key=text("AI_API_KEY"),
            ai_base_url=text("AI_BASE_URL", "https://miarouter.online/v1").rstrip("/"),
            ai_model=text("AI_MODEL", "gpt-6.1-sol"),
            api_id=integer("TELEGRAM_API_ID", 0),
            api_hash=text("TELEGRAM_API_HASH"),
            session=text("TELEGRAM_SESSION"),
            folder_name=text("TELEGRAM_FOLDER_NAME", "تعطیلی"),
            target_chat_id=integer("TARGET_CHAT_ID", None),
            bot_sources=id_list("BOT_SOURCE_IDS"),
            trusted_sources=id_list("TRUSTED_SOURCE_IDS"),
            db_path=text("DATABASE_PATH", "/data/bot.sqlite3" if railway else "./data/bot.sqlite3"),
            port=integer("PORT", 8080),
            health_host=text("HEALTH_HOST", "0.0.0.0"),
            folder_refresh=integer("FOLDER_REFRESH_SECONDS", 60),
            news_batch=integer("NEWS_BATCH_SECONDS", 15),
            send_interval=integer("SEND_INTERVAL_SECONDS", 4),
            max_age_hours=integer("MAX_NEWS_AGE_HOURS", 18),
            queue_size=integer("MAX_QUEUE_SIZE", 1000),
            report_minutes=integer("REPORT_INTERVAL_MINUTES", 60),
            quiet_start=integer("REPORT_QUIET_START", 0),
            quiet_end=integer("REPORT_QUIET_END", 0),
            ai_timeout=integer("AI_TIMEOUT_SECONDS", 35),
            ai_calls=integer("AI_CALLS_PER_HOUR", 100),
            ai_chat_calls=integer("AI_CHAT_CALLS_PER_HOUR", 25),
            creator=text("CREATOR_NAME", "گروه رازی"),
            signature=text("SIGNATURE", "@TaetiliNewsADRbot"),
        )
        for key, value in [
            ("BOT_TOKEN", s.bot_token),
            ("AI_API_KEY", s.ai_key),
            ("ADMIN_USER_IDS", s.admins),
        ]:
            if not value and not any(item.variable == key for item in issues):
                issue(
                    key,
                    "required; set it in Railway service Variables, not just a local .env file.",
                )
        if s.bot_token and not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", s.bot_token):
            issue(
                "BOT_TOKEN",
                "invalid token format; paste only the token from BotFather, without bot prefix, quotes or BOT_TOKEN=.",
            )
        if s.ai_key and ("\n" in s.ai_key or "\r" in s.ai_key):
            issue("AI_API_KEY", "must be a single-line API key.")
        if not s.session and not s.bot_sources:
            issue(
                "TELEGRAM_SESSION",
                "missing; API ID/hash are NOT a login session. Run python -m scripts.create_session locally and paste only the session value into Railway. Alternative: explicitly configure BOT_SOURCE_IDS.",
            )
        if s.session:
            if s.api_id <= 0:
                issue(
                    "TELEGRAM_API_ID",
                    "a positive API ID from my.telegram.org is required for account monitoring.",
                )
            if not re.fullmatch(r"[0-9a-fA-F]{32}", s.api_hash):
                issue(
                    "TELEGRAM_API_HASH",
                    "must be the 32-character API hash from my.telegram.org (value hidden).",
                )
            if not s.folder_name:
                issue(
                    "TELEGRAM_FOLDER_NAME",
                    "must not be empty; select the explicit monitoring folder.",
                )
            validate_session(s.session, issues)
        try:
            url = urlparse(s.ai_base_url)
            valid_url = (
                url.scheme == "https"
                and bool(url.hostname)
                and not any((url.username, url.password, url.query, url.fragment))
            )
            _ = url.port
        except ValueError:
            valid_url = False
        if not valid_url:
            issue(
                "AI_BASE_URL",
                "must be a valid HTTPS URL without embedded credentials, query or fragment (value hidden).",
            )
        if s.target_chat_id is not None and s.target_chat_id >= 0:
            issue(
                "TARGET_CHAT_ID",
                "must be a negative numeric group ID, or leave blank and run /bind in the group.",
            )
        for key, value in [
            ("REPORT_QUIET_START", s.quiet_start),
            ("REPORT_QUIET_END", s.quiet_end),
        ]:
            if not 0 <= value <= 23:
                issue(key, "must be between 0 and 23.")
        for key, value in [
            ("FOLDER_REFRESH_SECONDS", s.folder_refresh),
            ("NEWS_BATCH_SECONDS", s.news_batch),
            ("SEND_INTERVAL_SECONDS", s.send_interval),
            ("MAX_NEWS_AGE_HOURS", s.max_age_hours),
            ("MAX_QUEUE_SIZE", s.queue_size),
            ("REPORT_INTERVAL_MINUTES", s.report_minutes),
            ("AI_TIMEOUT_SECONDS", s.ai_timeout),
            ("AI_CALLS_PER_HOUR", s.ai_calls),
            ("AI_CHAT_CALLS_PER_HOUR", s.ai_chat_calls),
        ]:
            if value < 1:
                issue(key, "must be a positive integer.")
        if s.ai_chat_calls > s.ai_calls:
            issue("AI_CHAT_CALLS_PER_HOUR", "cannot exceed AI_CALLS_PER_HOUR.")
        if not 1 <= s.port <= 65535:
            issue("PORT", "must be between 1 and 65535.")
        if s.health_host not in ("127.0.0.1", "0.0.0.0", "::1", "::"):
            issue("HEALTH_HOST", "must be 127.0.0.1, 0.0.0.0, ::1 or ::.")
        if any(value <= 0 for value in s.admins):
            issue("ADMIN_USER_IDS", "must contain positive numeric user IDs, not group IDs.")
        for key, values in [
            ("BOT_SOURCE_IDS", s.bot_sources),
            ("TRUSTED_SOURCE_IDS", s.trusted_sources),
        ]:
            if any(value >= 0 for value in values):
                issue(key, "must contain negative channel/group IDs.")
        if not s.ai_model:
            issue("AI_MODEL", "must not be empty.")
        if not re.fullmatch(r"@[A-Za-z][A-Za-z0-9_]{4,31}", s.signature):
            issue("SIGNATURE", "must be a valid Telegram username starting with @.")
        if not s.creator.strip() or len(s.creator) > 80:
            issue("CREATOR_NAME", "must have 1 to 80 characters.")
        if not s.db_path or "\x00" in s.db_path:
            issue("DATABASE_PATH", "must be a nonempty file path (value hidden).")
        elif railway:
            try:
                valid_path = Path(s.db_path).resolve().is_relative_to(
                    Path("/data").resolve()
                ) and Path(s.db_path).name not in ("", "data")
            except (ValueError, OSError):
                valid_path = False
            if not valid_path:
                issue(
                    "DATABASE_PATH",
                    "on Railway attach a Volume at /data and set DATABASE_PATH=/data/bot.sqlite3; ./data is not the mounted /data directory.",
                )
        if issues:
            raise ConfigError(issues)
        return s


def validate_session(value: str, issues: list[ConfigIssue]):
    """Offline structural check only; never connects to Telegram or reveals session bytes."""
    try:
        from telethon.sessions import StringSession

        if any(char.isspace() for char in value) or value.startswith("TELEGRAM_SESSION="):
            raise ValueError()
        session = StringSession(value)
        if session.auth_key is None:
            raise ValueError()
    except Exception:
        issues.append(
            ConfigIssue(
                "TELEGRAM_SESSION",
                "invalid Telethon StringSession. Generate it locally using python -m scripts.create_session; paste only the single-line value, without quotes or TELEGRAM_SESSION=. Do not use a bot token or a session filename.",
            )
        )
