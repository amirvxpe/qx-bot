"""Offline, value-free configuration diagnostics; no Telegram/AI connection or DB writes."""

import argparse
from pathlib import Path

from bot.config import Settings
from bot.credentials import read_config
from bot.errors import ConfigError, StartupError


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Offline configuration validation; never prints values."
    )
    parser.add_argument(
        "--config", type=Path, help="Validate a saved private JSON file instead of environment."
    )
    args = parser.parse_args(argv)
    try:
        if args.config:
            Settings.from_mapping(read_config(args.config.expanduser().absolute()))
        else:
            Settings.from_env()
    except (ConfigError, StartupError) as exc:
        print("FAIL: configuration needs correction. Values are never printed.")
        if isinstance(exc, ConfigError):
            for issue in exc.issues:
                print(f"- {issue.variable}: {issue.message}")
        else:
            print(str(exc))
        print("On Railway edit the deployed SERVICE Variables; a local .env is not uploaded.")
        print("A structurally valid session/key may still be revoked or rejected by its provider.")
        raise SystemExit(1) from None
    print("PASS: configuration structure is valid (values hidden).")
    print(
        "Offline check only: no account login, API request, volume-mount or credential-authorization test was performed."
    )


if __name__ == "__main__":
    main()
