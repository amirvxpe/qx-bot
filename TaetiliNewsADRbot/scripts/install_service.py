"""Generate a per-user systemd service. Never starts it or copies secrets into the unit."""

import argparse
import os
import sys
from pathlib import Path, PurePath

from bot.cli import config_path
from bot.config import Settings
from bot.credentials import read_config
from bot.errors import ConfigError, StartupError


def unit_quote(value: str) -> str:
    if any(char in value for char in "\n\r\x00"):
        raise StartupError("Service paths must not contain control characters.")
    # systemd does not invoke a shell. Escape specifiers; ':' on ExecStart disables $ expansion.
    value = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return '"' + value + '"'


def render_unit(python: PurePath, root: PurePath, config: PurePath) -> str:
    return f"""[Unit]
Description=Iran closure news Telegram bot
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=300
StartLimitBurst=5

[Service]
Type=simple
WorkingDirectory={unit_quote(str(root))}
ExecStart=:{unit_quote(str(python))} -m bot --non-interactive --config {unit_quote(str(config))}
Environment=PYTHONUNBUFFERED=1 PYTHONUTF8=1 PTB_TIMEDELTA=1
StandardInput=null
Restart=on-failure
RestartSec=10
TimeoutStopSec=90
UMask=0077
NoNewPrivileges=yes

[Install]
WantedBy=default.target
"""


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Create user-level systemd unit after interactive --setup."
    )
    parser.add_argument("--config", type=Path, default=config_path())
    parser.add_argument(
        "--replace", action="store_true", help="Replace a previously generated unit."
    )
    args = parser.parse_args(argv)
    if not sys.platform.startswith("linux"):
        raise StartupError("Generate the systemd unit on the target Linux server, not on Windows.")
    if os.getuid() == 0:
        raise StartupError(
            "Use a dedicated unprivileged Linux account, not root, for both setup and this user service."
        )
    config = args.config.expanduser().absolute()
    Settings.from_mapping(read_config(config))
    root = Path(__file__).resolve().parents[1]
    # Do NOT resolve sys.executable through a venv symlink: that loses installed packages.
    unit = render_unit(Path(sys.executable).absolute(), root, config)
    target = Path.home() / ".config" / "systemd" / "user" / "taetili-bot.service"
    target.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    flags |= os.O_TRUNC if args.replace else os.O_EXCL
    try:
        fd = os.open(target, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(unit)
    except OSError:
        raise StartupError(
            "Cannot write unit; check permissions or pass --replace for an existing unit. No credentials are copied into the unit."
        ) from None
    print(f"Unit created: {target}")
    print("No service was started. Stop the foreground bot / old Railway deployment first.")
    print(
        "Then run:\n  systemctl --user daemon-reload\n  systemctl --user enable --now taetili-bot.service"
    )
    print(
        "To keep it running after logout/reboot, an administrator must enable lingering for this Linux user:"
    )
    print("  sudo loginctl enable-linger YOUR_LINUX_USERNAME")
    print("Logs: journalctl --user -u taetili-bot.service -n 50 --no-pager")


if __name__ == "__main__":
    try:
        main()
    except (StartupError, ConfigError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None
