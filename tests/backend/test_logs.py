import logging
import logging.handlers
import os
import stat
import sys
import threading
from datetime import date, timedelta

import pytest

from backend.logs import rotate_plain, setup_logging
from backend.settings import Settings


@pytest.fixture
def restore_logging():
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    hooks = (threading.excepthook, sys.excepthook)
    names = ("growwapi", "nats", "urllib3", "httpx2", "httpcore")
    levels = {n: logging.getLogger(n).level for n in names}
    yield
    for h in list(root.handlers):
        if h not in handlers:
            root.removeHandler(h)
            h.close()
    root.setLevel(level)
    threading.excepthook, sys.excepthook = hooks
    for n, lv in levels.items():
        logging.getLogger(n).setLevel(lv)


def _setup(tmp_path):
    setup_logging(Settings(_env_file=None, log_dir=tmp_path / "logs"))
    return tmp_path / "logs" / "backend.log"


def _flush():
    for h in logging.getLogger().handlers:
        h.flush()


def test_redacting_formatter_masks_message_and_traceback(tmp_path, restore_logging):
    f = _setup(tmp_path)
    try:
        raise RuntimeError("eyJq.r.s")
    except RuntimeError:
        logging.getLogger("t").exception("token eyJa.b.c Bearer abc sb_secret_xyz")
    _flush()
    text = f.read_text()
    assert text.count("[redacted]") >= 3
    for v in ("eyJa.b.c", "eyJq.r.s", "abc", "sb_secret_xyz"):
        assert v not in text.replace("Bearer", "")
    assert "RuntimeError" in text


def test_thread_exception_logs_type_only(tmp_path, capsys, restore_logging):
    f = _setup(tmp_path)

    def boom():
        raise RuntimeError("eyJq.r.s")

    t = threading.Thread(target=boom)
    t.start()
    t.join()
    _flush()
    assert "RuntimeError" in f.read_text()
    assert "eyJ" not in f.read_text()
    assert "eyJ" not in capsys.readouterr().err


def test_sys_excepthook_logs_type_only(tmp_path, restore_logging):
    f = _setup(tmp_path)
    sys.excepthook(ValueError, ValueError("eyJq.r.s"), None)
    _flush()
    text = f.read_text()
    assert "unhandled ValueError" in text and "eyJ" not in text


def test_setup_logging_writes_file_with_0700_dir(tmp_path, restore_logging):
    d = tmp_path / "logs"
    d.mkdir()
    os.chmod(d, 0o755)
    f = _setup(tmp_path)
    logging.getLogger("t").info("hello")
    _flush()
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    assert "hello" in f.read_text()
    assert logging.getLogger("urllib3").level == logging.WARNING
    assert logging.getLogger().level == logging.INFO


def test_rotate_plain_same_day_twice_keeps_both(tmp_path):
    p = tmp_path / "x.log"
    day = date(2026, 12, 8)
    p.write_text("a")
    assert rotate_plain(p, 7, day) is True
    p.write_text("b")
    assert rotate_plain(p, 7, day) is True
    assert (tmp_path / "x.log.2026-12-08").read_text() == "ab"
    assert p.read_text() == ""


def test_rotate_plain_missing_or_empty_returns_false(tmp_path):
    p = tmp_path / "x.log"
    assert rotate_plain(p, 7, date(2026, 12, 8)) is False
    p.write_text("")
    assert rotate_plain(p, 7, date(2026, 12, 8)) is False


def test_rotate_plain_copies_truncates_and_keeps_7(tmp_path):
    p = tmp_path / "x.log"
    start = date(2026, 12, 1)
    for i in range(9):
        p.write_text(f"day{i}")
        assert rotate_plain(p, 7, start + timedelta(days=i))
    copies = sorted(q.name for q in tmp_path.glob("x.log.*"))
    assert len(copies) == 7 and copies[0] == "x.log.2026-12-03"
    assert p.read_text() == ""


def test_sdk_error_records_reach_the_file_without_their_text(tmp_path, restore_logging):
    f = _setup(tmp_path)
    try:
        raise ConnectionError("wss://socket.groww.in/?jwt=tok-s3cr3t")
    except ConnectionError:
        logging.getLogger("growwapi.groww.feed").exception("socket error %s", "nkey-seed-s3cr3t")
    logging.getLogger("nats.aio.client").error("connect to nats://u:pw-s3cr3t@host failed")
    logging.getLogger("growwapi_extra").error("plain %s", "tok-s3cr3t")
    logging.getLogger("backend.other").warning("kept text visible")
    _flush()
    text = f.read_text()
    assert "s3cr3t" not in text and "socket.groww.in" not in text and "nats://" not in text
    assert "growwapi.groww.feed: ConnectionError" in text
    assert "nats.aio.client: error" in text
    assert "growwapi_extra: error" in text
    assert "kept text visible" in text
