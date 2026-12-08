"""Consistent SQLite snapshot without copying credentials or a live WAL file by hand."""
import argparse
import os
import sqlite3
import sys
from pathlib import Path

from bot.cli import config_path
from bot.config import Settings
from bot.credentials import read_config
from bot.errors import ConfigError, StartupError


def backup_database(source: Path, destination: Path):
    source = source.expanduser().resolve()
    destination = destination.expanduser().absolute()
    if not source.is_file() or destination.exists() or destination.is_symlink():
        raise StartupError('Source database must exist and backup destination must be a NEW file. Nothing was overwritten.')
    destination.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    try:
        with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True) as original, sqlite3.connect(destination) as target:
            original.backup(target, pages=100, sleep=0.05)
            if target.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise StartupError('Backup integrity check failed; do not use this snapshot.')
    except Exception:
        # Deliberately retain the destination rather than deleting any user file after a race.
        raise StartupError('Database snapshot failed; destination may be incomplete. Original database was opened read-only. Details hidden.') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description='Create an owner-only SQLite backup. Includes news/source data, not account credentials.')
    parser.add_argument('--config', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    path = args.config or config_path()
    settings = Settings.from_mapping(read_config(path)) if path.exists() or args.config else Settings.from_env()
    backup_database(Path(settings.db_path), args.output)
    print('Backup created and SQLite quick_check passed. Keep it private: it contains news and source metadata.')


if __name__ == '__main__':
    try:
        main()
    except (StartupError, ConfigError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None