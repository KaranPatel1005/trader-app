"""Logging setup: rotating file log with secret redaction, plus plain-file rotation for launchd logs."""
import logging
import logging.handlers
import os
import re
import sys
import threading
from datetime import date

_PATTERNS = (
    re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]+"),
    re.compile(r"sb_secret_\w+"),
    re.compile(r"(?i)bearer\s+\S+"),
)
_QUIET = ("growwapi", "nats", "urllib3", "httpx2", "httpcore")
_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


_SDK_LOGGERS = ("growwapi", "nats")


class SdkTextFilter(logging.Filter):
    """The SDK's socket error handlers log error text (URLs, tokens) at ERROR, past the WARNING level set
    for them. Their records keep only the logger name and the exception type name."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name.startswith(_SDK_LOGGERS):
            exc_type = record.exc_info[0] if record.exc_info else None
            kind = exc_type.__name__ if exc_type is not None else "error"
            record.msg = f"{record.name}: {kind}"
            record.args = None
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None
        return True


class RedactingFormatter(logging.Formatter):
    """Redacts the fully formatted text, traceback included."""

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        for pattern in _PATTERNS:
            text = pattern.sub("[redacted]", text)
        return text


def setup_logging(settings) -> None:
    log_dir = settings.log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(log_dir, 0o700)

    formatter = RedactingFormatter(_FORMAT)
    file_handler = logging.handlers.TimedRotatingFileHandler(
        log_dir / "backend.log", when="midnight", backupCount=14, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    sdk_filter = SdkTextFilter()
    file_handler.addFilter(sdk_filter)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(file_handler)
    if sys.stderr.isatty():
        console = logging.StreamHandler()
        console.setFormatter(formatter)
        console.addFilter(sdk_filter)
        root.addHandler(console)
    for name in _QUIET:
        logging.getLogger(name).setLevel(logging.WARNING)

    log = logging.getLogger("backend.unhandled")

    def thread_hook(args) -> None:
        log.error("unhandled %s", args.exc_type.__name__)

    def main_hook(exc_type, exc, tb) -> None:
        log.error("unhandled %s", exc_type.__name__)

    threading.excepthook = thread_hook
    sys.excepthook = main_hook


def rotate_plain(path, keep: int, day: date) -> bool:
    """Copy `path` into a dated sibling (appending if it exists), truncate it, prune old copies."""
    if not path.exists() or path.stat().st_size == 0:
        return False
    dated = path.with_name(f"{path.name}.{day:%Y-%m-%d}")
    with open(path, "rb") as src, open(dated, "ab") as dst:
        dst.write(src.read())
    with open(path, "wb"):
        pass
    copies = sorted(p for p in path.parent.glob(f"{path.name}.*") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.suffix[1:]))
    for old in copies[: max(0, len(copies) - keep)]:
        old.unlink()
    return True
