"""Only deliberately constructed, value-free diagnostic messages may be logged verbatim."""

from dataclasses import dataclass


@dataclass(frozen=True)
class ConfigIssue:
    variable: str
    message: str


class ConfigError(ValueError):
    def __init__(self, issues: list[ConfigIssue]):
        self.issues = tuple(issues)
        super().__init__("; ".join(f"{issue.variable}: {issue.message}" for issue in issues))


class StartupError(Exception):
    """Use static text only. Never wrap a third-party exception's message here."""
