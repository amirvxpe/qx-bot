from pathlib import PurePosixPath

import pytest

from bot.errors import StartupError
from scripts.install_service import render_unit, unit_quote


def test_unit_has_no_secrets_and_never_uses_bootstrap():
    unit = render_unit(
        PurePosixPath("/srv/bot/.venv/bin/python"),
        PurePosixPath("/srv/bot"),
        PurePosixPath("/home/bot/.config/taetili-bot/config.json"),
    )
    assert "--non-interactive --config" in unit
    assert "StandardInput=null" in unit and "UMask=0077" in unit
    assert "/.venv/bin/python" in unit
    assert "BOT_TOKEN" not in unit and "TELEGRAM_SESSION" not in unit
    assert "start.sh" not in unit and "pip install" not in unit


def test_systemd_path_escaping():
    assert unit_quote("/srv/a b/100%/$bot") == '"/srv/a b/100%%/$bot"'
    with pytest.raises(StartupError):
        unit_quote("/srv/path\nExecStart=bad")
