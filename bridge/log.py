"""Logging: a rotating file in log_dir plus the console."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


class RedactSecrets(logging.Filter):
    """Belt and braces: blank out any configured secret that ends up in a message,
    e.g. inside a library's error text or a URL with a key in its query string."""

    def __init__(self, secrets: list[str]):
        super().__init__()
        # Longest first, so a secret that contains another is replaced whole.
        self.secrets = sorted((s for s in secrets if len(s) >= 4), key=len, reverse=True)

    def filter(self, record: logging.LogRecord) -> bool:
        if self.secrets:
            msg = record.getMessage()
            redacted = msg
            for s in self.secrets:
                redacted = redacted.replace(s, "***")
            if redacted != msg:
                record.msg, record.args = redacted, None
        return True


def setup(log_dir: str | Path, secrets: list[str], level: int = logging.INFO,
          to_file: bool = True) -> Path:
    """`to_file=False` for one-off commands like --check, so they never fight the running
    bridge over bridge.log (Windows can't rotate a log another process has open)."""
    log_dir = Path(log_dir)
    path = log_dir / "bridge.log"

    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):
        root.removeHandler(h)

    redact = RedactSecrets(secrets)
    formatter = logging.Formatter(FORMAT)
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if to_file:
        log_dir.mkdir(parents=True, exist_ok=True)
        # 5 MB x 10 files: weeks of history at normal chatter, never more than ~55 MB on disk.
        handlers.append(RotatingFileHandler(path, maxBytes=5_000_000, backupCount=10, encoding="utf-8"))
    for h in handlers:
        h.setFormatter(formatter)
        h.addFilter(redact)
        root.addHandler(h)

    # aiohttp and paho are chatty at INFO; their warnings still come through.
    # pyrainbird logs raw replies at DEBUG, and the Rain Bird's WiFi reply includes the WiFi
    # password, so keep it at WARNING whatever the bridge's own level.
    for noisy in ("aiohttp.access", "paho", "aiomqtt", "pyrainbird"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return path
