"""Opt-in, owner-only JSON config. Plaintext on disk: permissions are NOT encryption."""

import json
import os
import stat
import tempfile
from pathlib import Path

from bot.config import Settings
from bot.errors import StartupError

# Explicit mapping prevents saving a whole process environment (and unrelated secrets).
ENV_FIELDS = {
    "BOT_TOKEN": "bot_token",
    "ADMIN_USER_IDS": "admins",
    "AI_API_KEY": "ai_key",
    "AI_BASE_URL": "ai_base_url",
    "AI_MODEL": "ai_model",
    "TELEGRAM_API_ID": "api_id",
    "TELEGRAM_API_HASH": "api_hash",
    "TELEGRAM_SESSION": "session",
    "TELEGRAM_FOLDER_NAME": "folder_name",
    "TARGET_CHAT_ID": "target_chat_id",
    "BOT_SOURCE_IDS": "bot_sources",
    "TRUSTED_SOURCE_IDS": "trusted_sources",
    "DATABASE_PATH": "db_path",
    "PORT": "port",
    "HEALTH_HOST": "health_host",
    "FOLDER_REFRESH_SECONDS": "folder_refresh",
    "NEWS_BATCH_SECONDS": "news_batch",
    "SEND_INTERVAL_SECONDS": "send_interval",
    "MAX_NEWS_AGE_HOURS": "max_age_hours",
    "MAX_QUEUE_SIZE": "queue_size",
    "REPORT_INTERVAL_MINUTES": "report_minutes",
    "REPORT_QUIET_START": "quiet_start",
    "REPORT_QUIET_END": "quiet_end",
    "AI_TIMEOUT_SECONDS": "ai_timeout",
    "AI_CALLS_PER_HOUR": "ai_calls",
    "AI_CHAT_CALLS_PER_HOUR": "ai_chat_calls",
    "CREATOR_NAME": "creator",
    "SIGNATURE": "signature",
}


def export_settings(settings: Settings) -> dict[str, str]:
    result = {}
    for key, attr in ENV_FIELDS.items():
        value = getattr(settings, attr)
        if isinstance(value, frozenset):
            value = ",".join(str(x) for x in sorted(value))
        result[key] = "" if value is None else str(value)
    return result


def check_owner(info, *, directory: bool = False):
    if os.name == "posix":
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise StartupError(
                "Saved configuration must belong to the current user with file mode 600 and private directory mode 700. Run setup as the SAME Linux user that runs the service."
            )
    if directory and not stat.S_ISDIR(info.st_mode):
        raise StartupError(
            "Configuration parent must be a private directory, not a symlink or file."
        )
    if not directory and not stat.S_ISREG(info.st_mode):
        raise StartupError("Configuration must be a regular file, not a symlink or device.")


def read_config(path: Path) -> dict[str, str]:
    """Refuse symlink, overly permissive, foreign-owned or malformed credential files."""
    try:
        check_owner(path.parent.lstat(), directory=True)
        check_owner(path.lstat())
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "r", encoding="utf-8") as file:
            check_owner(os.fstat(file.fileno()))
            raw = file.read(128_001)
        if len(raw) > 128_000:
            raise ValueError()
        values = json.loads(raw)
        if not isinstance(values, dict) or any(
            key not in ENV_FIELDS or not isinstance(value, str) for key, value in values.items()
        ):
            raise ValueError()
        return values
    except StartupError:
        raise
    except (ValueError, OSError, UnicodeError):
        raise StartupError(
            "Cannot read saved configuration. Check its path, JSON structure and permissions, or run --setup to create a new file. Contents are hidden."
        ) from None


def write_config(path: Path, settings: Settings, *, overwrite: bool = False):
    write_values(path, export_settings(settings), overwrite=overwrite)


def write_values(path: Path, values: dict[str, str], *, overwrite: bool = False):
    """Atomically install private config; never follow a symlink or overwrite without consent."""
    tmp = None
    try:
        if any(key not in ENV_FIELDS or not isinstance(value, str) for key, value in values.items()):
            raise StartupError('Only known configuration fields can be saved. No credentials were printed.')
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        check_owner(path.parent.lstat(), directory=True)
        if path.exists() or path.is_symlink():
            check_owner(path.lstat())
            if not overwrite:
                raise StartupError(
                    "Saved configuration already exists. Confirm replacement interactively; it will not be overwritten silently."
                )
        fd, tmp = tempfile.mkstemp(prefix=".setup-", dir=path.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            if os.name == "posix":
                os.fchmod(file.fileno(), 0o600)
            json.dump(values, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        if overwrite:
            os.replace(tmp, path)
        else:
            # Atomic create-if-absent prevents accidental replacement by a racing setup.
            os.link(tmp, path)
        if os.name == "posix":
            os.chmod(path, 0o600)
    except StartupError:
        raise
    except (ValueError, OSError):
        raise StartupError(
            "Could not save private configuration. Check directory ownership, permissions and available space. No secret values were printed."
        ) from None
    finally:
        if tmp is not None:
            try:
                Path(tmp).unlink(missing_ok=True)
            except OSError:
                # The temporary file is mode 600; don't mask the original safe diagnostic.
                pass
