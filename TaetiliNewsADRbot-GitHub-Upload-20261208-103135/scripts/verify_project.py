"""Local/offline release check. Does not use credentials or connect to external services."""

import importlib.metadata
import json
import platform
import re
import subprocess
import sys
from pathlib import Path


def main():
    commands = [
        [sys.executable, "-m", "ruff", "check", "bot", "scripts", "tests"],
        [sys.executable, "-m", "pytest", "-q"],
        [sys.executable, "-m", "compileall", "-q", "bot", "scripts", "tests"],
    ]
    results = []
    for command in commands:
        result = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False
        )
        results.append(
            {
                "command": " ".join(command[1:]),
                "exit_code": result.returncode,
                "output": result.stdout.strip(),
                "stderr": result.stderr.strip(),
            }
        )
    # Scan only distributable source/config, never open .env or .secrets.
    forbidden = [r"sk-[A-Za-z0-9]{25,}", r"\b\d{8,12}:AA[A-Za-z0-9_-]{25,}"]
    paths = [
        *Path("bot").glob("*.py"),
        *Path("scripts").glob("*.py"),
        Path(".env.example"),
        Path("README.md"),
        Path("LINUX.md"),
    ]
    leaks = []
    for path in paths:
        text = path.read_text(encoding="utf-8")
        if any(re.search(pattern, text) for pattern in forbidden):
            leaks.append(str(path))
    versions = {
        name: importlib.metadata.version(name)
        for name in ("Telethon", "python-telegram-bot", "httpx", "pydantic", "pytest", "ruff")
    }
    report = {
        "python": sys.version.split()[0],
        "platform": platform.system(),
        "versions": versions,
        "checks": results,
        "credential_scan_files_with_matches": leaks,
        "live_telegram_tested": False,
        "live_ai_tested": False,
        "docker_build_tested": False,
        "live_linux_systemd_tested": False,
    }
    # Deliberately omit absolute paths, usernames and environment variables.
    Path("VERIFICATION.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    good = all(result["exit_code"] == 0 for result in results) and not leaks
    print("PASS" if good else "FAIL", "- see VERIFICATION.json")
    raise SystemExit(0 if good else 1)


if __name__ == "__main__":
    main()
